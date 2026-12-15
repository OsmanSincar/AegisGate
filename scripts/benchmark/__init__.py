"""Deterministic local Locust benchmark harness for AegisGate."""

from scripts.benchmark.config import BenchmarkConfig, BenchmarkScenario
from scripts.benchmark.instrumentation import (
    BenchmarkMeasurementError,
    CountingMockProvider,
    DispatchEvent,
    DispatchTracker,
)
from scripts.benchmark.integrated_gateway import IntegratedMockGatewayServer
from scripts.benchmark.local_mock_server import (
    DeterministicAnswerMockProvider,
    LocalMockGatewayServer,
)
from scripts.benchmark.report import (
    BenchmarkMetricsCollector,
    BenchmarkReport,
    BenchmarkSample,
    EnvironmentMetadata,
    capture_environment_metadata,
    evaluate_cache_correctness,
    format_markdown_summary,
    write_report_json,
)
from scripts.benchmark.runner import run_benchmark
from scripts.benchmark.safety import (
    HarnessTargetProtocol,
    LiveEndpointBlockedError,
    validate_benchmark_safety,
    validate_local_target_host,
    validate_no_live_providers,
    verify_harness_target,
)
from scripts.benchmark.workloads import (
    EXACT_ANSWERS,
    FAQ_ANSWERS,
    WorkloadGenerator,
    WorkloadRequest,
)

__all__ = [
    "BenchmarkConfig",
    "BenchmarkMeasurementError",
    "BenchmarkMetricsCollector",
    "BenchmarkReport",
    "BenchmarkSample",
    "BenchmarkScenario",
    "CountingMockProvider",
    "DeterministicAnswerMockProvider",
    "DispatchEvent",
    "DispatchTracker",
    "EXACT_ANSWERS",
    "EnvironmentMetadata",
    "FAQ_ANSWERS",
    "HarnessTargetProtocol",
    "IntegratedMockGatewayServer",
    "LiveEndpointBlockedError",
    "LocalMockGatewayServer",
    "WorkloadGenerator",
    "WorkloadRequest",
    "capture_environment_metadata",
    "evaluate_cache_correctness",
    "format_markdown_summary",
    "run_benchmark",
    "validate_benchmark_safety",
    "validate_local_target_host",
    "validate_no_live_providers",
    "verify_harness_target",
    "write_report_json",
]
