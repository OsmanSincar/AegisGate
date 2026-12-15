import argparse
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from app.storage import StorageConfig
from scripts.benchmark.config import BenchmarkConfig, BenchmarkScenario
from scripts.benchmark.instrumentation import BenchmarkMeasurementError
from scripts.benchmark.integrated_gateway import IntegratedMockGatewayServer
from scripts.benchmark.local_mock_server import LocalMockGatewayServer
from scripts.benchmark.report import (
    BenchmarkMetricsCollector,
    BenchmarkReport,
    BenchmarkSample,
    format_markdown_summary,
    write_report_json,
)
from scripts.benchmark.safety import (
    HarnessTargetProtocol,
    validate_no_live_providers,
    verify_harness_target,
)


def run_benchmark(
    config: BenchmarkConfig,
    *,
    target: HarnessTargetProtocol | None = None,
    env: Mapping[str, str] | None = None,
    output_json: Path | None = None,
) -> BenchmarkReport:
    """Execute a deterministic headless Locust benchmark ONLY against an active, attested harness target.

    Refuses arbitrary URLs, duck-typed fakes, stopped/stale sessions, or live-configured
    environments before any warmup or measured POST request is sent. Correlates every
    measured X-Request-ID against the verified session's DispatchTracker.
    """
    validate_no_live_providers(provider_mode=config.provider_mode, env=env)
    session = verify_harness_target(
        target,
        expected_host=config.target_host,
        expected_target_type=config.target_type,
        expected_provider_mode=config.provider_mode,
    )
    # The worker uses the immutable server-owned origin that was attested above.
    config = config.model_copy(update={"target_host": session.url})
    worker_env_subset = dict(os.environ if env is None else env)
    worker_payload = json.dumps(
        {
            "session_id": session.session_id,
            "session_secret": session.session_secret,
            "config": config.model_dump(mode="json"),
            "env": worker_env_subset,
        }
    )

    proc = subprocess.run(
        [sys.executable, "-m", "scripts.benchmark._locust_worker"],
        input=worker_payload,
        text=True,
        capture_output=True,
        timeout=max(30.0, config.warmup_s + config.duration_s + 25.0),
        check=False,
    )
    if proc.returncode != 0:
        raise BenchmarkMeasurementError(
            f"Locust worker failed with exit code {proc.returncode}: {proc.stderr.strip()}"
        )

    try:
        worker_out = json.loads(proc.stdout)
        measured_duration_s = float(worker_out["measured_duration_s"])
        raw_samples = worker_out["samples"]
    except Exception as exc:
        raise BenchmarkMeasurementError(
            "Invalid benchmark worker output: missing structured measurement evidence"
        ) from exc

    collector = BenchmarkMetricsCollector()
    for item in raw_samples:
        collector.add(BenchmarkSample(**item))

    report = collector.build_report(
        config=config,
        measured_duration_s=measured_duration_s,
        dispatch_tracker=session.dispatch_tracker,
    )
    if output_json is not None:
        write_report_json(report, output_json)
    return report


def run_managed_benchmark(
    *,
    scenario: BenchmarkScenario = BenchmarkScenario.CACHE_OFF,
    seed: int = 42,
    users: int = 4,
    spawn_rate: float = 2.0,
    warmup_s: float = 1.0,
    duration_s: float = 5.0,
    provider_mode: str = "mock",
    primary_delay_ms: float = 20.0,
    fallback_delay_ms: float = 35.0,
    rate_limit_quota: int | None = None,
    storage_config: StorageConfig | None = None,
    env: Mapping[str, str] | None = None,
    output_json: Path | None = None,
) -> BenchmarkReport:
    """Start, own, attest, measure, and tear down an isolated Mock/Chaos benchmark target."""
    if storage_config is not None:
        with IntegratedMockGatewayServer(
            storage_config,
            provider_mode=provider_mode,
            primary_delay_ms=primary_delay_ms,
            fallback_delay_ms=fallback_delay_ms,
            requests_per_window=rate_limit_quota or 5000,
        ) as gateway:
            config = BenchmarkConfig(
                scenario=scenario,
                target_host=gateway.url,
                seed=seed,
                users=users,
                spawn_rate=spawn_rate,
                warmup_s=warmup_s,
                duration_s=duration_s,
                provider_mode=provider_mode,
                primary_delay_ms=primary_delay_ms,
                fallback_delay_ms=fallback_delay_ms,
                api_keys=(gateway.api_key,),
                target_type="integrated_mock_gateway",
            )
            return run_benchmark(
                config, target=gateway, env=env, output_json=output_json
            )

    with LocalMockGatewayServer(
        provider_mode=provider_mode,
        primary_delay_ms=primary_delay_ms,
        fallback_delay_ms=fallback_delay_ms,
        rate_limit_quota=rate_limit_quota,
    ) as server:
        config = BenchmarkConfig(
            scenario=scenario,
            target_host=server.url,
            seed=seed,
            users=users,
            spawn_rate=spawn_rate,
            warmup_s=warmup_s,
            duration_s=duration_s,
            provider_mode=provider_mode,
            primary_delay_ms=primary_delay_ms,
            fallback_delay_ms=fallback_delay_ms,
            target_type="local_mock_harness",
        )
        return run_benchmark(config, target=server, env=env, output_json=output_json)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run deterministic local AegisGate Locust benchmark scenarios against a harness-owned mock target."
    )
    parser.add_argument(
        "--scenario",
        choices=[s.value for s in BenchmarkScenario],
        default=BenchmarkScenario.CACHE_OFF.value,
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--users", type=int, default=4)
    parser.add_argument("--spawn-rate", type=float, default=2.0)
    parser.add_argument("--warmup-s", type=float, default=1.0)
    parser.add_argument("--duration-s", type=float, default=5.0)
    parser.add_argument("--provider-mode", choices=["mock", "chaos"], default="mock")
    parser.add_argument("--primary-delay-ms", type=float, default=20.0)
    parser.add_argument("--fallback-delay-ms", type=float, default=35.0)
    parser.add_argument("--rate-limit-quota", type=int, default=None)
    parser.add_argument("--output-json", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    report = run_managed_benchmark(
        scenario=BenchmarkScenario(args.scenario),
        seed=args.seed,
        users=args.users,
        spawn_rate=args.spawn_rate,
        warmup_s=args.warmup_s,
        duration_s=args.duration_s,
        provider_mode=args.provider_mode,
        primary_delay_ms=args.primary_delay_ms,
        fallback_delay_ms=args.fallback_delay_ms,
        rate_limit_quota=args.rate_limit_quota,
        output_json=args.output_json,
    )
    print(format_markdown_summary(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
