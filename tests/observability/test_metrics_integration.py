import asyncio
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from storage.test_storage_integration import (
    isolated_storage_config as isolated_storage_config,
)

from app.observability import (
    CacheOutcome,
    MetricsService,
    MetricsStoreUnavailable,
    ModelPrice,
    PricingCatalog,
    ProviderAttemptMetric,
)
from app.observability.metrics import _TENANT_SUMMARY_SQL
from app.providers import ProviderResponse, ProviderUsage
from app.security import TenantContext
from app.storage import StorageConfig, run_async, storage_lifespan


def _catalog() -> PricingCatalog:
    return PricingCatalog(
        version="2026-12-14-v1",
        source="https://pricing.example.invalid/catalog",
        effective_date="2026-12-14",
        prices=[
            ModelPrice(
                provider="gemini",
                model="gemini-2.5-flash",
                input_per_million_usd=Decimal("0.20"),
                output_per_million_usd=Decimal("0.80"),
                source="https://pricing.example.invalid/gemini",
                effective_date="2026-12-14",
            )
        ],
    )


def test_tenant_isolation_honest_cost_mock_labeling_and_aggregates(
    isolated_storage_config: StorageConfig,
) -> None:
    async def scenario() -> None:
        async with storage_lifespan(
            isolated_storage_config, run_migrations=True
        ) as storage:
            tenant_a_id = uuid4()
            tenant_b_id = uuid4()
            tenant_a = TenantContext(
                tenant_id=tenant_a_id,
                key_id=uuid4(),
                user_scope="scope-a",
                allowed_models=frozenset({"chat"}),
            )
            tenant_b = TenantContext(
                tenant_id=tenant_b_id,
                key_id=uuid4(),
                user_scope="scope-b",
                allowed_models=frozenset({"chat"}),
            )

            async with storage.postgres.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO tenants (id, name) VALUES (%s, %s), (%s, %s)",
                    (tenant_a_id, "tenant-a", tenant_b_id, "tenant-b"),
                )

            t0 = datetime(2026, 12, 14, 10, 0, 0, tzinfo=UTC)
            service = MetricsService(
                storage.postgres,
                pricing_catalog=_catalog(),
                clock=lambda: t0 + timedelta(minutes=1),
            )

            records_a = [
                service.build_record(
                    request_id=f"req-a-1-{uuid4().hex[:8]}",
                    tenant=tenant_a,
                    cache_outcome=CacheOutcome.MISS,
                    latency_ms=100.0,
                    status=200,
                    provider_attempts=[
                        ProviderAttemptMetric(
                            provider="gemini",
                            actual_model="gemini-2.5-flash",
                            outcome="ok",
                            latency_ms=95.0,
                        )
                    ],
                    response=ProviderResponse(
                        text="SENSITIVE_ANSWER_DO_NOT_STORE",
                        actual_model="gemini-2.5-flash",
                        provider="gemini",
                        finish_reason="stop",
                        usage=ProviderUsage(
                            prompt_tokens=1_000,
                            completion_tokens=500,
                            total_tokens=1_500,
                        ),
                    ),
                    created_at=t0,
                ),
                service.build_record(
                    request_id=f"req-a-2-{uuid4().hex[:8]}",
                    tenant=tenant_a,
                    cache_outcome=CacheOutcome.BYPASS,
                    latency_ms=200.0,
                    status=200,
                    provider_attempts=[
                        ProviderAttemptMetric(
                            provider="groq",
                            actual_model="llama-unknown-price",
                            outcome="ok",
                            latency_ms=190.0,
                        )
                    ],
                    response=ProviderResponse(
                        text="ANOTHER_SENSITIVE_ANSWER",
                        actual_model="llama-unknown-price",
                        provider="groq",
                        finish_reason="stop",
                        usage=ProviderUsage(
                            prompt_tokens=400,
                            completion_tokens=100,
                            total_tokens=500,
                        ),
                    ),
                    created_at=t0 + timedelta(seconds=2),
                ),
                service.build_record(
                    request_id=f"req-a-3-{uuid4().hex[:8]}",
                    tenant=tenant_a,
                    cache_outcome=CacheOutcome.HIT_L1,
                    latency_ms=5.0,
                    status=200,
                    created_at=t0 + timedelta(seconds=4),
                ),
                service.build_record(
                    request_id=f"req-a-4-{uuid4().hex[:8]}",
                    tenant=tenant_a,
                    cache_outcome=CacheOutcome.MISS,
                    latency_ms=50.0,
                    status=200,
                    provider_attempts=[
                        ProviderAttemptMetric(
                            provider="mock",
                            actual_model="mock-v1",
                            outcome="ok",
                            latency_ms=45.0,
                        )
                    ],
                    response=ProviderResponse(
                        text="MOCK_TEXT",
                        actual_model="mock-v1",
                        provider="mock",
                        finish_reason="stop",
                        usage=ProviderUsage(
                            prompt_tokens=9_999,
                            completion_tokens=1_111,
                            total_tokens=11_110,
                        ),
                    ),
                    created_at=t0 + timedelta(seconds=6),
                ),
                service.build_record(
                    request_id=f"req-a-5-{uuid4().hex[:8]}",
                    tenant=tenant_a,
                    cache_outcome=CacheOutcome.MISS,
                    latency_ms=400.0,
                    status=503,
                    provider_attempts=[
                        ProviderAttemptMetric(
                            provider="gemini",
                            outcome="error",
                            error_kind="upstream_5xx",
                            latency_ms=390.0,
                            retryable=True,
                        )
                    ],
                    created_at=t0 + timedelta(seconds=10),
                ),
            ]
            record_b = service.build_record(
                request_id=f"req-b-1-{uuid4().hex[:8]}",
                tenant=tenant_b,
                cache_outcome=CacheOutcome.HIT_L2,
                latency_ms=15.0,
                status=200,
                created_at=t0 + timedelta(seconds=3),
            )

            for rec in (*records_a, record_b):
                assert await service.record(rec) is True

            summary_a = await service.query_tenant_summary(
                tenant_a,
                window_start=t0,
                window_end=t0 + timedelta(seconds=10),
            )
            assert summary_a.tenant_id == tenant_a_id
            assert summary_a.total_requests == 5
            assert summary_a.real_requests == 4
            assert summary_a.simulated_requests == 1
            assert summary_a.error_count == 1
            assert summary_a.error_rate == pytest.approx(0.2)
            assert summary_a.rps == pytest.approx(0.5)
            assert summary_a.latency.p50_ms == pytest.approx(100.0)
            assert summary_a.latency.p95_ms == pytest.approx(400.0)
            assert summary_a.latency.p99_ms == pytest.approx(400.0)
            assert summary_a.cache_outcomes == {
                "HIT-L1": 1,
                "HIT-L2": 0,
                "MISS": 3,
                "BYPASS": 1,
            }
            assert summary_a.workload_mix["HIT-L1"] == pytest.approx(0.2)
            assert summary_a.workload_mix["MISS"] == pytest.approx(0.6)
            assert summary_a.upstream_usage.prompt_tokens == 1_400
            assert summary_a.upstream_usage.completion_tokens == 600
            assert summary_a.upstream_usage.total_tokens == 2_000
            assert summary_a.simulated_usage.prompt_tokens == 9_999
            assert summary_a.simulated_usage.completion_tokens == 1_111
            assert summary_a.simulated_usage.total_tokens == 11_110
            # Real cost = (1000 * 0.20 + 500 * 0.80) / 1_000_000 = 0.00060000
            assert summary_a.estimated_cost_usd == Decimal("0.00060000")
            # Unknown cost real non-cache-hit requests: groq (unpriced) + 503 error (no usage)
            assert summary_a.unknown_cost_requests == 2
            assert summary_a.pricing_versions == ("2026-12-14-v1",)
            assert summary_a.dropped_metrics_count == 0

            summary_a_real_only = await service.query_tenant_summary(
                tenant_a,
                window_start=t0,
                window_end=t0 + timedelta(seconds=10),
                include_simulated=False,
            )
            assert summary_a_real_only.total_requests == 4
            assert summary_a_real_only.simulated_requests == 0
            assert summary_a_real_only.simulated_usage.total_tokens == 0

            summary_b = await service.query_tenant_summary(tenant_b)
            assert summary_b.tenant_id == tenant_b_id
            assert summary_b.total_requests == 1
            assert summary_b.cache_outcomes["HIT-L2"] == 1
            assert summary_b.estimated_cost_usd is None
            assert summary_b.unknown_cost_requests == 0

            listed_a = await service.list_tenant_records(tenant_a)
            listed_b = await service.list_tenant_records(tenant_b)
            assert len(listed_a) == 5
            assert all(item.tenant_id == tenant_a_id for item in listed_a)
            assert len(listed_b) == 1
            assert listed_b[0].tenant_id == tenant_b_id

            raw_dump = "".join(item.model_dump_json() for item in listed_a)
            assert "SENSITIVE_ANSWER_DO_NOT_STORE" not in raw_dump
            assert "ANOTHER_SENSITIVE_ANSWER" not in raw_dump
            assert "MOCK_TEXT" not in raw_dump

    run_async(scenario())


def test_metrics_write_failure_and_outage_degrade_safely(
    isolated_storage_config: StorageConfig,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> None:
        async with storage_lifespan(
            isolated_storage_config, run_migrations=True
        ) as storage:
            tenant_id = uuid4()
            async with storage.postgres.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO tenants (id, name) VALUES (%s, %s)",
                    (tenant_id, "failure-tenant"),
                )

            service = MetricsService(storage.postgres, pricing_catalog=_catalog())
            duplicate_req_id = f"req-dup-{uuid4().hex[:8]}"
            now = datetime.now(tz=UTC)
            first = service.build_record(
                request_id=duplicate_req_id,
                tenant=tenant_id,
                cache_outcome=CacheOutcome.BYPASS,
                latency_ms=12.0,
                status=200,
                created_at=now,
            )
            assert await service.record(first) is True

            with caplog.at_level(logging.WARNING, logger="app.observability.metrics"):
                # Duplicate request_id violates UNIQUE constraint; must drop safely without raising.
                assert await service.record(first) is False
                # Missing foreign key tenant also fails DB write; must drop safely without raising.
                orphan = service.build_record(
                    request_id=f"req-orphan-{uuid4().hex[:8]}",
                    tenant=uuid4(),
                    cache_outcome=CacheOutcome.BYPASS,
                    latency_ms=10.0,
                    status=200,
                    created_at=now,
                )
                assert await service.record(orphan) is False

            assert service.dropped_count == 2
            summary = await service.query_tenant_summary(tenant_id)
            assert summary.dropped_metrics_count == 2
            assert summary.total_requests == 1

            # Simulate DB outage by closing pool
            await storage.postgres.close()
            after_close = service.build_record(
                request_id=f"req-after-close-{uuid4().hex[:8]}",
                tenant=tenant_id,
                cache_outcome=CacheOutcome.BYPASS,
                latency_ms=7.0,
                status=200,
                created_at=now,
            )
            assert await service.record(after_close) is False
            assert service.dropped_count == 3

            with pytest.raises(MetricsStoreUnavailable):
                await service.query_tenant_summary(tenant_id)

            assert isolated_storage_config.database_dsn not in caplog.text

    run_async(scenario())


def test_summary_uses_bounded_window_and_indexed_sql_aggregates(
    isolated_storage_config: StorageConfig,
) -> None:
    async def scenario() -> None:
        async with storage_lifespan(
            isolated_storage_config, run_migrations=True
        ) as storage:
            tenant = uuid4()
            other_tenant = uuid4()
            now = datetime(2026, 12, 15, 10, tzinfo=UTC)
            start = now - timedelta(hours=24)
            service = MetricsService(storage.postgres, clock=lambda: now)
            async with storage.postgres.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO tenants (id, name) VALUES (%s, 'a'), (%s, 'b')",
                    (tenant, other_tenant),
                )
                await conn.execute(
                    """
                    INSERT INTO request_metrics (
                        id, request_id, tenant_id, cache_outcome, provider_attempts,
                        usage, latency_ms, status, simulated, created_at
                    )
                    SELECT gen_random_uuid(), gen_random_uuid()::text, %s, 'MISS', '[]',
                        '{"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}',
                        n, 200, false, %s
                    FROM generate_series(1, 10000) AS n
                    """,
                    (tenant, start),
                )
                for owner, timestamp in (
                    (tenant, start - timedelta(microseconds=1)),
                    (tenant, now + timedelta(microseconds=1)),
                    (tenant, now),
                    (other_tenant, now),
                ):
                    row = service.build_record(
                        request_id=uuid4().hex,
                        tenant=owner,
                        cache_outcome=CacheOutcome.HIT_L1,
                        latency_ms=0,
                        status=200,
                        created_at=timestamp,
                    )
                    await conn.execute(
                        """
                        INSERT INTO request_metrics (
                            id, request_id, tenant_id, cache_outcome, provider_attempts,
                            latency_ms, status, created_at
                        ) VALUES (gen_random_uuid(), %s, %s, 'HIT-L1', '[]', 0, 200, %s)
                        """,
                        (row.request_id, row.tenant_id, row.created_at),
                    )
                await conn.execute("SET LOCAL enable_seqscan = off")
                async with conn.cursor() as cur:
                    await cur.execute(
                        "EXPLAIN " + _TENANT_SUMMARY_SQL, (tenant, start, now, True)
                    )
                    plan = "\n".join(row[0] for row in await cur.fetchall())
                assert "Aggregate" in plan
                assert "idx_request_metrics_tenant_created_at" in plan

            summary = await service.query_tenant_summary(tenant)
            assert (summary.window_start, summary.window_end) == (start, now)
            assert summary.total_requests == 10_001
            assert summary.cache_outcomes["HIT-L1"] == 1
            assert summary.upstream_usage.total_tokens == 50_000
            assert summary.latency.p50_ms == 5_000
            assert summary.latency.p95_ms == 9_500
            assert summary.latency.p99_ms == 9_900
            assert summary.unknown_cost_requests == 10_000
            assert summary.estimated_cost_usd is None
            with pytest.raises(ValueError, match="seven days"):
                await service.query_tenant_summary(
                    tenant, window_start=now - timedelta(days=8), window_end=now
                )

    run_async(scenario())


def test_summary_limits_concurrent_queries_and_recovers_after_timeout(
    isolated_storage_config: StorageConfig,
) -> None:
    async def scenario() -> None:
        async with storage_lifespan(
            isolated_storage_config, run_migrations=True
        ) as storage:
            tenant = uuid4()
            service = MetricsService(storage.postgres, timeout_s=1)
            async with storage.postgres.pool.connection() as locker:
                await locker.execute(
                    "LOCK TABLE request_metrics IN ACCESS EXCLUSIVE MODE"
                )
                queries = [
                    asyncio.create_task(service.query_tenant_summary(tenant))
                    for _ in range(2)
                ]
                try:
                    # Wait for both statements to be blocked by the real table lock.
                    async with (
                        asyncio.timeout(0.75),
                        storage.postgres.pool.connection() as observer,
                    ):
                        while True:
                            await observer.execute("SELECT pg_stat_clear_snapshot()")
                            cursor = await observer.execute("""
                                SELECT count(*) FROM pg_stat_activity
                                WHERE datname = current_database()
                                    AND pid <> pg_backend_pid()
                                    AND wait_event_type = 'Lock'
                                    AND query LIKE '%percentile_disc%'
                                """)
                            if await cursor.fetchone() == (2,):
                                break
                            await asyncio.sleep(0.01)
                    with pytest.raises(MetricsStoreUnavailable):
                        await asyncio.wait_for(
                            service.query_tenant_summary(tenant), 0.25
                        )
                    results = await asyncio.wait_for(
                        asyncio.gather(*queries, return_exceptions=True), 3
                    )
                    assert all(
                        isinstance(result, MetricsStoreUnavailable)
                        for result in results
                    )
                finally:
                    for query in queries:
                        query.cancel()
                    await asyncio.gather(*queries, return_exceptions=True)
            assert (await service.query_tenant_summary(tenant)).total_requests == 0

    run_async(scenario())
