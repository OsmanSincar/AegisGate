import asyncio
import json
import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from math import ceil, isfinite
from uuid import UUID, uuid4

from psycopg import Error as PostgresError
from psycopg.rows import dict_row
from psycopg_pool import PoolClosed

from app.observability.models import (
    CacheOutcome,
    LatencyPercentiles,
    ProviderAttemptMetric,
    RequestMetricRecord,
    TenantMetricsSummary,
    TokenUsageMetric,
    UsageTotals,
)
from app.observability.pricing import PricingCatalog
from app.providers.base import ProviderResponse, ProviderUsage
from app.security.auth import TenantContext
from app.storage.postgres import PostgresPool

logger = logging.getLogger(__name__)

_SIMULATED_PROVIDER_PREFIXES = ("mock", "chaos")
_DEFAULT_SUMMARY_WINDOW = timedelta(hours=24)
_MAX_SUMMARY_WINDOW = timedelta(days=7)
_MAX_CONCURRENT_SUMMARIES = 2

_TENANT_SUMMARY_SQL = """
    SELECT
        count(*) AS total_requests,
        count(*) FILTER (WHERE simulated) AS simulated_requests,
        count(*) FILTER (WHERE status >= 400) AS error_count,
        percentile_disc(ARRAY[0.50, 0.95, 0.99]) WITHIN GROUP (
            ORDER BY latency_ms
        ) AS latency_percentiles,
        jsonb_build_object(
            'HIT-L1', count(*) FILTER (WHERE cache_outcome = 'HIT-L1'),
            'HIT-L2', count(*) FILTER (WHERE cache_outcome = 'HIT-L2'),
            'MISS', count(*) FILTER (WHERE cache_outcome = 'MISS'),
            'BYPASS', count(*) FILTER (WHERE cache_outcome = 'BYPASS')
        ) AS cache_outcomes,
        jsonb_build_object(
            'prompt_tokens', COALESCE(sum((usage->>'prompt_tokens')::numeric)
                FILTER (WHERE NOT simulated), 0),
            'completion_tokens', COALESCE(sum((usage->>'completion_tokens')::numeric)
                FILTER (WHERE NOT simulated), 0),
            'total_tokens', COALESCE(sum((usage->>'total_tokens')::numeric)
                FILTER (WHERE NOT simulated), 0)
        ) AS real_usage,
        jsonb_build_object(
            'prompt_tokens', COALESCE(sum((usage->>'prompt_tokens')::numeric)
                FILTER (WHERE simulated), 0),
            'completion_tokens', COALESCE(sum((usage->>'completion_tokens')::numeric)
                FILTER (WHERE simulated), 0),
            'total_tokens', COALESCE(sum((usage->>'total_tokens')::numeric)
                FILTER (WHERE simulated), 0)
        ) AS simulated_usage,
        sum(estimated_cost) FILTER (WHERE NOT simulated) AS real_cost,
        count(*) FILTER (
            WHERE NOT simulated AND estimated_cost IS NULL
                AND cache_outcome NOT IN ('HIT-L1', 'HIT-L2')
        ) AS unknown_cost_requests,
        array_agg(DISTINCT pricing_version ORDER BY pricing_version)
            FILTER (WHERE pricing_version IS NOT NULL) AS pricing_versions,
        min(created_at) AS first_record,
        max(created_at) AS last_record
    FROM request_metrics
    WHERE tenant_id = %s AND created_at >= %s AND created_at <= %s
        AND (%s OR NOT simulated)
"""


class MetricsStoreUnavailable(Exception):
    """Raised when reading tenant metrics fails; never exposes DSNs or raw DB details."""

    def __init__(self) -> None:
        super().__init__("Metrics store unavailable")


def _utc_now() -> datetime:
    return datetime.now(tz=UTC)


def _is_simulated_provider(name: str | None) -> bool:
    if not name:
        return False
    lowered = name.strip().lower()
    return any(
        lowered == prefix
        or lowered.startswith(f"{prefix}-")
        or lowered.startswith(f"{prefix}_")
        for prefix in _SIMULATED_PROVIDER_PREFIXES
    )


def _extract_tenant_id(tenant: TenantContext | UUID) -> UUID:
    return tenant.tenant_id if isinstance(tenant, TenantContext) else tenant


class MetricsService:
    """Records and queries tenant-scoped request metrics safely."""

    def __init__(
        self,
        postgres: PostgresPool,
        *,
        pricing_catalog: PricingCatalog | None = None,
        timeout_s: float = 2.0,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if not isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be finite and positive")
        self._postgres = postgres
        self._pricing = (
            PricingCatalog.empty() if pricing_catalog is None else pricing_catalog
        )
        self._timeout_s = timeout_s
        self._clock = clock
        self._dropped_count = 0
        self._summary_slots = asyncio.Semaphore(_MAX_CONCURRENT_SUMMARIES)

    @property
    def dropped_count(self) -> int:
        return self._dropped_count

    def build_record(
        self,
        *,
        request_id: str,
        tenant: TenantContext | UUID,
        cache_outcome: CacheOutcome,
        latency_ms: float,
        status: int,
        provider_attempts: Sequence[ProviderAttemptMetric] = (),
        response: ProviderResponse | None = None,
        usage: ProviderUsage | TokenUsageMetric | None = None,
        provider: str | None = None,
        actual_model: str | None = None,
        simulated: bool | None = None,
        created_at: datetime | None = None,
    ) -> RequestMetricRecord:
        tenant_id = _extract_tenant_id(tenant)
        attempts_tuple = tuple(provider_attempts)
        effective_provider = (
            provider
            if provider is not None
            else (response.provider if response is not None else None)
        )
        effective_model = (
            actual_model
            if actual_model is not None
            else (response.actual_model if response is not None else None)
        )

        if simulated is None:
            is_simulated = _is_simulated_provider(effective_provider) or any(
                _is_simulated_provider(attempt.provider) for attempt in attempts_tuple
            )
        else:
            is_simulated = simulated

        if cache_outcome in (CacheOutcome.HIT_L1, CacheOutcome.HIT_L2):
            metric_usage: TokenUsageMetric | None = None
        else:
            raw_usage = (
                usage
                if usage is not None
                else (response.usage if response is not None else None)
            )
            if isinstance(raw_usage, TokenUsageMetric):
                metric_usage = raw_usage
            else:
                metric_usage = TokenUsageMetric.from_provider_usage(raw_usage)

        cost_estimate = self._pricing.estimate(
            provider=effective_provider,
            actual_model=effective_model,
            usage=metric_usage,
            cache_outcome=cache_outcome,
            simulated=is_simulated,
        )

        timestamp = self._clock() if created_at is None else created_at
        return RequestMetricRecord(
            request_id=request_id,
            tenant_id=tenant_id,
            cache_outcome=cache_outcome,
            provider_attempts=attempts_tuple,
            usage=metric_usage,
            latency_ms=latency_ms,
            status=status,
            estimated_cost=cost_estimate.estimated_cost,
            pricing_version=cost_estimate.pricing_version,
            simulated=is_simulated,
            created_at=timestamp,
        )

    async def record(self, metric: RequestMetricRecord) -> bool:
        """Persist a metric record without failing the caller or leaking secrets."""
        if not self._postgres.is_open:
            self._record_drop("StoragePoolClosed")
            return False

        attempts_json = json.dumps(
            [attempt.model_dump(mode="json") for attempt in metric.provider_attempts],
            separators=(",", ":"),
        )
        usage_json = (
            json.dumps(
                metric.usage.model_dump(mode="json", exclude_defaults=True),
                separators=(",", ":"),
            )
            if metric.usage is not None
            else None
        )

        try:
            async with asyncio.timeout(self._timeout_s):
                async with self._postgres.pool.connection() as conn:
                    async with conn.transaction():
                        async with conn.cursor() as cur:
                            await cur.execute(
                                """
                                INSERT INTO request_metrics (
                                    id,
                                    request_id,
                                    tenant_id,
                                    cache_outcome,
                                    provider_attempts,
                                    usage,
                                    latency_ms,
                                    status,
                                    estimated_cost,
                                    pricing_version,
                                    simulated,
                                    created_at
                                ) VALUES (
                                    %s,
                                    %s,
                                    %s,
                                    %s,
                                    %s::jsonb,
                                    %s::jsonb,
                                    %s,
                                    %s,
                                    %s,
                                    %s,
                                    %s,
                                    %s
                                )
                                """,
                                (
                                    uuid4(),
                                    metric.request_id,
                                    metric.tenant_id,
                                    metric.cache_outcome.value,
                                    attempts_json,
                                    usage_json,
                                    metric.latency_ms,
                                    metric.status,
                                    metric.estimated_cost,
                                    metric.pricing_version,
                                    metric.simulated,
                                    metric.created_at,
                                ),
                            )
            return True
        except (PostgresError, PoolClosed, TimeoutError, RuntimeError, OSError) as exc:
            self._record_drop(type(exc).__name__)
            return False

    def _record_drop(self, error_type: str) -> None:
        self._dropped_count += 1
        logger.warning(
            "metrics_write_dropped error_type=%s dropped_total=%d",
            error_type,
            self._dropped_count,
        )

    async def query_tenant_summary(
        self,
        tenant: TenantContext | UUID,
        *,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
        include_simulated: bool = True,
    ) -> TenantMetricsSummary:
        """Read a bounded aggregate without transferring individual request rows."""
        tenant_id = _extract_tenant_id(tenant)
        if window_start is not None and window_start.utcoffset() is None:
            raise ValueError("window_start must be timezone-aware (UTC)")
        if window_end is not None and window_end.utcoffset() is None:
            raise ValueError("window_end must be timezone-aware (UTC)")
        explicit_window = window_start is not None and window_end is not None
        end = (self._clock() if window_end is None else window_end).astimezone(UTC)
        start = (
            end - _DEFAULT_SUMMARY_WINDOW
            if window_start is None
            else window_start.astimezone(UTC)
        )
        if not timedelta(0) <= end - start <= _MAX_SUMMARY_WINDOW:
            raise ValueError("metrics window must span between zero and seven days")

        # On this event loop an available slot is acquired without suspending.
        # Reject excess load immediately rather than queueing DB work.
        if not self._postgres.is_open or self._summary_slots.locked():
            raise MetricsStoreUnavailable()
        try:
            async with self._summary_slots, asyncio.timeout(self._timeout_s):
                async with self._postgres.pool.connection() as conn:
                    async with conn.cursor(row_factory=dict_row) as cur:
                        await cur.execute(
                            "SELECT set_config('statement_timeout', %s, true), "
                            "set_config('work_mem', '4MB', true)",
                            (str(max(1, ceil(self._timeout_s * 1000))),),
                        )
                        await cur.execute(
                            _TENANT_SUMMARY_SQL,
                            (tenant_id, start, end, include_simulated),
                        )
                        row = await cur.fetchone()
        except (PostgresError, PoolClosed, TimeoutError, RuntimeError, OSError):
            raise MetricsStoreUnavailable() from None
        if row is None:
            raise MetricsStoreUnavailable()

        total = row["total_requests"]
        errors = row["error_count"]
        simulated = row["simulated_requests"]
        cache_outcomes = row["cache_outcomes"]
        p50, p95, p99 = row["latency_percentiles"] or (None, None, None)
        span_s = 0.0
        if explicit_window:
            span_s = (end - start).total_seconds()
        elif total >= 2:
            span_s = (row["last_record"] - row["first_record"]).total_seconds()

        return TenantMetricsSummary(
            tenant_id=tenant_id,
            window_start=start,
            window_end=end,
            total_requests=total,
            real_requests=total - simulated,
            simulated_requests=simulated,
            error_count=errors,
            error_rate=errors / total if total else 0.0,
            rps=total / span_s if total and span_s > 0 else None,
            latency=LatencyPercentiles(p50_ms=p50, p95_ms=p95, p99_ms=p99),
            cache_outcomes=cache_outcomes,
            workload_mix={
                key: (count / total if total else 0.0)
                for key, count in cache_outcomes.items()
            },
            upstream_usage=UsageTotals.model_validate(row["real_usage"]),
            simulated_usage=UsageTotals.model_validate(row["simulated_usage"]),
            estimated_cost_usd=row["real_cost"],
            unknown_cost_requests=row["unknown_cost_requests"],
            pricing_versions=tuple(sorted(row["pricing_versions"] or ())),
            dropped_metrics_count=self._dropped_count,
        )

    async def list_tenant_records(
        self,
        tenant: TenantContext | UUID,
        *,
        limit: int = 100,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
    ) -> list[RequestMetricRecord]:
        """List recent metrics strictly scoped to the authenticated tenant."""
        if limit <= 0 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")
        tenant_id = _extract_tenant_id(tenant)
        if window_start is not None and window_start.tzinfo is None:
            raise ValueError("window_start must be timezone-aware (UTC)")
        if window_end is not None and window_end.tzinfo is None:
            raise ValueError("window_end must be timezone-aware (UTC)")

        if not self._postgres.is_open:
            raise MetricsStoreUnavailable()

        clauses = ["tenant_id = %s"]
        params: list[object] = [tenant_id]
        if window_start is not None:
            clauses.append("created_at >= %s")
            params.append(window_start)
        if window_end is not None:
            clauses.append("created_at <= %s")
            params.append(window_end)
        params.append(limit)

        where_sql = " AND ".join(clauses)
        query = f"""
            SELECT
                request_id,
                tenant_id,
                cache_outcome,
                provider_attempts,
                usage,
                latency_ms,
                status,
                estimated_cost,
                pricing_version,
                simulated,
                created_at
            FROM request_metrics
            WHERE {where_sql}
            ORDER BY created_at DESC
            LIMIT %s
        """

        try:
            async with asyncio.timeout(self._timeout_s):
                async with self._postgres.pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(query, tuple(params))  # type: ignore[arg-type]
                        rows = await cur.fetchall()
        except (PostgresError, PoolClosed, TimeoutError, RuntimeError, OSError):
            raise MetricsStoreUnavailable() from None

        records: list[RequestMetricRecord] = []
        for row in rows:
            (
                request_id,
                row_tenant_id,
                cache_outcome,
                raw_attempts,
                raw_usage,
                latency_ms,
                status,
                estimated_cost,
                pricing_version,
                simulated,
                created_at,
            ) = row
            attempts_list = (
                json.loads(raw_attempts)
                if isinstance(raw_attempts, str)
                else raw_attempts
            )
            usage_dict = (
                json.loads(raw_usage) if isinstance(raw_usage, str) else raw_usage
            )
            records.append(
                RequestMetricRecord(
                    request_id=str(request_id),
                    tenant_id=row_tenant_id,  # type: ignore[arg-type]
                    cache_outcome=CacheOutcome(str(cache_outcome)),
                    provider_attempts=tuple(
                        ProviderAttemptMetric.model_validate(item)
                        for item in (attempts_list or ())
                    ),
                    usage=(
                        TokenUsageMetric.model_validate(usage_dict)
                        if usage_dict is not None
                        else None
                    ),
                    latency_ms=float(latency_ms),  # type: ignore[arg-type]
                    status=int(status),  # type: ignore[arg-type]
                    estimated_cost=(
                        Decimal(str(estimated_cost))
                        if estimated_cost is not None
                        else None
                    ),
                    pricing_version=(
                        str(pricing_version) if pricing_version is not None else None
                    ),
                    simulated=bool(simulated),
                    created_at=created_at,  # type: ignore[arg-type]
                )
            )
        return records
