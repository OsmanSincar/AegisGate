import json
import subprocess
import sys
from pathlib import Path

from scripts.benchmark import (
    BenchmarkConfig,
    BenchmarkReport,
    BenchmarkScenario,
    LocalMockGatewayServer,
)


def _run_headless_cli(
    cfg: BenchmarkConfig,
    output_json: Path,
) -> BenchmarkReport:
    """Run scripts.benchmark.runner in an isolated subprocess to keep gevent monkey-patching isolated."""
    cmd = [
        sys.executable,
        "-m",
        "scripts.benchmark.runner",
        "--scenario",
        cfg.scenario.value,
        "--host",
        cfg.target_host,
        "--seed",
        str(cfg.seed),
        "--users",
        str(cfg.users),
        "--spawn-rate",
        str(cfg.spawn_rate),
        "--warmup-s",
        str(cfg.warmup_s),
        "--duration-s",
        str(cfg.duration_s),
        "--provider-mode",
        cfg.provider_mode,
        "--target-type",
        cfg.target_type,
        "--output-json",
        str(output_json),
    ]
    proc = subprocess.run(
        cmd,
        text=True,
        capture_output=True,
        timeout=30,
        check=True,
    )
    assert "Benchmark Summary" in proc.stdout
    return BenchmarkReport.model_validate_json(output_json.read_text(encoding="utf-8"))


def test_locust_smoke_cache_off_and_report_output(tmp_path: Path) -> None:
    report_file = tmp_path / "cache_off.json"
    with LocalMockGatewayServer(provider_mode="mock", primary_delay_ms=1.0) as server:
        cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.CACHE_OFF,
            target_host=server.url,
            seed=42,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.15,
            duration_s=0.5,
            provider_mode="mock",
            target_type="local_mock_harness",
        )
        report = _run_headless_cli(cfg, report_file)

    assert report.simulated is True
    assert report.target_type == "local_mock_harness"
    assert report.measured_requests > 0
    assert report.error_count == 0
    assert report.cache_hit_rate == 0.0
    assert report.cache_outcomes["BYPASS"] == report.measured_requests
    assert (
        report.p50_ms is not None
        and report.p95_ms is not None
        and report.p99_ms is not None
    )
    assert report.rps > 0.0

    saved = json.loads(report_file.read_text(encoding="utf-8"))
    assert saved["simulated"] is True
    assert saved["scenario"] == "cache_off"
    assert saved["config"]["api_keys"] == ["<redacted-key-1>"]


def test_locust_smoke_l1_exact_and_l2_semantic_scenarios(tmp_path: Path) -> None:
    with LocalMockGatewayServer(provider_mode="mock", primary_delay_ms=1.0) as server:
        l1_cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.L1_EXACT,
            target_host=server.url,
            seed=101,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.2,
            duration_s=0.6,
            provider_mode="mock",
            target_type="local_mock_harness",
        )
        l1_report = _run_headless_cli(l1_cfg, tmp_path / "l1.json")
        assert l1_report.measured_requests > 0
        assert l1_report.cache_outcomes["HIT-L1"] > 0
        assert l1_report.l1_hit_rate > 0.0
        assert l1_report.error_count == 0

        l2_cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.L2_SEMANTIC,
            target_host=server.url,
            seed=202,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.25,
            duration_s=0.6,
            provider_mode="mock",
            target_type="local_mock_harness",
        )
        l2_report = _run_headless_cli(l2_cfg, tmp_path / "l2.json")
        assert l2_report.measured_requests > 0
        assert (
            l2_report.cache_outcomes["HIT-L2"] + l2_report.cache_outcomes["HIT-L1"]
        ) > 0
        assert l2_report.negative_case_count > 0
        assert l2_report.false_hit_count == 0


def test_locust_smoke_chaos_fallback_and_concurrent_rate_limit(tmp_path: Path) -> None:
    with LocalMockGatewayServer(
        provider_mode="chaos",
        primary_delay_ms=1.0,
        fallback_delay_ms=2.0,
    ) as chaos_server:
        chaos_cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.CHAOS_FALLBACK,
            target_host=chaos_server.url,
            seed=303,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.1,
            duration_s=0.5,
            provider_mode="chaos",
            target_type="local_mock_harness",
        )
        chaos_report = _run_headless_cli(chaos_cfg, tmp_path / "chaos.json")
        assert chaos_report.measured_requests > 0
        assert chaos_report.error_count == 0
        assert chaos_report.p95_ms is not None

    with LocalMockGatewayServer(
        provider_mode="mock",
        primary_delay_ms=1.0,
        rate_limit_quota=3,
    ) as rl_server:
        rl_cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.CONCURRENT_RATE_LIMIT,
            target_host=rl_server.url,
            seed=404,
            users=3,
            spawn_rate=3.0,
            warmup_s=0.0,
            duration_s=0.5,
            provider_mode="mock",
            target_type="local_mock_harness",
        )
        rl_report = _run_headless_cli(rl_cfg, tmp_path / "rate_limit.json")
        assert rl_report.measured_requests > 3
        assert rl_report.rate_limited_count > 0
        assert rl_report.error_rate > 0.0
