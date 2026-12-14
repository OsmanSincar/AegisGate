import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from math import floor, isfinite

from pydantic import TypeAdapter, ValidationError
from redis.exceptions import RedisError

from app.cache.policy import (
    CachePolicy,
    _generation_params,
    _hash_json,
    canonical_request_hash,
    is_cacheable_response,
)
from app.cache.types import (
    CacheContext,
    CacheEntry,
    CacheMode,
    CacheOutcome,
    ExactCacheResult,
)
from app.providers.base import ProviderRequest, ProviderResponse
from app.security.auth import TenantContext
from app.storage.config import build_exact_cache_key
from app.storage.redis import RedisStore

_ENTRY = TypeAdapter(CacheEntry)


class CacheUnavailable(Exception):
    def __init__(self) -> None:
        super().__init__("Exact cache unavailable")


def exact_cache_key(
    tenant: TenantContext,
    request: ProviderRequest,
    *,
    routing_policy_version: str,
    policy_version: str,
) -> str:
    if not routing_policy_version.strip() or not policy_version.strip():
        raise ValueError("Cache keys require routing and cache policy versions")
    context = CacheContext(
        tenant_id=tenant.tenant_id,
        user_scope=tenant.user_scope,
        logical_model=request.model,
        routing_policy_version=routing_policy_version,
        system_prompt_hash=_hash_json(
            [
                message.content
                for message in request.messages
                if message.role == "system"
            ]
        ),
        generation_params_hash=_hash_json(_generation_params(request)),
        policy_version=policy_version,
    )
    scope = asdict(context)
    scope["tenant_id"] = str(context.tenant_id)
    return build_exact_cache_key(_hash_json(scope), canonical_request_hash(request))


class ExactCache:
    """Bounded optional Redis reads and writes for eligible exact requests."""

    def __init__(
        self,
        redis: RedisStore,
        *,
        ttl_s: int = 300,
        timeout_s: float = 0.25,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._validate_ttl(ttl_s)
        if not isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("Cache timeout must be finite and positive")
        self._redis = redis
        self._ttl_s = ttl_s
        self._timeout_s = timeout_s
        self._clock = clock

    async def get(self, key: str) -> CacheEntry | None:
        if not self._redis.is_open:
            raise CacheUnavailable()
        try:
            async with asyncio.timeout(self._timeout_s):
                raw = await self._redis.client.get(key)
        except (RedisError, TimeoutError):
            raise CacheUnavailable() from None

        if raw is None:
            return None
        try:
            entry = _ENTRY.validate_json(raw, strict=True)
        except (ValidationError, TypeError):
            raise CacheUnavailable() from None

        if entry.expires_at <= self._clock() or not is_cacheable_response(entry.answer):
            return None
        return replace(entry, answer=replace(entry.answer, usage=None))

    async def put(self, key: str, entry: CacheEntry, ttl_s: int) -> None:
        self._validate_ttl(ttl_s)
        if not is_cacheable_response(entry.answer):
            return
        remaining_ms = floor((entry.expires_at - self._clock()).total_seconds() * 1000)
        ttl_ms = min(ttl_s * 1000, remaining_ms)
        if ttl_ms <= 0:
            return
        if not self._redis.is_open:
            raise CacheUnavailable()

        stored_entry = replace(entry, answer=replace(entry.answer, usage=None))
        payload = _ENTRY.dump_json(stored_entry)
        try:
            async with asyncio.timeout(self._timeout_s):
                written = await self._redis.client.set(key, payload, px=ttl_ms)
        except (RedisError, TimeoutError):
            raise CacheUnavailable() from None
        if written is not True:
            raise CacheUnavailable()

    async def resolve(
        self,
        tenant: TenantContext,
        request: ProviderRequest,
        *,
        generate: Callable[[], Awaitable[ProviderResponse]],
        policy: CachePolicy,
        routing_policy_version: str,
        mode: CacheMode = CacheMode.OFF,
    ) -> ExactCacheResult:
        """Run an L1 lookup after security checks; invoke the supplier only on miss or bypass."""
        decision = policy.evaluate(tenant, request, mode=mode)
        if not decision.exact_allowed:
            return ExactCacheResult(await generate(), CacheOutcome.BYPASS)

        key = exact_cache_key(
            tenant,
            request,
            routing_policy_version=routing_policy_version,
            policy_version=policy.version,
        )
        try:
            entry = await self.get(key)
        except CacheUnavailable:
            return ExactCacheResult(await generate(), CacheOutcome.BYPASS)
        if entry is not None:
            return ExactCacheResult(entry.answer, CacheOutcome.HIT_L1)

        answer = await generate()
        entry = CacheEntry(
            answer,
            self._clock() + timedelta(seconds=self._ttl_s),
            decision.approved_intent,
        )
        try:
            await self.put(key, entry, self._ttl_s)
        except CacheUnavailable:
            return ExactCacheResult(answer, CacheOutcome.BYPASS)
        return ExactCacheResult(answer, CacheOutcome.MISS)

    @staticmethod
    def _validate_ttl(ttl_s: int) -> None:
        if type(ttl_s) is not int or ttl_s <= 0:
            raise ValueError("Cache TTL must be a positive whole number of seconds")
