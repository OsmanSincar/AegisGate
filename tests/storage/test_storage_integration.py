import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from app.storage import (
    EMBEDDING_DIMENSION,
    MigrationError,
    StorageConfig,
    StorageManager,
    apply_migrations,
    build_exact_cache_key,
    build_rate_limit_key,
    cleanup_expired_semantic_entries,
    run_async,
    storage_lifespan,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _run_compose(
    project_name: str,
    env: dict[str, str],
    *args: str,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        "docker",
        "compose",
        "-f",
        str(REPO_ROOT / "compose.yaml"),
        "-p",
        project_name,
        *args,
    ]
    return subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=check,
    )


@pytest.fixture(scope="module")
def isolated_storage_config() -> Iterator[StorageConfig]:
    pg_port = _pick_free_port()
    redis_port = _pick_free_port()
    while redis_port == pg_port:
        redis_port = _pick_free_port()

    project_name = f"aegisgate_t002_{uuid4().hex[:8]}"
    pg_user = "aegis_test_user"
    pg_password = f"ephemeral_{uuid4().hex}"
    pg_db = f"aegis_test_{uuid4().hex[:8]}"

    env = os.environ.copy()
    env.update(
        {
            "AEGISGATE_POSTGRES_USER": pg_user,
            "AEGISGATE_POSTGRES_PASSWORD": pg_password,
            "AEGISGATE_POSTGRES_DB": pg_db,
            "AEGISGATE_POSTGRES_PORT": str(pg_port),
            "AEGISGATE_REDIS_PORT": str(redis_port),
        }
    )

    config_check = _run_compose(project_name, env, "config", check=False)
    if config_check.returncode != 0:
        pytest.fail(f"compose.yaml validation failed: {config_check.stderr}")

    up_res = _run_compose(
        project_name,
        env,
        "up",
        "-d",
        "--wait",
        "postgres",
        "redis",
        check=False,
    )
    if up_res.returncode != 0:
        _run_compose(
            project_name,
            env,
            "down",
            "-v",
            "--remove-orphans",
            check=False,
        )
        pytest.fail(
            f"Failed to start isolated Compose services (code {up_res.returncode}):\n"
            f"STDOUT:\n{up_res.stdout}\nSTDERR:\n{up_res.stderr}"
        )

    cfg = StorageConfig(
        database_dsn=f"postgresql://{pg_user}:{pg_password}@127.0.0.1:{pg_port}/{pg_db}",
        redis_url=f"redis://127.0.0.1:{redis_port}/0",
        pg_min_pool_size=1,
        pg_max_pool_size=4,
        connect_timeout_s=5.0,
        readiness_timeout_s=2.0,
        default_cache_ttl_s=300,
    )

    deadline = time.monotonic() + 20.0
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:

            async def _probe() -> bool:
                async with storage_lifespan(cfg) as mgr:
                    status = await mgr.readiness()
                    return status.is_ready

            if run_async(_probe()):
                break
        except Exception as exc:  # pragma: no cover - transient startup retry
            last_error = exc
        time.sleep(0.5)
    else:
        _run_compose(
            project_name,
            env,
            "down",
            "-v",
            "--remove-orphans",
            check=False,
        )
        pytest.fail(f"Isolated storage services did not become ready: {last_error}")

    try:
        yield cfg
    finally:
        _run_compose(
            project_name,
            env,
            "down",
            "-v",
            "--remove-orphans",
            check=False,
        )


def test_migrations_reproducible_and_cli_idempotent(
    isolated_storage_config: StorageConfig,
    tmp_path: Path,
) -> None:
    cli_first = subprocess.run(
        [
            sys.executable,
            "-m",
            "infra.apply_migrations",
            "--dsn",
            isolated_storage_config.database_dsn,
        ],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    first_payload = json.loads(cli_first.stdout.strip())
    assert "0001_initial_schema.sql" in first_payload["applied"]
    assert first_payload["skipped"] == []

    cli_second = subprocess.run(
        [
            sys.executable,
            "-m",
            "infra.apply_migrations",
            "--dsn",
            isolated_storage_config.database_dsn,
        ],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    second_payload = json.loads(cli_second.stdout.strip())
    assert second_payload["applied"] == []
    assert "0001_initial_schema.sql" in second_payload["skipped"]

    tampered_dir = tmp_path / "migrations"
    tampered_dir.mkdir()
    (tampered_dir / "0001_initial_schema.sql").write_text(
        "-- tampered migration\nSELECT 1;\n",
        encoding="utf-8",
    )

    async def _verify_tamper_rejected() -> None:
        async with storage_lifespan(isolated_storage_config) as manager:
            with pytest.raises(MigrationError, match="Checksum mismatch"):
                await apply_migrations(manager.postgres, migrations_dir=tampered_dir)

    run_async(_verify_tamper_rejected())


def test_postgres_schema_vector_384_and_bounded_cleanup(
    isolated_storage_config: StorageConfig,
) -> None:
    async def _scenario() -> None:
        async with storage_lifespan(
            isolated_storage_config,
            run_migrations=True,
        ) as manager:
            ready = await manager.readiness()
            assert ready.is_ready
            assert ready.http_status_code == 200
            assert ready.dependencies == {"postgres": "ok", "redis": "ok"}

            tenant_a = uuid4()
            tenant_b = uuid4()
            key_id = uuid4()
            now = datetime.now(tz=UTC)

            unit_vec = [0.0] * EMBEDDING_DIMENSION
            unit_vec[0] = 1.0
            vec_literal = "[" + ",".join(f"{v:.6f}" for v in unit_vec) + "]"

            wrong_vec = "[1.0,0.0,0.0]"

            async with manager.postgres.pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT format_type(atttypid, atttypmod)
                        FROM pg_attribute
                        WHERE attrelid = 'semantic_entries'::regclass
                          AND attname = 'embedding'
                        """
                    )
                    col_type = await cur.fetchone()
                    assert col_type is not None
                    assert col_type[0] == "vector(384)"

                    await cur.execute(
                        "INSERT INTO tenants (id, name, active) VALUES (%s, %s, %s), (%s, %s, %s)",
                        (tenant_a, "Tenant Alpha", True, tenant_b, "Tenant Beta", True),
                    )
                    await cur.execute(
                        """
                        INSERT INTO api_keys (id, tenant_id, key_digest, active)
                        VALUES (%s, %s, %s, %s)
                        """,
                        (key_id, tenant_a, f"hmac_sha256_{uuid4().hex}", True),
                    )

                with pytest.raises(Exception):
                    async with conn.transaction():
                        async with conn.cursor() as cur:
                            await cur.execute(
                                """
                                INSERT INTO semantic_entries (
                                    id, tenant_id, user_scope, context_hash, intent_id,
                                    embedding_revision, embedding, answer, expires_at
                                ) VALUES (%s, %s, %s, %s, %s, %s, %s::vector, %s::jsonb, %s)
                                """,
                                (
                                    uuid4(),
                                    tenant_a,
                                    "scope-a",
                                    "ctx-1",
                                    "faq.hours",
                                    "e5-small-v1",
                                    wrong_vec,
                                    json.dumps({"text": "bad dim"}),
                                    now + timedelta(minutes=5),
                                ),
                            )

                expired_1 = uuid4()
                expired_2 = uuid4()
                active_a = uuid4()
                active_b = uuid4()

                async with conn.cursor() as cur:
                    entries = [
                        (
                            expired_1,
                            tenant_a,
                            "scope-a",
                            "ctx-1",
                            "faq.hours",
                            "e5-small-v1",
                            vec_literal,
                            json.dumps({"text": "expired-1"}),
                            now - timedelta(minutes=10),
                        ),
                        (
                            expired_2,
                            tenant_a,
                            "scope-a",
                            "ctx-1",
                            "faq.hours",
                            "e5-small-v1",
                            vec_literal,
                            json.dumps({"text": "expired-2"}),
                            now - timedelta(minutes=5),
                        ),
                        (
                            active_a,
                            tenant_a,
                            "scope-a",
                            "ctx-1",
                            "faq.hours",
                            "e5-small-v1",
                            vec_literal,
                            json.dumps({"text": "active-tenant-a"}),
                            now + timedelta(minutes=5),
                        ),
                        (
                            active_b,
                            tenant_b,
                            "scope-a",
                            "ctx-1",
                            "faq.hours",
                            "e5-small-v1",
                            vec_literal,
                            json.dumps({"text": "active-tenant-b"}),
                            now + timedelta(minutes=5),
                        ),
                    ]
                    for entry in entries:
                        await cur.execute(
                            """
                            INSERT INTO semantic_entries (
                                id, tenant_id, user_scope, context_hash, intent_id,
                                embedding_revision, embedding, answer, expires_at
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s::vector, %s::jsonb, %s)
                            """,
                            entry,
                        )

                    await cur.execute(
                        """
                        SELECT id, 1 - (embedding <=> %s::vector) AS cosine_similarity
                        FROM semantic_entries
                        WHERE tenant_id = %s
                          AND user_scope = %s
                          AND context_hash = %s
                          AND embedding_revision = %s
                          AND intent_id = %s
                          AND expires_at > %s
                        ORDER BY embedding <=> %s::vector ASC
                        LIMIT 5
                        """,
                        (
                            vec_literal,
                            tenant_a,
                            "scope-a",
                            "ctx-1",
                            "e5-small-v1",
                            "faq.hours",
                            now,
                            vec_literal,
                        ),
                    )
                    matched = await cur.fetchall()
                    assert len(matched) == 1
                    assert matched[0][0] == active_a
                    assert float(matched[0][1]) == pytest.approx(1.0, rel=1e-5)

                    await cur.execute(
                        """
                        INSERT INTO request_metrics (
                            id, request_id, tenant_id, cache_outcome,
                            provider_attempts, usage, latency_ms, status,
                            estimated_cost, pricing_version, simulated
                        ) VALUES (
                            %s, %s, %s, %s,
                            %s::jsonb, %s::jsonb, %s, %s,
                            %s, %s, %s
                        )
                        """,
                        (
                            uuid4(),
                            f"req_{uuid4().hex}",
                            tenant_a,
                            "HIT-L2",
                            json.dumps([]),
                            None,
                            4.25,
                            200,
                            None,
                            None,
                            True,
                        ),
                    )

            deleted_batch_1 = await cleanup_expired_semantic_entries(
                manager.postgres,
                batch_size=1,
                now=now,
            )
            assert deleted_batch_1 == 1

            deleted_batch_2 = await cleanup_expired_semantic_entries(
                manager.postgres,
                batch_size=10,
                now=now,
            )
            assert deleted_batch_2 == 1

            async with manager.postgres.pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT id FROM semantic_entries WHERE tenant_id IN (%s, %s)",
                        (tenant_a, tenant_b),
                    )
                    remaining_ids = {row[0] for row in await cur.fetchall()}
                    assert remaining_ids == {active_a, active_b}

    run_async(_scenario())

    cleanup_cli = subprocess.run(
        [
            sys.executable,
            "-m",
            "infra.cleanup_expired",
            "--dsn",
            isolated_storage_config.database_dsn,
            "--batch-size",
            "10",
            "--max-batches",
            "2",
        ],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    cleanup_payload = json.loads(cleanup_cli.stdout.strip())
    assert cleanup_payload == {"batches_executed": 1, "deleted_rows": 0}


def test_redis_lifecycle_mandatory_ttl_and_partial_degradation(
    isolated_storage_config: StorageConfig,
) -> None:
    async def _scenario() -> None:
        prefix = f"aegis:v1:t002:{uuid4().hex[:8]}"
        async with storage_lifespan(isolated_storage_config) as manager:
            exact_key = build_exact_cache_key(
                "scope-hash-1", "req-hash-1", prefix=prefix
            )
            rate_key = build_rate_limit_key("tenant-uuid-1", 28333333, prefix=prefix)

            with pytest.raises(ValueError, match="TTL must be positive"):
                await manager.redis.set_with_ttl(exact_key, b'{"answer":"ok"}', ttl_s=0)

            await manager.redis.set_with_ttl(exact_key, b'{"answer":"ok"}', ttl_s=120)
            stored = await manager.redis.client.get(exact_key)
            ttl = await manager.redis.client.ttl(exact_key)
            assert stored == b'{"answer":"ok"}'
            assert 0 < ttl <= 120

            await manager.redis.set_with_ttl(rate_key, "1", ttl_s=60)
            assert await manager.redis.client.ttl(rate_key) > 0

            await manager.redis.client.delete(exact_key, rate_key)

        broken_redis_cfg = isolated_storage_config.model_copy(
            update={
                "redis_url": "redis://:DO_NOT_LEAK_REDIS_SECRET@127.0.0.1:1/0",
                "connect_timeout_s": 0.3,
                "readiness_timeout_s": 0.3,
            }
        )
        partial_manager = StorageManager(broken_redis_cfg)
        await partial_manager.postgres.open()
        try:
            status = await partial_manager.readiness()
            assert status.status == "degraded"
            assert status.http_status_code == 503
            assert status.dependencies == {
                "postgres": "ok",
                "redis": "unavailable",
            }
            assert "DO_NOT_LEAK_REDIS_SECRET" not in status.model_dump_json()
        finally:
            await partial_manager.shutdown()

    run_async(_scenario())
