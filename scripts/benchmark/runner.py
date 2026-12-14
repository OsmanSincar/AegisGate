import argparse
import time
from collections.abc import Mapping
from pathlib import Path

import gevent
from locust.env import Environment

from scripts.benchmark.config import BenchmarkConfig, BenchmarkScenario
from scripts.benchmark.locustfile import AegisGateBenchmarkUser
from scripts.benchmark.report import (
    BenchmarkMetricsCollector,
    BenchmarkReport,
    format_markdown_summary,
    write_report_json,
)
from scripts.benchmark.safety import validate_benchmark_safety


def run_benchmark(
    config: BenchmarkConfig,
    *,
    env: Mapping[str, str] | None = None,
    output_json: Path | None = None,
) -> BenchmarkReport:
    """Execute a deterministic headless Locust benchmark against a local mock target."""
    normalized_host = validate_benchmark_safety(
        target_host=config.target_host,
        provider_mode=config.provider_mode,
        env=env,
    )
    collector = BenchmarkMetricsCollector()
    environment = Environment(
        user_classes=[AegisGateBenchmarkUser],
        host=normalized_host,
    )
    environment.aegis_config = config  # type: ignore[attr-defined]
    environment.aegis_collector = collector  # type: ignore[attr-defined]

    runner = environment.create_local_runner()
    measure_start = time.monotonic() + config.warmup_s
    environment.aegis_measure_start = measure_start  # type: ignore[attr-defined]

    try:
        runner.start(user_count=config.users, spawn_rate=config.spawn_rate)
        gevent.sleep(config.warmup_s + config.duration_s)
    finally:
        runner.quit()
        if runner.greenlet is not None:
            runner.greenlet.join(timeout=5.0)

    actual_measured_s = max(0.0, time.monotonic() - measure_start)
    report = collector.build_report(
        config=config,
        measured_duration_s=actual_measured_s,
    )
    if output_json is not None:
        write_report_json(report, output_json)
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run deterministic local AegisGate Locust benchmark scenarios."
    )
    parser.add_argument(
        "--scenario",
        choices=[s.value for s in BenchmarkScenario],
        default=BenchmarkScenario.CACHE_OFF.value,
    )
    parser.add_argument("--host", default="http://127.0.0.1:8000")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--users", type=int, default=4)
    parser.add_argument("--spawn-rate", type=float, default=2.0)
    parser.add_argument("--warmup-s", type=float, default=1.0)
    parser.add_argument("--duration-s", type=float, default=5.0)
    parser.add_argument("--provider-mode", choices=["mock", "chaos"], default="mock")
    parser.add_argument(
        "--target-type",
        choices=["local_gateway", "local_mock_harness"],
        default="local_gateway",
    )
    parser.add_argument("--output-json", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = BenchmarkConfig(
        scenario=BenchmarkScenario(args.scenario),
        target_host=args.host,
        seed=args.seed,
        users=args.users,
        spawn_rate=args.spawn_rate,
        warmup_s=args.warmup_s,
        duration_s=args.duration_s,
        provider_mode=args.provider_mode,
        target_type=args.target_type,
    )
    report = run_benchmark(config, output_json=args.output_json)
    print(format_markdown_summary(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
