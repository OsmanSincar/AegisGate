import logging
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.observability import (
    CacheOutcome,
    MetricsService,
    MetricsStoreUnavailable,
    ModelPrice,
    PricingCatalog,
    ProviderAttemptMetric,
    RequestMetricRecord,
    TokenUsageMetric,
)
from app.providers import ProviderResponse, ProviderUsage
from app.security import TenantContext
from app.storage import StorageConfig, run_async
from app.storage.postgres import PostgresPool


def _sample_catalog() -> PricingCatalog:
    return PricingCatalog(
        version="2026-12-01-v1",
        source="https://pricing.example.invalid/llm-rates",
        effective_date="2026-12-01",
        prices=[
            ModelPrice(
                provider="gemini",
                model="gemini-2.5-flash",
                input_per_million_usd=Decimal("0.15"),
                output_per_million_usd=Decimal("0.60"),
                source="https://pricing.example.invalid/gemini",
                effective_date="2026-12-01",
            ),
            ModelPrice(
                provider="mock",
                model="mock-chat",
                input_per_million_usd=Decimal("1.00"),
                output_per_million_usd=Decimal("2.00"),
                source="https://pricing.example.invalid/mock",
                effective_date="2026-12-01",
            ),
        ],
    )


def _sample_tenant() -> TenantContext:
    tenant_id = uuid4()
    key_id = uuid4()
    return TenantContext(
        tenant_id=tenant_id,
        key_id=key_id,
        user_scope=str(key_id),
        allowed_models=frozenset({"chat"}),
    )


def test_pricing_known_unknown_cache_hit_and_simulated() -> None:
    catalog = _sample_catalog()
    usage = TokenUsageMetric(
        prompt_tokens=1_000,
        completion_tokens=500,
        total_tokens=1_500,
    )

    known = catalog.estimate(
        provider="gemini",
        actual_model="gemini-2.5-flash",
        usage=usage,
        cache_outcome=CacheOutcome.MISS,
        simulated=False,
    )
    assert known.estimated_cost == Decimal("0.00045000")
    assert known.pricing_version == "2026-12-01-v1"
    assert known.source == "https://pricing.example.invalid/gemini"
    assert known.effective_date == "2026-12-01"

    unknown_model = catalog.estimate(
        provider="groq",
        actual_model="llama-unpriced",
        usage=usage,
        cache_outcome=CacheOutcome.MISS,
        simulated=False,
    )
    assert unknown_model.estimated_cost is None
    assert unknown_model.pricing_version is None

    unknown_usage = catalog.estimate(
        provider="gemini",
        actual_model="gemini-2.5-flash",
        usage=None,
        cache_outcome=CacheOutcome.BYPASS,
        simulated=False,
    )
    assert unknown_usage.estimated_cost is None
    assert unknown_usage.pricing_version is None

    for hit in (CacheOutcome.HIT_L1, CacheOutcome.HIT_L2):
        cached = catalog.estimate(
            provider="gemini",
            actual_model="gemini-2.5-flash",
            usage=usage,
            cache_outcome=hit,
            simulated=False,
        )
        assert cached.estimated_cost is None
        assert cached.pricing_version is None

    simulated = catalog.estimate(
        provider="mock",
        actual_model="mock-chat",
        usage=usage,
        cache_outcome=CacheOutcome.MISS,
        simulated=True,
    )
    assert simulated.estimated_cost is None
    assert simulated.pricing_version is None


def test_build_record_enforces_honesty_and_mock_labeling() -> None:
    pool = PostgresPool(StorageConfig())
    fixed_time = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
    service = MetricsService(
        pool,
        pricing_catalog=_sample_catalog(),
        clock=lambda: fixed_time,
    )
    tenant = _sample_tenant()

    mock_response = ProviderResponse(
        text="NEVER_PERSIST_THIS_RESPONSE_TEXT",
        actual_model="mock-chat",
        provider="mock",
        finish_reason="stop",
        usage=ProviderUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
    )
    mock_record = service.build_record(
        request_id="req-mock-1",
        tenant=tenant,
        cache_outcome=CacheOutcome.MISS,
        latency_ms=12.5,
        status=200,
        provider_attempts=[
            ProviderAttemptMetric(
                provider="mock",
                actual_model="mock-chat",
                outcome="ok",
                latency_ms=11.0,
            )
        ],
        response=mock_response,
    )
    assert mock_record.simulated is True
    assert mock_record.estimated_cost is None
    assert mock_record.pricing_version is None
    assert mock_record.usage == TokenUsageMetric(
        prompt_tokens=20, completion_tokens=10, total_tokens=30
    )
    assert "NEVER_PERSIST_THIS_RESPONSE_TEXT" not in mock_record.model_dump_json()

    cache_hit_record = service.build_record(
        request_id="req-hit-1",
        tenant=tenant,
        cache_outcome=CacheOutcome.HIT_L1,
        latency_ms=1.2,
        status=200,
        usage=ProviderUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150),
        provider="gemini",
        actual_model="gemini-2.5-flash",
    )
    assert cache_hit_record.usage is None
    assert cache_hit_record.estimated_cost is None
    assert cache_hit_record.pricing_version is None


def test_models_reject_sensitive_extra_fields_and_invalid_invariants() -> None:
    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
    tenant_id = uuid4()

    with pytest.raises(ValidationError):
        RequestMetricRecord(
            request_id="req-1",
            tenant_id=tenant_id,
            cache_outcome=CacheOutcome.BYPASS,
            latency_ms=5.0,
            status=200,
            created_at=now,
            prompt="secret prompt",  # type: ignore[call-arg]
        )

    with pytest.raises(ValidationError):
        ProviderAttemptMetric(
            provider="gemini",
            outcome="error",
            error_kind="upstream_5xx",
            raw_body="secret upstream error",  # type: ignore[call-arg]
        )

    with pytest.raises(ValidationError, match="Cache hits must not record billed"):
        RequestMetricRecord(
            request_id="req-2",
            tenant_id=tenant_id,
            cache_outcome=CacheOutcome.HIT_L2,
            usage=TokenUsageMetric(
                prompt_tokens=10, completion_tokens=5, total_tokens=15
            ),
            latency_ms=3.0,
            status=200,
            created_at=now,
        )

    with pytest.raises(ValidationError, match="requires an explicit pricing_version"):
        RequestMetricRecord(
            request_id="req-3",
            tenant_id=tenant_id,
            cache_outcome=CacheOutcome.MISS,
            latency_ms=10.0,
            status=200,
            estimated_cost=Decimal("0.001"),
            pricing_version=None,
            created_at=now,
        )


def test_closed_pool_drops_metric_safely_without_leaking_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret_pw = "ULTRA_SECRET_PG_PASS_999"
    cfg = StorageConfig(
        database_dsn=f"postgresql://admin:{secret_pw}@127.0.0.1:1/metrics_db",
        connect_timeout_s=0.2,
    )
    pool = PostgresPool(cfg)
    service = MetricsService(pool, pricing_catalog=_sample_catalog())
    tenant = _sample_tenant()
    metric = service.build_record(
        request_id="req-drop-1",
        tenant=tenant,
        cache_outcome=CacheOutcome.BYPASS,
        latency_ms=8.0,
        status=200,
    )

    with caplog.at_level(logging.WARNING, logger="app.observability.metrics"):
        recorded = run_async(service.record(metric))

    assert recorded is False
    assert service.dropped_count == 1
    assert secret_pw not in caplog.text
    assert "metrics_write_dropped" in caplog.text

    with pytest.raises(MetricsStoreUnavailable, match="^Metrics store unavailable$"):
        run_async(service.query_tenant_summary(tenant))


def test_metrics_billable_thinking_tokens_malformed_unknown_and_cache_hit() -> None:
    pool = PostgresPool(StorageConfig())
    fixed_time = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
    catalog = PricingCatalog(
        version="2026-12-15-v1",
        source="https://pricing.example.invalid/gemini",
        effective_date="2026-12-15",
        prices=[
            ModelPrice(
                provider="gemini",
                model="gemini-2.5-flash",
                input_per_million_usd=Decimal("1.00"),
                output_per_million_usd=Decimal("2.00"),
                source="https://pricing.example.invalid/gemini",
                effective_date="2026-12-15",
            )
        ],
    )
    service = MetricsService(pool, pricing_catalog=catalog, clock=lambda: fixed_time)
    tenant = _sample_tenant()

    # Priced Gemini response with thinking tokens: 10*1 + (5+20)*2 per million = $0.00006000
    priced = service.build_record(
        request_id="req-thinking-1",
        tenant=tenant,
        cache_outcome=CacheOutcome.MISS,
        latency_ms=42.0,
        status=200,
        response=ProviderResponse(
            text="ok",
            actual_model="gemini-2.5-flash",
            provider="gemini",
            finish_reason="stop",
            usage=ProviderUsage(10, 5, 35, billable_output_tokens=25),
        ),
    )
    assert priced.estimated_cost == Decimal("0.00006000")
    assert priced.pricing_version == "2026-12-15-v1"
    assert priced.usage is not None
    assert priced.usage.prompt_tokens == 10
    assert priced.usage.completion_tokens == 5
    assert priced.usage.total_tokens == 35
    assert priced.usage.billable_output_tokens == 25

    # Malformed thinking tokens -> billable_output_known=False -> null cost
    malformed = service.build_record(
        request_id="req-thinking-bad",
        tenant=tenant,
        cache_outcome=CacheOutcome.MISS,
        latency_ms=20.0,
        status=200,
        response=ProviderResponse(
            text="ok",
            actual_model="gemini-2.5-flash",
            provider="gemini",
            finish_reason="stop",
            usage=ProviderUsage(
                10, 5, 35, billable_output_tokens=None, billable_output_known=False
            ),
        ),
    )
    assert malformed.estimated_cost is None
    assert malformed.pricing_version is None

    # Cache hit remains unbilled even if usage with thinking tokens is supplied
    hit = service.build_record(
        request_id="req-thinking-hit",
        tenant=tenant,
        cache_outcome=CacheOutcome.HIT_L2,
        latency_ms=2.0,
        status=200,
        provider="gemini",
        actual_model="gemini-2.5-flash",
        usage=ProviderUsage(10, 5, 35, billable_output_tokens=25),
    )
    assert hit.usage is None
    assert hit.estimated_cost is None
    assert hit.pricing_version is None
