from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from math import isfinite
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.providers.base import ProviderUsage


class CacheOutcome(StrEnum):
    HIT_L1 = "HIT-L1"
    HIT_L2 = "HIT-L2"
    MISS = "MISS"
    BYPASS = "BYPASS"


class ProviderAttemptMetric(BaseModel):
    """Sanitized upstream attempt metadata. Never stores prompts, bodies, or keys."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str = Field(min_length=1, max_length=64)
    actual_model: str | None = Field(default=None, min_length=1, max_length=128)
    outcome: Literal["ok", "error", "skipped"]
    error_kind: str | None = Field(default=None, min_length=1, max_length=64)
    latency_ms: float | None = Field(default=None, ge=0.0)
    retryable: bool | None = None

    @field_validator("latency_ms")
    @classmethod
    def _validate_finite_latency(cls, value: float | None) -> float | None:
        if value is not None and not isfinite(value):
            raise ValueError("latency_ms must be finite")
        return value


class TokenUsageMetric(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    billable_output_tokens: int | None = Field(default=None, ge=0)
    billable_output_known: bool = True

    @model_validator(mode="after")
    def _validate_billable_output(self) -> "TokenUsageMetric":
        if not self.billable_output_known and self.billable_output_tokens is not None:
            raise ValueError(
                "billable_output_tokens must be None when billable_output_known is False"
            )
        return self

    @classmethod
    def from_provider_usage(
        cls, usage: ProviderUsage | None
    ) -> "TokenUsageMetric | None":
        if usage is None:
            return None
        return cls(
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
            billable_output_tokens=usage.billable_output_tokens,
            billable_output_known=usage.billable_output_known,
        )


class RequestMetricRecord(BaseModel):
    """Persisted per-request metric row matching request_metrics without secrets or payloads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: str = Field(min_length=1, max_length=128)
    tenant_id: UUID
    cache_outcome: CacheOutcome
    provider_attempts: tuple[ProviderAttemptMetric, ...] = ()
    usage: TokenUsageMetric | None = None
    latency_ms: float = Field(ge=0.0)
    status: int = Field(ge=100, le=599)
    estimated_cost: Decimal | None = None
    pricing_version: str | None = Field(default=None, min_length=1, max_length=128)
    simulated: bool = False
    created_at: datetime

    @field_validator("latency_ms")
    @classmethod
    def _validate_latency_finite(cls, value: float) -> float:
        if not isfinite(value):
            raise ValueError("latency_ms must be finite")
        return value

    @field_validator("created_at")
    @classmethod
    def _validate_created_at_tz(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("created_at must be timezone-aware (UTC)")
        return value

    @field_validator("estimated_cost")
    @classmethod
    def _validate_cost_non_negative(cls, value: Decimal | None) -> Decimal | None:
        if value is not None:
            if not value.is_finite() or value < Decimal("0"):
                raise ValueError("estimated_cost must be finite and non-negative")
        return value

    @model_validator(mode="after")
    def _validate_honesty_invariants(self) -> "RequestMetricRecord":
        if self.cache_outcome in (CacheOutcome.HIT_L1, CacheOutcome.HIT_L2):
            if self.usage is not None:
                raise ValueError("Cache hits must not record billed upstream usage")
            if self.estimated_cost is not None:
                raise ValueError("Cache hits must not record upstream estimated_cost")
        if self.estimated_cost is not None and self.pricing_version is None:
            raise ValueError("estimated_cost requires an explicit pricing_version")
        return self


class LatencyPercentiles(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    p50_ms: float | None = None
    p95_ms: float | None = None
    p99_ms: float | None = None


class UsageTotals(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)


class TenantMetricsSummary(BaseModel):
    """Tenant-scoped JSON aggregate metrics for GET /metrics."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: UUID
    window_start: datetime | None = None
    window_end: datetime | None = None
    total_requests: int = Field(ge=0)
    real_requests: int = Field(ge=0)
    simulated_requests: int = Field(ge=0)
    error_count: int = Field(ge=0)
    error_rate: float = Field(ge=0.0, le=1.0)
    rps: float | None = Field(default=None, ge=0.0)
    latency: LatencyPercentiles
    cache_outcomes: dict[str, int]
    workload_mix: dict[str, float]
    upstream_usage: UsageTotals
    simulated_usage: UsageTotals
    estimated_cost_usd: Decimal | None = None
    unknown_cost_requests: int = Field(ge=0)
    pricing_versions: tuple[str, ...] = ()
    dropped_metrics_count: int = Field(ge=0)


@dataclass(frozen=True, slots=True)
class CostEstimate:
    estimated_cost: Decimal | None
    pricing_version: str | None
    source: str | None
    effective_date: str | None
