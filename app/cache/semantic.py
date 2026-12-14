import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from math import hypot, isclose, isfinite
from pathlib import Path
from typing import Protocol, Self
from uuid import UUID, uuid4

from psycopg import Error as PostgresError
from psycopg.types.json import Jsonb
from psycopg_pool import PoolClosed
from pydantic import TypeAdapter

from app.cache.embedding import (
    DEFAULT_MODEL_DIR,
    EmbeddingService,
    EmbeddingUnavailable,
)
from app.cache.exact import CacheUnavailable, ExactCache, exact_cache_key
from app.cache.policy import (
    CachePolicy,
    _generation_params,
    _hash_json,
    is_cacheable_response,
)
from app.cache.types import CacheEntry, CacheMode, CacheOutcome, ExactCacheResult
from app.providers.base import ProviderRequest, ProviderResponse
from app.security.auth import TenantContext
from app.storage.config import EMBEDDING_DIMENSION
from app.storage.postgres import PostgresPool

_LOGGER = logging.getLogger(__name__)
_RESPONSE = TypeAdapter(ProviderResponse)


class SemanticCacheUnavailable(Exception):
    def __init__(self) -> None:
        super().__init__("Semantic cache unavailable")


class _Embedder(Protocol):
    revision: str

    async def embed(self, text: str) -> tuple[float, ...]: ...


@dataclass(frozen=True, slots=True)
class SemanticScope:
    tenant_id: UUID
    user_scope: str
    context_hash: str
    approved_intent: str


class SemanticCache:
    """Restrict exact cosine ranking to a tenant's approved FAQ intent."""

    def __init__(
        self,
        postgres: PostgresPool,
        embedding: _Embedder | None,
        *,
        ttl_s: int = 300,
        threshold: float = 0.92,
        timeout_s: float = 0.25,
    ) -> None:
        if type(ttl_s) is not int or ttl_s <= 0:
            raise ValueError("Cache TTL must be a positive whole number of seconds")
        if not 0 < threshold <= 1.0:
            raise ValueError(
                "Semantic cosine threshold must be greater than 0 and at most 1"
            )
        if not isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("Cache timeout must be finite and positive")
        self._postgres = postgres
        self._embedding = embedding
        self._ttl_s = ttl_s
        self._threshold = threshold
        self._timeout_s = timeout_s

    @classmethod
    async def start(
        cls,
        postgres: PostgresPool,
        *,
        model_dir: Path = DEFAULT_MODEL_DIR,
        embedding_concurrency: int = 1,
        embedding_timeout_s: float = 2,
        ttl_s: int = 300,
        threshold: float = 0.92,
        timeout_s: float = 0.25,
    ) -> Self:
        """Load the optional L2 model once and keep L1 available on failure."""
        try:
            embedding = await EmbeddingService.load(
                model_dir,
                concurrency=embedding_concurrency,
                timeout_s=embedding_timeout_s,
            )
        except EmbeddingUnavailable:
            _LOGGER.warning(
                "Semantic cache disabled: local embedding model unavailable"
            )
            embedding = None
        return cls(
            postgres, embedding, ttl_s=ttl_s, threshold=threshold, timeout_s=timeout_s
        )

    async def find(
        self, context: SemanticScope, embedding: tuple[float, ...]
    ) -> CacheEntry | None:
        vector = _vector(embedding)
        if self._embedding is None or not self._postgres.is_open:
            raise SemanticCacheUnavailable()
        try:
            async with asyncio.timeout(self._timeout_s):
                async with self._postgres.pool.connection() as conn:
                    cursor = await conn.execute(
                        """
                        WITH scoped AS MATERIALIZED (
                            SELECT answer, expires_at, embedding <=> %s::vector AS distance
                            FROM semantic_entries
                            WHERE tenant_id = %s AND user_scope = %s AND context_hash = %s
                              AND embedding_revision = %s AND intent_id = %s
                              AND expires_at > statement_timestamp()
                        )
                        SELECT DISTINCT ON (answer->>'text') answer, expires_at
                        FROM scoped
                        WHERE 1.0 - distance >= %s
                        ORDER BY answer->>'text', distance, expires_at
                        LIMIT 2
                        """,
                        (
                            vector,
                            context.tenant_id,
                            context.user_scope,
                            context.context_hash,
                            self._embedding.revision,
                            context.approved_intent,
                            self._threshold,
                        ),
                    )
                    rows = await cursor.fetchall()
        except (PostgresError, PoolClosed, TimeoutError):
            raise SemanticCacheUnavailable() from None

        # Two distinct answers above the threshold are ambiguous even within one FAQ intent.
        if len(rows) != 1:
            return None
        payload, expires_at = rows[0]
        try:
            answer = _RESPONSE.validate_json(json.dumps(payload), strict=True)
            entry = CacheEntry(
                replace(answer, usage=None), expires_at, context.approved_intent
            )
        except (TypeError, ValueError):
            raise SemanticCacheUnavailable() from None
        if entry.expires_at <= datetime.now(UTC) or not is_cacheable_response(
            entry.answer
        ):
            return None
        return entry

    async def put(
        self, context: SemanticScope, embedding: tuple[float, ...], entry: CacheEntry
    ) -> None:
        if entry.approved_intent != context.approved_intent:
            raise ValueError("Semantic entry must match its approved intent")
        now = datetime.now(UTC)
        expires_at = min(entry.expires_at, now + timedelta(seconds=self._ttl_s))
        if expires_at <= now or not is_cacheable_response(entry.answer):
            return
        vector = _vector(embedding)
        answer = {
            "text": entry.answer.text,
            "actual_model": entry.answer.actual_model,
            "provider": entry.answer.provider,
            "finish_reason": entry.answer.finish_reason,
        }
        if self._embedding is None or not self._postgres.is_open:
            raise SemanticCacheUnavailable()
        try:
            async with asyncio.timeout(self._timeout_s):
                async with self._postgres.pool.connection() as conn:
                    await conn.execute(
                        """
                        INSERT INTO semantic_entries (
                            id, tenant_id, user_scope, context_hash, intent_id,
                            embedding_revision, embedding, answer, expires_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s::vector, %s, %s)
                        """,
                        (
                            uuid4(),
                            context.tenant_id,
                            context.user_scope,
                            context.context_hash,
                            context.approved_intent,
                            self._embedding.revision,
                            vector,
                            Jsonb(answer),
                            expires_at,
                        ),
                    )
        except (PostgresError, PoolClosed, TimeoutError):
            raise SemanticCacheUnavailable() from None

    async def resolve(
        self,
        exact: ExactCache,
        tenant: TenantContext,
        request: ProviderRequest,
        *,
        generate: Callable[[], Awaitable[ProviderResponse]],
        policy: CachePolicy,
        routing_policy_version: str,
        mode: CacheMode = CacheMode.OFF,
    ) -> ExactCacheResult:
        """Resolve L1 then approved L2 after authentication and rate limiting."""
        if mode is not CacheMode.SEMANTIC or self._embedding is None:
            return await exact.resolve(
                tenant,
                request,
                generate=generate,
                policy=policy,
                routing_policy_version=routing_policy_version,
                mode=mode,
            )
        decision = policy.evaluate(tenant, request, mode=mode)
        if not decision.exact_allowed or decision.approved_intent is None:
            return ExactCacheResult(await generate(), CacheOutcome.BYPASS)
        key = exact_cache_key(
            tenant,
            request,
            routing_policy_version=routing_policy_version,
            policy_version=policy.version,
        )
        try:
            entry = await exact.get(key)
        except CacheUnavailable:
            return ExactCacheResult(await generate(), CacheOutcome.BYPASS)
        if entry is not None:
            return ExactCacheResult(entry.answer, CacheOutcome.HIT_L1)

        context = _scope(
            tenant,
            request,
            routing_policy_version,
            policy.version,
            decision.approved_intent,
        )
        try:
            embedding = await self._embedding.embed(request.messages[-1].content)
            entry = await self.find(context, embedding)
        except (EmbeddingUnavailable, SemanticCacheUnavailable):
            return ExactCacheResult(await generate(), CacheOutcome.BYPASS)
        if entry is not None:
            try:
                await exact.put(key, entry, self._ttl_s)
            except CacheUnavailable:
                pass
            if entry.expires_at > datetime.now(UTC):
                return ExactCacheResult(entry.answer, CacheOutcome.HIT_L2)

        answer = await generate()
        entry = CacheEntry(
            answer,
            datetime.now(UTC) + timedelta(seconds=self._ttl_s),
            context.approved_intent,
        )
        try:
            await self.put(context, embedding, entry)
            await exact.put(key, entry, self._ttl_s)
        except (SemanticCacheUnavailable, CacheUnavailable):
            return ExactCacheResult(answer, CacheOutcome.BYPASS)
        return ExactCacheResult(answer, CacheOutcome.MISS)


def _scope(
    tenant: TenantContext,
    request: ProviderRequest,
    route_version: str,
    policy_version: str,
    approved_intent: str,
) -> SemanticScope:
    context_hash = _hash_json(
        {
            "model": request.model,
            "generation": _generation_params(request),
            "system": [message.content for message in request.messages[:-1]],
            "route": route_version,
            "policy": policy_version,
        }
    )
    return SemanticScope(
        tenant.tenant_id, tenant.user_scope, context_hash, approved_intent
    )


def _vector(embedding: tuple[float, ...]) -> str:
    if len(embedding) != EMBEDDING_DIMENSION or not isclose(
        hypot(*embedding), 1, rel_tol=1e-5, abs_tol=1e-5
    ):
        raise SemanticCacheUnavailable()
    return json.dumps(embedding, separators=(",", ":"), allow_nan=False)
