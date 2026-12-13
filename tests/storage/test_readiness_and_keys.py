import asyncio

import pytest

from app.storage import (
    EMBEDDING_DIMENSION,
    EMBEDDING_MODEL_ID,
    StorageConfig,
    StorageManager,
    build_exact_cache_key,
    build_rate_limit_key,
    check_readiness,
    discover_migrations,
    run_async,
)


def test_embedding_dimension_and_migration_contract() -> None:
    assert EMBEDDING_MODEL_ID == "intfloat/multilingual-e5-small"
    assert EMBEDDING_DIMENSION == 384

    migrations = discover_migrations()
    assert len(migrations) >= 1
    initial = migrations[0]
    assert initial.version == "0001_initial_schema.sql"
    assert "vector(384)" in initial.sql
    assert "CREATE TABLE IF NOT EXISTS tenants" in initial.sql
    assert "CREATE TABLE IF NOT EXISTS api_keys" in initial.sql
    assert "CREATE TABLE IF NOT EXISTS semantic_entries" in initial.sql
    assert "CREATE TABLE IF NOT EXISTS request_metrics" in initial.sql


def test_redis_key_builders_are_collision_safe() -> None:
    key_a = build_rate_limit_key("tenant:alpha", "1700000000")
    key_b = build_rate_limit_key("tenant", "alpha:1700000000")
    assert key_a != key_b
    assert key_a.startswith("aegis:v1:rate:")

    exact_a = build_exact_cache_key("scope:1", "req:2")
    exact_b = build_exact_cache_key("scope", "1:req:2")
    assert exact_a != exact_b
    assert exact_a.startswith("aegis:v1:exact:")

    with pytest.raises(ValueError):
        build_rate_limit_key("   ", 10)
    with pytest.raises(ValueError):
        build_exact_cache_key("", "abc")


def test_readiness_fails_safely_without_leaking_secrets() -> None:
    secret_dsn = "postgresql://admin:TOP_SECRET_PASSWORD_123@db.internal:5432/prod"
    secret_redis = "redis://:SUPER_SECRET_REDIS_TOKEN@redis.internal:6379/0"

    async def failing_pg() -> bool:
        raise RuntimeError(f"Connection failed for {secret_dsn}")

    async def slow_redis() -> bool:
        await asyncio.sleep(0.5)
        raise RuntimeError(f"Timeout talking to {secret_redis}")

    status = run_async(
        check_readiness(
            postgres_probe=failing_pg,
            redis_probe=slow_redis,
            timeout_s=0.05,
        )
    )
    assert status.status == "degraded"
    assert not status.is_ready
    assert status.http_status_code == 503
    assert status.dependencies == {
        "postgres": "unavailable",
        "redis": "unavailable",
    }
    serialized = status.model_dump_json()
    assert "TOP_SECRET_PASSWORD_123" not in serialized
    assert "SUPER_SECRET_REDIS_TOKEN" not in serialized
    assert "db.internal" not in serialized


def test_readiness_on_unopened_storage_manager() -> None:
    cfg = StorageConfig(
        database_dsn="postgresql://user:SENSITIVE_PG_SECRET@127.0.0.1:1/unreachable",
        redis_url="redis://:SENSITIVE_REDIS_SECRET@127.0.0.1:1/0",
        connect_timeout_s=0.2,
        readiness_timeout_s=0.2,
    )
    manager = StorageManager(config=cfg)
    status = run_async(manager.readiness())
    assert status.status == "degraded"
    assert status.http_status_code == 503
    assert status.dependencies == {
        "postgres": "unavailable",
        "redis": "unavailable",
    }
    assert "SENSITIVE_PG_SECRET" not in status.model_dump_json()
    assert "SENSITIVE_REDIS_SECRET" not in status.model_dump_json()
