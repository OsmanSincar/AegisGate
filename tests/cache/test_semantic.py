from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import sqrt
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from test_embedding import embedding_service as embedding_service

from app.cache import (
    CacheEntry,
    CacheMode,
    CacheOutcome,
    CachePolicy,
    ExactCache,
    canonical_request_hash,
)
from app.cache.embedding import EmbeddingService, EmbeddingUnavailable
from app.cache.exact import exact_cache_key
from app.cache.semantic import SemanticCache
from app.providers import (
    MockProvider,
    MockStep,
    ProviderMessage,
    ProviderRequest,
    ProviderResponse,
    ProviderUsage,
)
from app.security.auth import TenantContext
from app.storage import (
    RedisStore,
    StorageConfig,
    StorageManager,
    run_async,
    storage_lifespan,
)
from app.storage.postgres import PostgresPool
from tests.storage.test_storage_integration import (
    isolated_storage_config as isolated_storage_config,
)

PUBLIC = "Use public store information."
OPEN = "What time does the store open?"
PARAPHRASE = "At what time does the store open?"
CLOSE = "What time does the store close?"
AXIS = (1.0,) + (0.0,) * 383
RESPONSE = ProviderResponse(
    "9 a.m.", "actual-model", "mock", "stop", ProviderUsage(3, 2, 5)
)


def _request(
    text: str = OPEN, *, model: str = "faq", system: str = PUBLIC
) -> ProviderRequest:
    return ProviderRequest(
        model,
        (ProviderMessage("system", system), ProviderMessage("user", text)),
        0,
        32,
        "r1",
    )


def _tenant(tenant_id: UUID | None = None) -> TenantContext:
    key = uuid4()
    return TenantContext(
        tenant_id or uuid4(), key, str(key), frozenset({"faq", "other"})
    )


class LocalEmbedding:
    revision = "test-local-vector"

    def __init__(self, model: EmbeddingService | None = None) -> None:
        self.embed = (
            AsyncMock(side_effect=model.embed)
            if model
            else AsyncMock(return_value=AXIS)
        )
        if model:
            self.revision = model.revision


async def _add_tenants(storage: StorageManager, *tenants: TenantContext) -> None:
    async with storage.postgres.pool.connection() as conn:
        for tenant in tenants:
            await conn.execute(
                "INSERT INTO tenants (id, name) VALUES (%s, %s)",
                (tenant.tenant_id, "semantic cache test"),
            )


def test_real_cpu_pgvector_paraphrase_hit_is_promoted_without_new_usage(
    isolated_storage_config: StorageConfig, embedding_service: EmbeddingService
) -> None:
    async def run() -> None:
        tenant = _tenant()
        original, paraphrase, different_intent = map(
            _request, (OPEN, PARAPHRASE, CLOSE)
        )
        policy = CachePolicy(
            version="policy",
            faq_allowlist={
                tenant.tenant_id: {
                    canonical_request_hash(original): "opening",
                    canonical_request_hash(paraphrase): "opening",
                    canonical_request_hash(different_intent): "closing",
                }
            },
        )
        embedder = LocalEmbedding(embedding_service)
        generate = AsyncMock(
            side_effect=[RESPONSE, replace(RESPONSE, text="6 p.m."), RESPONSE, RESPONSE]
        )
        async with storage_lifespan(
            isolated_storage_config, run_migrations=True
        ) as storage:
            await _add_tenants(storage, tenant)
            exact = ExactCache(storage.redis)
            semantic = SemanticCache(storage.postgres, embedder, ttl_s=120)
            options = dict(
                generate=generate,
                policy=policy,
                routing_policy_version="route",
                mode=CacheMode.SEMANTIC,
            )

            assert (
                await semantic.resolve(exact, tenant, original, **options)
            ).outcome is CacheOutcome.MISS
            assert (
                await semantic.resolve(exact, tenant, original, **options)
            ).outcome is CacheOutcome.HIT_L1
            assert embedder.embed.await_count == 1

            hit = await semantic.resolve(exact, tenant, paraphrase, **options)
            assert hit.outcome is CacheOutcome.HIT_L2
            assert hit.response == replace(RESPONSE, usage=None)
            assert generate.await_count == 1
            async with storage.postgres.pool.connection() as conn:
                cursor = await conn.execute(
                    "SELECT expires_at FROM semantic_entries WHERE tenant_id = %s",
                    (tenant.tenant_id,),
                )
                row = await cursor.fetchone()
                assert row is not None
            promoted_key = exact_cache_key(
                tenant,
                paraphrase,
                routing_policy_version="route",
                policy_version=policy.version,
            )
            promoted = await exact.get(promoted_key)
            assert promoted is not None and promoted.expires_at == row[0]
            assert (
                await semantic.resolve(exact, tenant, paraphrase, **options)
            ).outcome is CacheOutcome.HIT_L1
            assert embedder.embed.await_count == 2

            # The real model ranks opening and closing highly despite their different intent.
            a = await embedding_service.embed(OPEN)
            b = await embedding_service.embed(CLOSE)
            assert sum(x * y for x, y in zip(a, b, strict=True)) >= 0.92
            different = await semantic.resolve(
                exact, tenant, different_intent, **options
            )
            assert (
                different.outcome is CacheOutcome.MISS
                and different.response.text == "6 p.m."
            )

            for changed in ("Does the store not open?", "Does the store open at 11?"):
                unapproved = await semantic.resolve(
                    exact, tenant, _request(changed), **options
                )
                assert unapproved.outcome is CacheOutcome.BYPASS
            assert embedder.embed.await_count == 3

    run_async(run())


def test_pgvector_scope_filters_tenant_user_model_system_and_generating_context(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        tenant = _tenant()
        other_tenant = _tenant()
        other_user = _tenant(tenant.tenant_id)
        original, paraphrase = _request(), _request(PARAPHRASE)
        changed_model = _request(PARAPHRASE, model="other")
        changed_system = _request(PARAPHRASE, system="Use the holiday schedule.")
        changed_tokens = replace(paraphrase, max_tokens=33)
        allowed = {
            canonical_request_hash(request): "same intent"
            for request in (
                original,
                paraphrase,
                changed_model,
                changed_system,
                changed_tokens,
            )
        }
        approvals = {tenant.tenant_id: allowed, other_tenant.tenant_id: allowed}
        policy = CachePolicy(version="policy", faq_allowlist=approvals)
        embedder = LocalEmbedding()
        generate = AsyncMock(return_value=RESPONSE)
        async with storage_lifespan(
            isolated_storage_config, run_migrations=True
        ) as storage:
            await _add_tenants(storage, tenant, other_tenant)
            exact = ExactCache(storage.redis)
            semantic = SemanticCache(storage.postgres, embedder)
            options = dict(
                generate=generate,
                policy=policy,
                routing_policy_version="route",
                mode=CacheMode.SEMANTIC,
            )
            assert (
                await semantic.resolve(exact, tenant, original, **options)
            ).outcome is CacheOutcome.MISS

            # Each scope differs in exactly one authorizing field, with identical vectors.
            for scoped_tenant, request, changes in (
                (other_tenant, paraphrase, {}),
                (other_user, paraphrase, {}),
                (tenant, changed_model, {}),
                (tenant, changed_system, {}),
                (tenant, changed_tokens, {}),
                (tenant, paraphrase, {"routing_policy_version": "other-route"}),
                (
                    tenant,
                    paraphrase,
                    {
                        "policy": CachePolicy(
                            version="other-policy", faq_allowlist=approvals
                        )
                    },
                ),
            ):
                result = await semantic.resolve(
                    exact, scoped_tenant, request, **(options | changes)
                )
                assert result.outcome is CacheOutcome.MISS

            embedder.revision = "another local revision"
            assert (
                await semantic.resolve(exact, tenant, paraphrase, **options)
            ).outcome is CacheOutcome.MISS

    run_async(run())


def test_conflicting_pgvector_answers_are_a_miss(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        tenant = _tenant()
        requests = tuple(
            map(
                _request,
                (OPEN, PARAPHRASE, "When does the shop open?"),
            )
        )
        policy = CachePolicy(
            version="policy",
            faq_allowlist={
                tenant.tenant_id: {
                    canonical_request_hash(request): "opening" for request in requests
                }
            },
        )
        embedder = LocalEmbedding()
        # A and B do not match each other. The middle vector clears the threshold for both.
        rotated = (0.88, sqrt(1 - 0.88**2)) + (0.0,) * 382
        midpoint = tuple(
            (a + b) / sqrt(2 + 2 * 0.88) for a, b in zip(AXIS, rotated, strict=True)
        )
        embedder.embed.side_effect = [AXIS, rotated, midpoint]
        generate = AsyncMock(
            side_effect=[replace(RESPONSE, text=text) for text in ("9", "10", "11")]
        )
        async with storage_lifespan(
            isolated_storage_config, run_migrations=True
        ) as storage:
            await _add_tenants(storage, tenant)
            exact = ExactCache(storage.redis)
            semantic = SemanticCache(storage.postgres, embedder)
            options = dict(
                generate=generate,
                policy=policy,
                routing_policy_version="route",
                mode=CacheMode.SEMANTIC,
            )
            for request in requests[:3]:
                assert (
                    await semantic.resolve(exact, tenant, request, **options)
                ).outcome is CacheOutcome.MISS
            assert generate.await_count == 3

    run_async(run())


def test_embedding_error_dimension_and_postgres_timeout_bypass(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        tenant = _tenant()
        policy = CachePolicy(
            version="policy",
            faq_allowlist={
                tenant.tenant_id: {canonical_request_hash(_request()): "opening"}
            },
        )
        embedder = LocalEmbedding()
        embedder.embed.side_effect = [EmbeddingUnavailable(), (1.0,), AXIS]
        generate = AsyncMock(return_value=RESPONSE)
        async with storage_lifespan(
            isolated_storage_config, run_migrations=True
        ) as storage:
            await _add_tenants(storage, tenant)
            exact = ExactCache(storage.redis)
            semantic = SemanticCache(storage.postgres, embedder, timeout_s=0.05)
            options = dict(
                generate=generate,
                policy=policy,
                routing_policy_version="route",
                mode=CacheMode.SEMANTIC,
            )
            for _ in range(2):
                result = await semantic.resolve(exact, tenant, _request(), **options)
                assert (
                    result.outcome is CacheOutcome.BYPASS
                    and result.response == RESPONSE
                )
            async with storage.postgres.pool.connection() as blocked:
                await blocked.execute(
                    "LOCK TABLE semantic_entries IN ACCESS EXCLUSIVE MODE"
                )
                result = await semantic.resolve(exact, tenant, _request(), **options)
                assert (
                    result.outcome is CacheOutcome.BYPASS
                    and result.response == RESPONSE
                )
            assert generate.await_count == 3
            assert (
                await exact.get(
                    exact_cache_key(
                        tenant,
                        _request(),
                        routing_policy_version="route",
                        policy_version="policy",
                    )
                )
                is None
            )

    run_async(run())


def test_pgvector_expiry_misses_with_an_identical_vector(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        tenant = _tenant()
        original, paraphrase = _request(), _request(PARAPHRASE)
        policy = CachePolicy(
            version="policy",
            faq_allowlist={
                tenant.tenant_id: {
                    canonical_request_hash(request): "opening"
                    for request in (original, paraphrase)
                }
            },
        )
        generate = AsyncMock(
            side_effect=[RESPONSE, replace(RESPONSE, text="new answer")]
        )
        async with storage_lifespan(
            isolated_storage_config, run_migrations=True
        ) as storage:
            await _add_tenants(storage, tenant)
            exact = ExactCache(storage.redis)
            cache = SemanticCache(storage.postgres, LocalEmbedding())
            options = dict(
                generate=generate,
                policy=policy,
                routing_policy_version="route",
                mode=CacheMode.SEMANTIC,
            )
            assert (
                await cache.resolve(exact, tenant, original, **options)
            ).outcome is CacheOutcome.MISS
            async with storage.postgres.pool.connection() as conn:
                await conn.execute(
                    "UPDATE semantic_entries SET expires_at = statement_timestamp() WHERE tenant_id = %s",
                    (tenant.tenant_id,),
                )
            expired = await cache.resolve(exact, tenant, paraphrase, **options)
            assert (
                expired.outcome is CacheOutcome.MISS
                and expired.response.text == "new answer"
            )
            assert generate.await_count == 2

    run_async(run())


@pytest.mark.parametrize("invalid_model", [False, True], ids=["missing", "invalid"])
def test_start_without_model_preserves_l1_hits_and_generation(
    isolated_storage_config: StorageConfig,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    invalid_model: bool,
) -> None:
    model_dir = tmp_path / "private-model-directory"
    if invalid_model:
        model_dir.mkdir()
        (model_dir / "model.onnx").write_bytes(b"not the pinned model")

    async def run() -> None:
        tenant = _tenant()
        warm_request, fresh_request = _request(), _request(PARAPHRASE)
        policy = CachePolicy(
            version="policy",
            faq_allowlist={
                tenant.tenant_id: {
                    canonical_request_hash(request): "opening"
                    for request in (warm_request, fresh_request)
                }
            },
        )
        redis = RedisStore(isolated_storage_config)
        await redis.open()
        try:
            exact = ExactCache(redis)
            with patch.object(
                EmbeddingService, "load", wraps=EmbeddingService.load
            ) as load:
                semantic = await SemanticCache.start(
                    PostgresPool(isolated_storage_config), model_dir=model_dir
                )
                warm_key = exact_cache_key(
                    tenant,
                    warm_request,
                    routing_policy_version="route",
                    policy_version=policy.version,
                )
                await exact.put(
                    warm_key,
                    CacheEntry(
                        RESPONSE, datetime.now(UTC) + timedelta(seconds=30), "opening"
                    ),
                    ttl_s=30,
                )
                mock_provider = MockProvider([MockStep(text="fresh answer")])
                dispatch = AsyncMock(wraps=mock_provider.generate)

                async def generate() -> ProviderResponse:
                    return await dispatch(fresh_request, timeout_s=1)

                options = dict(
                    generate=generate,
                    policy=policy,
                    routing_policy_version="route",
                    mode=CacheMode.SEMANTIC,
                )
                hit = await semantic.resolve(exact, tenant, warm_request, **options)
                assert hit.outcome is CacheOutcome.HIT_L1
                assert hit.response == replace(RESPONSE, usage=None)
                dispatch.assert_not_awaited()

                miss = await semantic.resolve(exact, tenant, fresh_request, **options)
                assert miss.outcome is CacheOutcome.MISS
                assert miss.response.text == "fresh answer"
                next_hit = await semantic.resolve(
                    exact, tenant, fresh_request, **options
                )
                assert next_hit.outcome is CacheOutcome.HIT_L1
                assert next_hit.response.text == "fresh answer"
                dispatch.assert_awaited_once()
                load.assert_awaited_once()
        finally:
            await redis.close()

    run_async(run())
    records = [
        record for record in caplog.records if record.name == "app.cache.semantic"
    ]
    assert [(record.getMessage(), record.exc_info) for record in records] == [
        ("Semantic cache disabled: local embedding model unavailable", None)
    ]


def test_start_with_valid_model_preserves_semantic_hit(
    isolated_storage_config: StorageConfig, embedding_service: EmbeddingService
) -> None:
    async def run() -> None:
        tenant = _tenant()
        original, paraphrase = _request(), _request(PARAPHRASE)
        policy = CachePolicy(
            version="policy",
            faq_allowlist={
                tenant.tenant_id: {
                    canonical_request_hash(request): "opening"
                    for request in (original, paraphrase)
                }
            },
        )
        generate = AsyncMock(return_value=RESPONSE)
        async with storage_lifespan(
            isolated_storage_config, run_migrations=True
        ) as storage:
            await _add_tenants(storage, tenant)
            exact = ExactCache(storage.redis)
            with patch.object(
                EmbeddingService, "load", return_value=embedding_service
            ) as load:
                semantic = await SemanticCache.start(storage.postgres)
                options = dict(
                    generate=generate,
                    policy=policy,
                    routing_policy_version="route",
                    mode=CacheMode.SEMANTIC,
                )
                miss = await semantic.resolve(exact, tenant, original, **options)
                hit = await semantic.resolve(exact, tenant, paraphrase, **options)
                assert miss.outcome is CacheOutcome.MISS
                assert hit.outcome is CacheOutcome.HIT_L2
                assert hit.response == replace(RESPONSE, usage=None)
                generate.assert_awaited_once()
                load.assert_awaited_once()

    run_async(run())
