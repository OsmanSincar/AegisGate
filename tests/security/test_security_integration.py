import asyncio
import hmac
import secrets
from uuid import UUID, uuid4

import pytest
from storage.test_storage_integration import (
    isolated_storage_config as isolated_storage_config,
)

from app.security import (
    AuthService,
    InvalidAPIKey,
    RateLimiter,
    SecurityStoreUnavailable,
    TenantContext,
)
from app.storage import StorageConfig, build_rate_limit_key, run_async, storage_lifespan
from app.storage.postgres import PostgresPool
from app.storage.redis import RedisStore
from scripts.provision_key import TenantNotActive, provision_key


def test_provision_authenticate_and_reject_invalid_revoked_or_inactive_keys(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        async with storage_lifespan(
            isolated_storage_config, run_migrations=True
        ) as storage:
            tenant_id, inactive_tenant = uuid4(), uuid4()
            secret = secrets.token_bytes(32)
            models = {tenant_id: {"chat"}}
            auth = AuthService(
                storage.postgres, hmac_secret=secret, allowed_models=models
            )
            models[tenant_id].add("other")
            async with storage.postgres.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO tenants (id, name) VALUES (%s, %s)",
                    (tenant_id, "test"),
                )
                await conn.execute(
                    "INSERT INTO tenants (id, name, active) VALUES (%s, %s, false)",
                    (inactive_tenant, "inactive"),
                )

            with pytest.raises(TenantNotActive):
                await provision_key(
                    storage.postgres, tenant_id=inactive_tenant, hmac_secret=secret
                )
            key = await provision_key(
                storage.postgres, tenant_id=tenant_id, hmac_secret=secret
            )
            context = await auth.authenticate(key)
            assert context.tenant_id == tenant_id
            assert context.user_scope == str(context.key_id)
            assert context.allowed_models == frozenset({"chat"})
            default_models = AuthService(
                storage.postgres, hmac_secret=secret, allowed_models={}
            )
            assert (
                await default_models.authenticate(key)
            ).allowed_models == frozenset()

            async with storage.postgres.pool.connection() as conn:
                cursor = await conn.execute(
                    "SELECT key_digest FROM api_keys WHERE id = %s", (context.key_id,)
                )
                assert await cursor.fetchone() == (
                    hmac.digest(secret, key.encode("ascii"), "sha256").hex(),
                )

            for invalid in ("", "Bearer " + key, "ag_" + secrets.token_urlsafe(32)):
                with pytest.raises(InvalidAPIKey, match="^Invalid API key$"):
                    await auth.authenticate(invalid)
            other_secret = AuthService(
                storage.postgres, hmac_secret=secrets.token_bytes(32), allowed_models={}
            )
            with pytest.raises(InvalidAPIKey):
                await other_secret.authenticate(key)

            async with storage.postgres.pool.connection() as conn:
                await conn.execute(
                    "UPDATE api_keys SET revoked_at = CURRENT_TIMESTAMP WHERE id = %s",
                    (context.key_id,),
                )
            with pytest.raises(InvalidAPIKey):
                await auth.authenticate(key)

            second_key = await provision_key(
                storage.postgres, tenant_id=tenant_id, hmac_secret=secret
            )
            second_context = await auth.authenticate(second_key)
            assert second_context.user_scope != context.user_scope
            async with storage.postgres.pool.connection() as conn:
                await conn.execute(
                    "UPDATE api_keys SET active = false WHERE id = %s",
                    (second_context.key_id,),
                )
            with pytest.raises(InvalidAPIKey):
                await auth.authenticate(second_key)

            third_key = await provision_key(
                storage.postgres, tenant_id=tenant_id, hmac_secret=secret
            )
            async with storage.postgres.pool.connection() as conn:
                await conn.execute(
                    "UPDATE tenants SET active = false WHERE id = %s", (tenant_id,)
                )
            with pytest.raises(InvalidAPIKey):
                await auth.authenticate(third_key)

    run_async(run())


def test_closed_auth_store_fails_closed() -> None:
    auth = AuthService(
        PostgresPool(StorageConfig()),
        hmac_secret=secrets.token_bytes(32),
        allowed_models={},
    )
    with pytest.raises(SecurityStoreUnavailable, match="^Security store unavailable$"):
        run_async(auth.authenticate("ag_" + secrets.token_urlsafe(32)))


def _context(tenant_id: UUID | None = None) -> TenantContext:
    key_id = uuid4()
    return TenantContext(tenant_id or uuid4(), key_id, str(key_id), frozenset())


def test_concurrent_redis_quota_is_shared_across_keys_but_not_tenants(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        redis_a = RedisStore(isolated_storage_config)
        redis_b = RedisStore(isolated_storage_config)
        await redis_a.open()
        try:
            await redis_b.open()
            try:
                first = RateLimiter(redis_a, quota=7)
                second = RateLimiter(redis_b, quota=7)
                tenant = uuid4()
                keys = (_context(tenant), _context(tenant))
                other = _context()
                outcomes, other_outcomes = await asyncio.gather(
                    asyncio.gather(
                        *(
                            limiter.allow(keys[i % 2])
                            for i in range(20)
                            for limiter in (first, second)
                        )
                    ),
                    asyncio.gather(*(second.allow(other) for _ in range(4))),
                )
                accepted = [result for result in outcomes if result.allowed]
                denied = [result for result in outcomes if not result.allowed]
                assert len(accepted) == 7 and len(denied) == 33
                assert sorted(item.remaining for item in accepted) == list(range(7))
                assert all(item.retry_after_seconds is None for item in accepted)
                assert all(
                    item.remaining == 0 and 1 <= item.retry_after_seconds <= 60
                    for item in denied
                )
                assert all(item.allowed for item in other_outcomes)
                key = build_rate_limit_key(str(tenant), 60)
                assert await redis_a.client.get(key) == b"7"
                assert 0 < await redis_a.client.pttl(key) <= 60_000
            finally:
                await redis_b.close()
        finally:
            await redis_a.close()

    run_async(run())


def test_redis_window_expires_and_denials_do_not_extend_it(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        redis = RedisStore(isolated_storage_config)
        await redis.open()
        try:
            context = _context()
            key = build_rate_limit_key(str(context.tenant_id), 1)
            limiter = RateLimiter(redis, quota=1, window_s=1)
            assert (await limiter.allow(context)).allowed
            deadline = await redis.client.pexpiretime(key)
            denied = await limiter.allow(context)
            assert not denied.allowed and denied.retry_after_seconds == 1
            assert await redis.client.pexpiretime(key) == deadline

            async with asyncio.timeout(4):
                while await redis.client.exists(key):
                    await asyncio.sleep(0.02)
            assert (await limiter.allow(context)).allowed
            assert await redis.client.pexpiretime(key) > deadline
        finally:
            await redis.close()

    run_async(run())


def test_real_redis_corrupt_counter_and_timeout_fail_closed(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        redis = RedisStore(isolated_storage_config)
        await redis.open()
        try:
            context = _context()
            key = build_rate_limit_key(str(context.tenant_id), 60)
            limiter = RateLimiter(redis, quota=1)
            await redis.client.set(key, 1)
            with pytest.raises(
                SecurityStoreUnavailable, match="^Security store unavailable$"
            ):
                await limiter.allow(context)
            assert await redis.client.pttl(key) == -1

            blocked = _context()
            await redis.client.execute_command("CLIENT", "PAUSE", 500, "ALL")
            with pytest.raises(
                SecurityStoreUnavailable, match="^Security store unavailable$"
            ):
                await RateLimiter(redis, quota=1, timeout_s=0.05).allow(blocked)
            assert await redis.client.ping()
        finally:
            await redis.close()

        with pytest.raises(SecurityStoreUnavailable):
            await limiter.allow(_context())

    run_async(run())
