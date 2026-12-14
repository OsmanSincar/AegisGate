import asyncio
import json
import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from math import ceil, isfinite
from uuid import UUID, uuid4

from psycopg import Error as PostgresError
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


def _compute_percentile(
    sorted_values: Sequence[float], percentile: float
) -> float | None:
    if not sorted_values:
        return None
    rank = max(1, ceil((percentile / 100.0) * len(sorted_values)))
    return float(sorted_values[rank - 1])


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
            json.dumps(metric.usage.model_dump(mode="json"), separators=(",", ":"))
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
        """Compute tenant-scoped JSON aggregate metrics."""
        tenant_id = _extract_tenant_id(tenant)
        if window_start is not None and window_start.tzinfo is None:
            raise ValueError("window_start must be timezone-aware (UTC)")
        if window_end is not None and window_end.tzinfo is None:
            raise ValueError("window_end must be timezone-aware (UTC)")
        if (
            window_start is not None
            and window_end is not None
            and window_end < window_start
        ):
            raise ValueError("window_end must be >= window_start")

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
        if not include_simulated:
            clauses.append("simulated = FALSE")

        where_sql = " AND ".join(clauses)
        query = f"""
            SELECT
                cache_outcome,
                usage,
                latency_ms,
                status,
                estimated_cost,
                pricing_version,
                simulated,
                created_at
            FROM request_metrics
            WHERE {where_sql}
            ORDER BY created_at ASC
        """

        try:
            async with asyncio.timeout(self._timeout_s):
                async with self._postgres.pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(query, tuple(params))  # type: ignore[arg-type]
                        rows = await cur.fetchall()
        except (PostgresError, PoolClosed, TimeoutError, RuntimeError, OSError):
            raise MetricsStoreUnavailable() from None

        return self._aggregate_rows(
            tenant_id=tenant_id,
            rows=rows,
            window_start=window_start,
            window_end=window_end,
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

    def _aggregate_rows(
        self,
        *,
        tenant_id: UUID,
        rows: Sequence[tuple[object, ...]],
        window_start: datetime | None,
        window_end: datetime | None,
    ) -> TenantMetricsSummary:
        total_requests = len(rows)
        real_requests = 0
        simulated_requests = 0
        error_count = 0
        latencies: list[float] = []
        cache_outcomes: dict[str, int] = {outcome.value: 0 for outcome in CacheOutcome}
        real_prompt = 0
        real_completion = 0
        real_total = 0
        sim_prompt = 0
        sim_completion = 0
        sim_total = 0
        real_cost_sum: Decimal | None = None
        unknown_cost_requests = 0
        pricing_versions: set[str] = set()
        timestamps: list[datetime] = []

        for row in rows:
            (
                cache_outcome_raw,
                raw_usage,
                latency_ms_raw,
                status_raw,
                estimated_cost_raw,
                pricing_version_raw,
                simulated_raw,
                created_at_raw,
            ) = row
            outcome_str = str(cache_outcome_raw)
            cache_outcomes[outcome_str] = cache_outcomes.get(outcome_str, 0) + 1
            latencies.append(float(latency_ms_raw))  # type: ignore[arg-type]
            status_code = int(status_raw)  # type: ignore[arg-type]
            if status_code >= 400:
                error_count += 1
            is_simulated = bool(simulated_raw)
            if is_simulated:
                simulated_requests += 1
            else:
                real_requests += 1

            usage_dict = (
                json.loads(raw_usage) if isinstance(raw_usage, str) else raw_usage
            )
            if isinstance(usage_dict, dict):
                p_tok = int(usage_dict.get("prompt_tokens", 0))
                c_tok = int(usage_dict.get("completion_tokens", 0))
                t_tok = int(usage_dict.get("total_tokens", 0))
                if is_simulated:
                    sim_prompt += p_tok
                    sim_completion += c_tok
                    sim_total += t_tok
                else:
                    real_prompt += p_tok
                    real_completion += c_tok
                    real_total += t_tok

            if not is_simulated:
                if estimated_cost_raw is not None:
                    cost_val = Decimal(str(estimated_cost_raw))
                    real_cost_sum = (
                        cost_val if real_cost_sum is None else real_cost_sum + cost_val
                    )
                elif outcome_str not in (
                    CacheOutcome.HIT_L1.value,
                    CacheOutcome.HIT_L2.value,
                ):
                    unknown_cost_requests += 1

            if pricing_version_raw is not None:
                pricing_versions.add(str(pricing_version_raw))
            if isinstance(created_at_raw, datetime):
                timestamps.append(created_at_raw)

        latencies.sort()
        percentiles = LatencyPercentiles(
            p50_ms=_compute_percentile(latencies, 50.0),
            p95_ms=_compute_percentile(latencies, 95.0),
            p99_ms=_compute_percentile(latencies, 99.0),
        )
        error_rate = (error_count / total_requests) if total_requests > 0 else 0.0
        workload_mix = {
            key: (count / total_requests) if total_requests > 0 else 0.0
            for key, count in cache_outcomes.items()
        }

        rps: float | None = None
        if total_requests > 0:
            if window_start is not None and window_end is not None:
                span_s = (window_end - window_start).total_seconds()
                if span_s > 0:
                    rps = total_requests / span_s
            elif len(timestamps) >= 2:
                span_s = (timestamps[-1] - timestamps[0]).total_seconds()
                if span_s > 0:
                    rps = total_requests / span_s

        return TenantMetricsSummary(
            tenant_id=tenant_id,
            window_start=window_start,
            window_end=window_end,
            total_requests=total_requests,
            real_requests=real_requests,
            simulated_requests=simulated_requests,
            error_count=error_count,
            error_rate=error_rate,
            rps=rps,
            latency=percentiles,
            cache_outcomes=cache_outcomes,
            workload_mix=workload_mix,
            upstream_usage=UsageTotals(
                prompt_tokens=real_prompt,
                completion_tokens=real_completion,
                total_tokens=real_total,
            ),
            simulated_usage=UsageTotals(
                prompt_tokens=sim_prompt,
                completion_tokens=sim_completion,
                total_tokens=sim_total,
            ),
            estimated_cost_usd=real_cost_sum,
            unknown_cost_requests=unknown_cost_requests,
            pricing_versions=tuple(sorted(pricing_versions)),
            dropped_metrics_count=self._dropped_count,
        )
