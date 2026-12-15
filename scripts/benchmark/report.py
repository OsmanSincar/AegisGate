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
from scripts.benchmark.instrumentation import BenchmarkMeasurementError, DispatchTracker

_CACHE_HIT_LAYERS = frozenset({"HIT-L1", "HIT-L2"})


@dataclass(frozen=True, slots=True)
class BenchmarkSample:
    """Single measured HTTP request outcome (never stores prompts or API keys)."""

    request_id: str | None
    label: str
    case_kind: str
    status_code: int
    latency_ms: float
    cache_outcome: str
    provider: str | None
    is_error: bool
    is_warmup: bool
    is_negative_semantic_case: bool = False
    is_correct_hit: bool = False
    is_false_hit: bool = False
    is_false_miss: bool = False


def evaluate_cache_correctness(
    *,
    status_code: int,
    cache_outcome: str,
    actual_answer: str | None,
    expected_answer: str | None,
    forbidden_answers: Sequence[str] = (),
    is_negative_semantic_case: bool = False,
    expect_cache_hit: bool | None = None,
) -> tuple[bool, bool, bool]:
    """Return (is_correct_hit, is_false_hit, is_false_miss) for any cache layer (L1 or L2)."""
    if status_code != 200:
        return False, False, False

    is_hit = cache_outcome in _CACHE_HIT_LAYERS
    if is_hit:
        if is_negative_semantic_case:
            return False, True, False
        if actual_answer is not None and actual_answer in forbidden_answers:
            return False, True, False
        if expected_answer is not None and actual_answer != expected_answer:
            return False, True, False
        return True, False, False

    # Non-hit (MISS or BYPASS)
    if expect_cache_hit is True:
        return False, False, True
    return False, False, False


class EnvironmentMetadata(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    python_version: str
    platform: str
    cpu_count: int | None
    locust_version: str
    git_commit: str | None
    timestamp_utc: datetime


class BenchmarkReport(BaseModel):
    """Reproducible benchmark output; always labeled simulated with verified dispatch counts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    simulated: Literal[True] = True
    target_type: Literal["local_mock_harness", "integrated_mock_gateway"]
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
    upstream_dispatch_count: int = Field(ge=0)
    warmup_dispatch_count: int = Field(ge=0)
    dispatches_by_provider: dict[str, int]
    correct_hit_count: int = Field(ge=0)
    correct_hits_by_layer: dict[str, int]
    false_hit_count: int = Field(ge=0)
    false_hits_by_layer: dict[str, int]
    false_miss_count: int = Field(ge=0)
    negative_case_count: int = Field(ge=0)
    case_counts: dict[str, int]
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
    """Thread-safe collector separating warmup and measured traffic with exact dispatch attribution."""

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
        dispatch_tracker: DispatchTracker | None,
        environment: EnvironmentMetadata | None = None,
    ) -> BenchmarkReport:
        if dispatch_tracker is None or not isinstance(
            dispatch_tracker, DispatchTracker
        ):
            raise BenchmarkMeasurementError(
                "Invalid benchmark run: missing DispatchTracker measurement evidence"
            )

        samples = self.snapshot()
        warmup_samples = [s for s in samples if s.is_warmup]
        measured = [s for s in samples if not s.is_warmup]
        measured_count = len(measured)

        # Every HTTP response must carry X-Request-ID so provider dispatches can be
        # attributed accurately to warmup vs measured windows without inference.
        missing_ids = [
            s for s in samples if not s.request_id or not s.request_id.strip()
        ]
        if missing_ids:
            raise BenchmarkMeasurementError(
                f"Invalid benchmark run: {len(missing_ids)} sample(s) missing X-Request-ID measurement evidence"
            )

        warmup_ids = {s.request_id for s in warmup_samples if s.request_id}
        measured_ids = {s.request_id for s in measured if s.request_id}
        warmup_dispatches, _ = dispatch_tracker.count_for_request_ids(warmup_ids)
        measured_dispatches, dispatches_by_provider = (
            dispatch_tracker.count_for_request_ids(measured_ids)
        )

        # Fail closed if any measured non-cached 200 response lacks matching dispatch evidence.
        unattributed_non_cache_200 = [
            s
            for s in measured
            if s.status_code == 200
            and s.cache_outcome not in _CACHE_HIT_LAYERS
            and (
                not s.request_id
                or dispatch_tracker.count_for_request_id(s.request_id) < 1
            )
        ]
        if unattributed_non_cache_200:
            raise BenchmarkMeasurementError(
                f"Invalid benchmark run: {len(unattributed_non_cache_200)} measured non-cache 200 response(s) have zero recorded mock provider dispatches"
            )

        latencies = sorted(s.latency_ms for s in measured)
        error_count = sum(1 for s in measured if s.is_error)
        rate_limited_count = sum(1 for s in measured if s.status_code == 429)

        cache_outcomes: dict[str, int] = {
            "HIT-L1": 0,
            "HIT-L2": 0,
            "MISS": 0,
            "BYPASS": 0,
        }
        correct_hits_by_layer: dict[str, int] = {"HIT-L1": 0, "HIT-L2": 0}
        false_hits_by_layer: dict[str, int] = {"HIT-L1": 0, "HIT-L2": 0}
        case_counts: dict[str, int] = {}
        status_counts: dict[str, int] = {}
        negative_cases = 0
        correct_hits = 0
        false_hits = 0
        false_misses = 0

        for sample in measured:
            outcome = sample.cache_outcome
            cache_outcomes[outcome] = cache_outcomes.get(outcome, 0) + 1
            case_counts[sample.case_kind] = case_counts.get(sample.case_kind, 0) + 1
            status_key = str(sample.status_code)
            status_counts[status_key] = status_counts.get(status_key, 0) + 1
            if sample.is_negative_semantic_case:
                negative_cases += 1
            if sample.is_correct_hit:
                correct_hits += 1
                correct_hits_by_layer[outcome] = (
                    correct_hits_by_layer.get(outcome, 0) + 1
                )
            if sample.is_false_hit:
                false_hits += 1
                false_hits_by_layer[outcome] = false_hits_by_layer.get(outcome, 0) + 1
            if sample.is_false_miss:
                false_misses += 1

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
            warmup_requests=len(warmup_samples),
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
            upstream_dispatch_count=measured_dispatches,
            warmup_dispatch_count=warmup_dispatches,
            dispatches_by_provider=dispatches_by_provider,
            correct_hit_count=correct_hits,
            correct_hits_by_layer=correct_hits_by_layer,
            false_hit_count=false_hits,
            false_hits_by_layer=false_hits_by_layer,
            false_miss_count=false_misses,
            negative_case_count=negative_cases,
            case_counts=dict(sorted(case_counts.items())),
            status_counts=dict(sorted(status_counts.items())),
        )


def write_report_json(report: BenchmarkReport, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return output_path


def format_markdown_summary(report: BenchmarkReport) -> str:
    return "\n".join(
        [
            f"### Benchmark Summary ({report.scenario.value}, simulated={report.simulated}, target={report.target_type})",
            f"- Seed: `{report.seed}` | Warmup: `{report.warmup_requests}` ({report.warmup_dispatch_count} dispatches) | Measured: `{report.measured_requests}` ({report.measured_duration_s}s)",
            f"- Latency (ms): p50=`{report.p50_ms}`, p95=`{report.p95_ms}`, p99=`{report.p99_ms}` | RPS: `{report.rps}`",
            f"- Errors: `{report.error_count}` (rate `{report.error_rate:.2%}`) | Rate-limited (429): `{report.rate_limited_count}`",
            f"- Cache hit rate: `{report.cache_hit_rate:.2%}` (L1 `{report.l1_hit_rate:.2%}`, L2 `{report.l2_hit_rate:.2%}`) | Actual upstream dispatches: `{report.upstream_dispatch_count}` ({report.dispatches_by_provider})",
            f"- Correct hits: `{report.correct_hit_count}` ({report.correct_hits_by_layer}) | False hits: `{report.false_hit_count}` ({report.false_hits_by_layer}) | False misses: `{report.false_miss_count}`",
        ]
    )
