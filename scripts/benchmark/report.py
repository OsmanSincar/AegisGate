import os
import platform
import subprocess
import sys
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from scripts.benchmark.config import BenchmarkConfig, BenchmarkScenario


@dataclass(frozen=True, slots=True)
class BenchmarkSample:
    """Single measured HTTP request outcome (never stores prompts or API keys)."""

    label: str
    status_code: int
    latency_ms: float
    cache_outcome: str
    provider: str | None
    is_error: bool
    is_warmup: bool
    is_negative_semantic_case: bool = False
    is_false_hit: bool = False


class EnvironmentMetadata(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    python_version: str
    platform: str
    cpu_count: int | None
    locust_version: str
    git_commit: str | None
    timestamp_utc: datetime


class BenchmarkReport(BaseModel):
    """Reproducible benchmark output; always labeled simulated when using mock/chaos."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    simulated: Literal[True] = True
    target_type: Literal["local_mock_harness", "local_gateway"]
    scenario: BenchmarkScenario
    seed: int
    config: dict[str, object]
    environment: EnvironmentMetadata
    warmup_requests: int = Field(ge=0)
    measured_requests: int = Field(ge=0)
    measured_duration_s: float = Field(ge=0.0)
    p50_ms: float | None = None
    p95_ms: float | None = None
    p99_ms: float | None = None
    rps: float = Field(ge=0.0)
    error_count: int = Field(ge=0)
    error_rate: float = Field(ge=0.0, le=1.0)
    rate_limited_count: int = Field(ge=0)
    cache_outcomes: dict[str, int]
    cache_hit_rate: float = Field(ge=0.0, le=1.0)
    l1_hit_rate: float = Field(ge=0.0, le=1.0)
    l2_hit_rate: float = Field(ge=0.0, le=1.0)
    upstream_call_count: int = Field(ge=0)
    negative_case_count: int = Field(ge=0)
    false_hit_count: int = Field(ge=0)
    status_counts: dict[str, int]


def _percentile(sorted_values: Sequence[float], pct: float) -> float | None:
    if not sorted_values:
        return None
    rank = max(1, ceil((pct / 100.0) * len(sorted_values)))
    return round(float(sorted_values[rank - 1]), 3)


def _detect_git_commit() -> str | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            text=True,
            capture_output=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0:
            commit = proc.stdout.strip()
            return commit or None
    except Exception:
        return None
    return None


def capture_environment_metadata() -> EnvironmentMetadata:
    from importlib.metadata import PackageNotFoundError, version

    try:
        locust_ver = version("locust")
    except PackageNotFoundError:
        locust_ver = "unavailable"
    return EnvironmentMetadata(
        python_version=sys.version.split()[0],
        platform=platform.platform(),
        cpu_count=os.cpu_count(),
        locust_version=locust_ver,
        git_commit=_detect_git_commit(),
        timestamp_utc=datetime.now(tz=UTC),
    )


class BenchmarkMetricsCollector:
    """Thread-safe collector separating warmup and measured benchmark traffic."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._samples: list[BenchmarkSample] = []

    def add(self, sample: BenchmarkSample) -> None:
        with self._lock:
            self._samples.append(sample)

    def snapshot(self) -> list[BenchmarkSample]:
        with self._lock:
            return list(self._samples)

    def build_report(
        self,
        *,
        config: BenchmarkConfig,
        measured_duration_s: float,
        environment: EnvironmentMetadata | None = None,
    ) -> BenchmarkReport:
        samples = self.snapshot()
        warmup_count = sum(1 for s in samples if s.is_warmup)
        measured = [s for s in samples if not s.is_warmup]
        measured_count = len(measured)

        latencies = sorted(s.latency_ms for s in measured)
        error_count = sum(1 for s in measured if s.is_error)
        rate_limited_count = sum(1 for s in measured if s.status_code == 429)

        cache_outcomes: dict[str, int] = {
            "HIT-L1": 0,
            "HIT-L2": 0,
            "MISS": 0,
            "BYPASS": 0,
        }
        status_counts: dict[str, int] = {}
        upstream_calls = 0
        negative_cases = 0
        false_hits = 0

        for sample in measured:
            outcome = sample.cache_outcome
            cache_outcomes[outcome] = cache_outcomes.get(outcome, 0) + 1
            status_key = str(sample.status_code)
            status_counts[status_key] = status_counts.get(status_key, 0) + 1
            if outcome not in ("HIT-L1", "HIT-L2") and sample.status_code != 429:
                upstream_calls += 1
            if sample.is_negative_semantic_case:
                negative_cases += 1
            if sample.is_false_hit:
                false_hits += 1

        effective_duration = max(measured_duration_s, 1e-6)
        rps = (
            round(measured_count / effective_duration, 3) if measured_count > 0 else 0.0
        )
        error_rate = (
            round(error_count / measured_count, 6) if measured_count > 0 else 0.0
        )
        l1_hits = cache_outcomes["HIT-L1"]
        l2_hits = cache_outcomes["HIT-L2"]
        total_hits = l1_hits + l2_hits
        cache_hit_rate = (
            round(total_hits / measured_count, 6) if measured_count > 0 else 0.0
        )
        l1_hit_rate = round(l1_hits / measured_count, 6) if measured_count > 0 else 0.0
        l2_hit_rate = round(l2_hits / measured_count, 6) if measured_count > 0 else 0.0

        return BenchmarkReport(
            simulated=True,
            target_type=config.target_type,
            scenario=config.scenario,
            seed=config.seed,
            config=config.redacted_dict(),
            environment=(
                capture_environment_metadata() if environment is None else environment
            ),
            warmup_requests=warmup_count,
            measured_requests=measured_count,
            measured_duration_s=round(measured_duration_s, 4),
            p50_ms=_percentile(latencies, 50.0),
            p95_ms=_percentile(latencies, 95.0),
            p99_ms=_percentile(latencies, 99.0),
            rps=rps,
            error_count=error_count,
            error_rate=error_rate,
            rate_limited_count=rate_limited_count,
            cache_outcomes=cache_outcomes,
            cache_hit_rate=cache_hit_rate,
            l1_hit_rate=l1_hit_rate,
            l2_hit_rate=l2_hit_rate,
            upstream_call_count=upstream_calls,
            negative_case_count=negative_cases,
            false_hit_count=false_hits,
            status_counts=status_counts,
        )


def write_report_json(report: BenchmarkReport, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return output_path


def format_markdown_summary(report: BenchmarkReport) -> str:
    return "\n".join(
        [
            f"### Benchmark Summary ({report.scenario.value}, simulated={report.simulated}, target={report.target_type})",
            f"- Seed: `{report.seed}` | Warmup: `{report.warmup_requests}` | Measured: `{report.measured_requests}` ({report.measured_duration_s}s)",
            f"- Latency (ms): p50=`{report.p50_ms}`, p95=`{report.p95_ms}`, p99=`{report.p99_ms}` | RPS: `{report.rps}`",
            f"- Errors: `{report.error_count}` (rate `{report.error_rate:.2%}`) | Rate-limited (429): `{report.rate_limited_count}`",
            f"- Cache hit rate: `{report.cache_hit_rate:.2%}` (L1 `{report.l1_hit_rate:.2%}`, L2 `{report.l2_hit_rate:.2%}`) | Upstream calls: `{report.upstream_call_count}`",
            f"- Negative semantic cases: `{report.negative_case_count}` | False hits: `{report.false_hit_count}`",
        ]
    )
