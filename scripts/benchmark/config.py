from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from scripts.benchmark.safety import validate_local_target_host


class BenchmarkScenario(StrEnum):
    CACHE_OFF = "cache_off"
    L1_EXACT = "l1_exact"
    L2_SEMANTIC = "l2_semantic"
    CHAOS_FALLBACK = "chaos_fallback"
    CONCURRENT_RATE_LIMIT = "concurrent_rate_limit"
    MIXED = "mixed"


class BenchmarkConfig(BaseModel):
    """Reproducible benchmark run configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scenario: BenchmarkScenario = BenchmarkScenario.CACHE_OFF
    target_host: str = "http://127.0.0.1:8000"
    seed: int = Field(default=42, ge=0)
    users: int = Field(default=4, ge=1, le=512)
    spawn_rate: float = Field(default=2.0, gt=0.0, le=512.0)
    warmup_s: float = Field(default=1.0, ge=0.0, le=300.0)
    duration_s: float = Field(default=5.0, gt=0.0, le=3600.0)
    provider_mode: Literal["mock", "chaos"] = "mock"
    primary_delay_ms: float = Field(default=20.0, ge=0.0, le=10_000.0)
    fallback_delay_ms: float = Field(default=35.0, ge=0.0, le=10_000.0)
    logical_model: str = Field(default="chat", min_length=1, max_length=64)
    max_tokens: int = Field(default=64, ge=1, le=4096)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    api_keys: tuple[str, ...] = Field(
        default=("ag_bench_local_mock_tenant_a_00000000000000000000",),
        min_length=1,
    )
    target_type: Literal["local_mock_harness", "integrated_mock_gateway"] = (
        "integrated_mock_gateway"
    )

    @field_validator("target_host")
    @classmethod
    def _validate_target_host(cls, value: str) -> str:
        return validate_local_target_host(value)

    def redacted_dict(self) -> dict[str, object]:
        """Serialize configuration for reports with all API keys redacted."""
        data = self.model_dump(mode="json")
        data["api_keys"] = [
            f"<redacted-key-{idx + 1}>" for idx in range(len(self.api_keys))
        ]
        return data
