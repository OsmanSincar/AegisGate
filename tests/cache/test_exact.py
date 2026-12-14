import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from app.cache import (
    CacheEntry,
    CacheMode,
    CacheOutcome,
    CachePolicy,
    ExactCache,
    canonical_request_hash,
    exact_cache_key,
)
from app.providers import (
    MockProvider,
    MockStep,
    ProviderMessage,
    ProviderRequest,
    ProviderResponse,
    ProviderUsage,
)
from app.security.auth import TenantContext
from app.storage import RedisStore, StorageConfig, run_async
from tests.storage.test_storage_integration import (
    isolated_storage_config as isolated_storage_config,
)

REQUEST = ProviderRequest(
    "chat",
    (
        ProviderMessage("system", "Use public product information."),
        ProviderMessage("user", "What colors exist?"),
        ProviderMessage("assistant", "Red and blue."),
        ProviderMessage("user", "What about the mini model?"),
    ),
    0,
    32,
    "first",
)


def _tenant(tenant_id: UUID | None = None) -> TenantContext:
    key_id = uuid4()
    return TenantContext(
        tenant_id or uuid4(), key_id, str(key_id), frozenset({"chat", "other"})
    )


def _key(tenant: TenantContext, request: ProviderRequest = REQUEST) -> str:
    return exact_cache_key(
        tenant, request, routing_policy_version="route-v1", policy_version="cache-v1"
    )


def test_canonical_hash_ignores_request_id_and_normalizes_numeric_zero() -> None:
    duplicate = replace(REQUEST, request_id="another", temperature=-0.0)
    assert canonical_request_hash(REQUEST) == canonical_request_hash(duplicate)
    tenant = _tenant()
    assert _key(tenant) == _key(tenant, duplicate)
    assert "public product" not in _key(tenant)
    assert str(tenant.tenant_id) not in _key(tenant)


def test_request_hash_covers_model_parameters_roles_text_and_order() -> None:
    changed = [
        replace(REQUEST, model="other"),
        replace(REQUEST, temperature=0.5),
        replace(REQUEST, max_tokens=33),
        replace(REQUEST, messages=tuple(reversed(REQUEST.messages))),
        replace(REQUEST, messages=REQUEST.messages[:-1]),
        replace(
            REQUEST,
            messages=(
                ProviderMessage("user", REQUEST.messages[0].content),
                *REQUEST.messages[1:],
            ),
        ),
        replace(
            REQUEST,
            messages=(
                ProviderMessage("system", REQUEST.messages[0].content + " "),
                *REQUEST.messages[1:],
            ),
        ),
    ]
    hashes = {canonical_request_hash(request) for request in [REQUEST, *changed]}
    assert len(hashes) == 1 + len(changed)


def test_key_isolates_verified_scope_and_policy_versions() -> None:
    tenant = _tenant()
    assert (
        len(
            {
                _key(tenant),
                _key(_tenant(tenant.tenant_id)),
                _key(replace(tenant, tenant_id=uuid4())),
                exact_cache_key(
                    tenant,
                    REQUEST,
                    routing_policy_version="route-v2",
                    policy_version="cache-v1",
                ),
                exact_cache_key(
                    tenant,
                    REQUEST,
                    routing_policy_version="route-v1",
                    policy_version="cache-v2",
                ),
            }
        )
        == 5
    )


def test_real_redis_miss_hit_and_no_provider_or_embedding_on_hit(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        tenant = _tenant()
        policy = CachePolicy(
            version="cache-v1",
            exact_allowlist={tenant.tenant_id: {canonical_request_hash(REQUEST)}},
        )
        usage = ProviderUsage(3, 2, 5)
        provider = MockProvider([MockStep(text="Red", usage=usage)])
        embedding = AsyncMock(return_value=None)

        async def downstream() -> ProviderResponse:
            await embedding()
            return await provider.generate(REQUEST, timeout_s=1)

        redis = RedisStore(isolated_storage_config)
        await redis.open()
        try:
            cache = ExactCache(redis)
            first = await cache.resolve(
                tenant,
                REQUEST,
                policy=policy,
                mode=CacheMode.EXACT,
                routing_policy_version="route-v1",
                generate=downstream,
            )
            assert first.outcome is CacheOutcome.MISS
            assert first.response.usage == usage
            ttl_ms = await redis.client.pttl(_key(tenant))
            assert 295_000 <= ttl_ms <= 300_000
            deadline = await redis.client.pexpiretime(_key(tenant))

            second = await cache.resolve(
                tenant,
                replace(REQUEST, request_id="next"),
                policy=policy,
                mode=CacheMode.EXACT,
                routing_policy_version="route-v1",
                generate=downstream,
            )
            assert second.outcome is CacheOutcome.HIT_L1
            assert second.response == replace(first.response, usage=None)
            embedding.assert_awaited_once()
            assert await redis.client.pexpiretime(_key(tenant)) == deadline
        finally:
            await redis.close()

    run_async(run())


def test_real_redis_different_contexts_miss(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        tenant = _tenant()
        different_system = replace(
            REQUEST,
            messages=(
                ProviderMessage("system", "Use the manual."),
                *REQUEST.messages[1:],
            ),
        )
        redis = RedisStore(isolated_storage_config)
        await redis.open()
        try:
            cache = ExactCache(redis)
            response = await MockProvider([MockStep()]).generate(REQUEST, timeout_s=1)
            await cache.put(
                _key(tenant),
                CacheEntry(response, datetime.now(UTC) + timedelta(seconds=10)),
                10,
            )
            assert await cache.get(_key(tenant)) is not None
            assert await cache.get(_key(_tenant(tenant.tenant_id))) is None
            assert await cache.get(_key(replace(tenant, tenant_id=uuid4()))) is None
            assert await cache.get(_key(tenant, different_system)) is None
            assert (
                await cache.get(_key(tenant, replace(REQUEST, max_tokens=33))) is None
            )
        finally:
            await redis.close()

    run_async(run())


def test_real_redis_ttl_cannot_outlive_entry_and_expired_entry_is_not_written(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        now = datetime.now(UTC)
        redis = RedisStore(isolated_storage_config)
        await redis.open()
        try:
            cache = ExactCache(redis, clock=lambda: now)
            key = _key(_tenant())
            response = await MockProvider([MockStep()]).generate(REQUEST, timeout_s=1)
            entry = CacheEntry(response, now + timedelta(seconds=1))
            await cache.put(key, entry, ttl_s=300)
            assert 0 < await redis.client.pttl(key) <= 1000
            assert await cache.get(key) == entry
            async with asyncio.timeout(4):
                while await redis.client.exists(key):
                    await asyncio.sleep(0.02)
            assert await cache.get(key) is None
            await cache.put(key, replace(entry, expires_at=now), ttl_s=30)
            assert not await redis.client.exists(key)
        finally:
            await redis.close()

    run_async(run())


def test_policy_bypass_does_not_lookup_or_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = _tenant()
    cache = ExactCache(RedisStore(StorageConfig()))
    lookup = AsyncMock(side_effect=AssertionError("cache read on policy bypass"))
    write = AsyncMock(side_effect=AssertionError("cache write on policy bypass"))
    monkeypatch.setattr(cache, "get", lookup)
    monkeypatch.setattr(cache, "put", write)
    result = run_async(
        cache.resolve(
            tenant,
            REQUEST,
            policy=CachePolicy(version="cache-v1"),
            routing_policy_version="route-v1",
            generate=AsyncMock(
                return_value=ProviderResponse("answer", "chat", "mock", "stop")
            ),
        )
    )
    assert result.outcome is CacheOutcome.BYPASS
    lookup.assert_not_awaited()
    write.assert_not_awaited()


def test_real_redis_invalid_entry_and_timeout_bypass_to_mock_provider(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        tenant = _tenant()
        policy = CachePolicy(
            version="cache-v1",
            exact_allowlist={tenant.tenant_id: {canonical_request_hash(REQUEST)}},
        )
        provider = MockProvider([MockStep(text="invalid"), MockStep(text="timeout")])

        async def generate() -> ProviderResponse:
            return await provider.generate(REQUEST, timeout_s=1)

        redis = RedisStore(isolated_storage_config)
        await redis.open()
        try:
            cache = ExactCache(redis, timeout_s=0.05)
            await redis.client.set(_key(tenant), b"invalid entry", ex=30)
            invalid = await cache.resolve(
                tenant,
                REQUEST,
                policy=policy,
                mode=CacheMode.EXACT,
                routing_policy_version="route-v1",
                generate=generate,
            )
            assert (
                invalid.outcome is CacheOutcome.BYPASS
                and invalid.response.text == "invalid"
            )

            await redis.client.execute_command("CLIENT", "PAUSE", 500, "ALL")
            unavailable = await cache.resolve(
                tenant,
                REQUEST,
                policy=policy,
                mode=CacheMode.EXACT,
                routing_policy_version="route-v1",
                generate=generate,
            )
            assert (
                unavailable.outcome is CacheOutcome.BYPASS
                and unavailable.response.text == "timeout"
            )
            assert await redis.client.ping()
        finally:
            await redis.close()

    run_async(run())
