import json
from pathlib import Path

import httpx
from storage.test_storage_integration import (
    isolated_storage_config as isolated_storage_config,
)

from app.providers import MockOutcome, MockStep
from app.storage import StorageConfig
from scripts.benchmark import (
    BenchmarkConfig,
    BenchmarkScenario,
    IntegratedMockGatewayServer,
    LocalMockGatewayServer,
    run_benchmark,
)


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
            duration_s=0.45,
            provider_mode="mock",
            target_type="local_mock_harness",
        )
        report = run_benchmark(cfg, target=server, env={}, output_json=report_file)

    assert report.simulated is True
    assert report.target_type == "local_mock_harness"
    assert report.measured_requests > 0
    assert report.upstream_dispatch_count == report.measured_requests
    assert report.dispatches_by_provider == {"mock-primary": report.measured_requests}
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
    assert saved["upstream_dispatch_count"] == report.measured_requests
    assert saved["config"]["api_keys"] == ["<redacted-key-1>"]


def test_locust_smoke_l1_exact_and_l2_semantic_scenarios() -> None:
    with LocalMockGatewayServer(provider_mode="mock", primary_delay_ms=1.0) as server:
        l1_cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.L1_EXACT,
            target_host=server.url,
            seed=101,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.2,
            duration_s=0.5,
            provider_mode="mock",
            target_type="local_mock_harness",
        )
        l1_report = run_benchmark(l1_cfg, target=server, env={})
        assert l1_report.measured_requests > 0
        assert l1_report.cache_outcomes["HIT-L1"] > 0
        assert (
            l1_report.correct_hits_by_layer["HIT-L1"]
            == l1_report.cache_outcomes["HIT-L1"]
        )
        assert l1_report.false_hit_count == 0
        assert l1_report.upstream_dispatch_count < l1_report.measured_requests
        assert l1_report.error_count == 0

        l2_cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.L2_SEMANTIC,
            target_host=server.url,
            seed=202,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.25,
            duration_s=0.55,
            provider_mode="mock",
            target_type="local_mock_harness",
        )
        l2_report = run_benchmark(l2_cfg, target=server, env={})
        assert l2_report.measured_requests > 0
        assert (
            l2_report.cache_outcomes["HIT-L2"] + l2_report.cache_outcomes["HIT-L1"]
        ) > 0
        assert l2_report.negative_case_count > 0
        assert l2_report.false_hit_count == 0
        assert l2_report.upstream_dispatch_count < l2_report.measured_requests


def test_locust_smoke_chaos_retry_fallback_rate_limit_and_401_zero_dispatches() -> None:
    # Chaos: every primary HTTP_500 retries once then falls back -> more dispatches than HTTP requests
    with LocalMockGatewayServer(
        provider_mode="chaos",
        primary_delay_ms=1.0,
        fallback_delay_ms=2.0,
        primary_steps=(MockStep(MockOutcome.HTTP_500),) * 1000,
        failure_threshold=1000,
    ) as chaos_server:
        chaos_cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.CHAOS_FALLBACK,
            target_host=chaos_server.url,
            seed=303,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.1,
            duration_s=0.4,
            provider_mode="chaos",
            target_type="local_mock_harness",
        )
        chaos_report = run_benchmark(chaos_cfg, target=chaos_server, env={})
        assert chaos_report.measured_requests > 0
        assert chaos_report.error_count == 0
        # 2 primary attempts + 1 fallback = 3 actual dispatches per measured request
        assert (
            chaos_report.upstream_dispatch_count == chaos_report.measured_requests * 3
        )
        assert (
            chaos_report.dispatches_by_provider["mock-primary"]
            == chaos_report.measured_requests * 2
        )
        assert (
            chaos_report.dispatches_by_provider["mock-fallback"]
            == chaos_report.measured_requests
        )

    # Rate limit: quota=3 -> at most 3 dispatches across all requests, 429s add 0 dispatches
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
            duration_s=0.4,
            provider_mode="mock",
            target_type="local_mock_harness",
        )
        rl_report = run_benchmark(rl_cfg, target=rl_server, env={})
        assert rl_report.measured_requests > 3
        assert rl_report.rate_limited_count > 0
        assert rl_report.upstream_dispatch_count == 3

    # Auth 401: invalid API key -> 0 actual upstream dispatches
    with LocalMockGatewayServer(
        provider_mode="mock",
        primary_delay_ms=1.0,
        valid_api_keys={"ag_only_valid_key_00000000000000000000000000000"},
    ) as auth_server:
        auth_cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.CACHE_OFF,
            target_host=auth_server.url,
            seed=505,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.0,
            duration_s=0.35,
            provider_mode="mock",
            api_keys=("ag_invalid_key_0000000000000000000000000000000000",),
            target_type="local_mock_harness",
        )
        auth_report = run_benchmark(auth_cfg, target=auth_server, env={})
        assert auth_report.measured_requests > 0
        assert auth_report.status_counts.get("401", 0) == auth_report.measured_requests
        assert auth_report.upstream_dispatch_count == 0


def test_false_semantic_hit_attributed_to_both_l2_and_promoted_l1() -> None:
    """V1-A06: Controlled fault proves wrong answers are caught on both L2 and promoted L1."""
    with LocalMockGatewayServer(
        provider_mode="mock",
        primary_delay_ms=1.0,
        inject_false_semantic_hit_for_negative=True,
    ) as faulty_server:
        cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.L2_SEMANTIC,
            target_host=faulty_server.url,
            seed=777,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.0,
            duration_s=0.65,
            provider_mode="mock",
            target_type="local_mock_harness",
        )
        report = run_benchmark(cfg, target=faulty_server, env={})
        assert report.negative_case_count > 0
        assert report.false_hit_count > 0
        assert report.false_hits_by_layer["HIT-L2"] >= 1
        assert report.false_hits_by_layer["HIT-L1"] >= 1


def test_integrated_mock_gateway_benchmark_binds_real_app_and_isolates_dispatches(
    isolated_storage_config: StorageConfig,
) -> None:
    """V1-A01 + V1-A06: Exercise real create_app() over HTTP with Postgres/Redis/ONNX."""
    with IntegratedMockGatewayServer(
        isolated_storage_config,
        provider_mode="mock",
        primary_delay_ms=2.0,
        requests_per_window=500,
    ) as gateway:
        # Send unrelated direct HTTP traffic before benchmark; must NOT leak into run dispatches.
        unrelated = httpx.post(
            f"{gateway.url}/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {gateway.api_key}",
                "X-Cache-Mode": "off",
            },
            json={
                "model": "chat",
                "messages": [{"role": "user", "content": "unrelated traffic"}],
                "temperature": 0.0,
                "max_tokens": 16,
                "stream": False,
            },
            timeout=10.0,
        )
        assert unrelated.status_code == 200
        assert gateway.dispatch_tracker.total_dispatches() == 1

        cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.L1_EXACT,
            target_host=gateway.url,
            seed=909,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.25,
            duration_s=0.6,
            provider_mode="mock",
            api_keys=(gateway.api_key,),
            target_type="integrated_mock_gateway",
        )
        report = run_benchmark(cfg, target=gateway, env={})
        assert report.simulated is True
        assert report.target_type == "integrated_mock_gateway"
        assert report.measured_requests > 0
        assert report.error_count == 0
        assert report.cache_outcomes["HIT-L1"] > 0
        assert report.correct_hits_by_layer["HIT-L1"] == report.cache_outcomes["HIT-L1"]
        assert report.false_hit_count == 0
        # Measured dispatches exclude both warmup dispatches and the unrelated request
        assert report.upstream_dispatch_count < report.measured_requests
        assert (
            report.upstream_dispatch_count + report.warmup_dispatch_count + 1
            == gateway.dispatch_tracker.total_dispatches()
        )
