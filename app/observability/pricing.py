from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.observability.models import CacheOutcome, CostEstimate, TokenUsageMetric

_ONE_MILLION = Decimal("1000000")
_COST_QUANTUM = Decimal("0.00000001")


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """Explicit per-million token pricing entry with provenance."""

    provider: str
    model: str
    input_per_million_usd: Decimal
    output_per_million_usd: Decimal
    source: str
    effective_date: str

    def __post_init__(self) -> None:
        if not self.provider.strip():
            raise ValueError("provider must not be empty")
        if not self.model.strip():
            raise ValueError("model must not be empty")
        if not self.source.strip():
            raise ValueError("source must not be empty")
        if not self.effective_date.strip():
            raise ValueError("effective_date must not be empty")
        if (
            not self.input_per_million_usd.is_finite()
            or self.input_per_million_usd < Decimal("0")
        ):
            raise ValueError("input_per_million_usd must be finite and non-negative")
        if (
            not self.output_per_million_usd.is_finite()
            or self.output_per_million_usd < Decimal("0")
        ):
            raise ValueError("output_per_million_usd must be finite and non-negative")


class PricingCatalog:
    """Versioned pricing catalog that returns null cost for any unknown model or usage."""

    def __init__(
        self,
        *,
        version: str,
        source: str,
        effective_date: str,
        prices: Iterable[ModelPrice] = (),
    ) -> None:
        if not version.strip():
            raise ValueError("pricing version must not be empty")
        if not source.strip():
            raise ValueError("pricing source must not be empty")
        if not effective_date.strip():
            raise ValueError("pricing effective_date must not be empty")
        self.version = version.strip()
        self.source = source.strip()
        self.effective_date = effective_date.strip()
        self._prices: dict[tuple[str, str], ModelPrice] = {}
        for price in prices:
            key = (price.provider.strip().lower(), price.model.strip())
            self._prices[key] = price

    @classmethod
    def empty(cls) -> "PricingCatalog":
        return cls(
            version="unconfigured",
            source="none",
            effective_date="1970-01-01",
            prices=(),
        )

    def lookup(
        self, provider: str | None, actual_model: str | None
    ) -> ModelPrice | None:
        if not provider or not actual_model:
            return None
        return self._prices.get((provider.strip().lower(), actual_model.strip()))

    def estimate(
        self,
        *,
        provider: str | None,
        actual_model: str | None,
        usage: TokenUsageMetric | None,
        cache_outcome: CacheOutcome,
        simulated: bool = False,
    ) -> CostEstimate:
        if cache_outcome in (CacheOutcome.HIT_L1, CacheOutcome.HIT_L2):
            return CostEstimate(
                estimated_cost=None,
                pricing_version=None,
                source=None,
                effective_date=None,
            )
        if simulated or usage is None or not usage.billable_output_known:
            return CostEstimate(
                estimated_cost=None,
                pricing_version=None,
                source=None,
                effective_date=None,
            )
        price = self.lookup(provider, actual_model)
        if price is None:
            return CostEstimate(
                estimated_cost=None,
                pricing_version=None,
                source=None,
                effective_date=None,
            )
        billable_output = (
            usage.billable_output_tokens
            if usage.billable_output_tokens is not None
            else usage.completion_tokens
        )
        raw_cost = (
            Decimal(usage.prompt_tokens) * price.input_per_million_usd
            + Decimal(billable_output) * price.output_per_million_usd
        ) / _ONE_MILLION
        quantized = raw_cost.quantize(_COST_QUANTUM, rounding=ROUND_HALF_UP)
        return CostEstimate(
            estimated_cost=quantized,
            pricing_version=self.version,
            source=price.source,
            effective_date=price.effective_date,
        )
