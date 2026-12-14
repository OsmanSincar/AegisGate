import pytest

from scripts.benchmark import (
    BenchmarkConfig,
    BenchmarkMetricsCollector,
    BenchmarkSample,
    BenchmarkScenario,
    LiveEndpointBlockedError,
    WorkloadGenerator,
    format_markdown_summary,
    validate_benchmark_safety,
)


@pytest.mark.parametrize(
    "bad_host",
    [
        "https://generativelanguage.googleapis.com",
        "https://api.groq.com/openai/v1",
        "https://api.openai.com",
        "http://example.com:8000",
        "http://10.0.0.10:8000",
        "https://127.0.0.1:8000",
        "http://user:pass@127.0.0.1:8000",
        "",
    ],
)
def test_safety_blocks_non_local_and_invalid_targets(bad_host: str) -> None:
    with pytest.raises(LiveEndpointBlockedError):
        validate_benchmark_safety(target_host=bad_host, provider_mode="mock", env={})


@pytest.mark.parametrize(
    "env_override",
    [
        {"GEMINI_API_KEY": "AIzaSyFAKEKEY123456"},
        {"GROQ_API_KEY": "gsk_FAKEKEY123456"},
        {"OPENAI_API_KEY": "sk-FAKEKEY123456"},
        {"AEGISGATE_RUN_LIVE_TESTS": "1"},
        {"AEGISGATE_LIVE_PROVIDERS": "true"},
        {"AEGISGATE_PROVIDER_MODE": "live"},
    ],
)
def test_safety_fails_closed_when_live_providers_configured(
    env_override: dict[str, str],
) -> None:
    with pytest.raises(LiveEndpointBlockedError):
        validate_benchmark_safety(
            target_host="http://127.0.0.1:8000",
            provider_mode="mock",
            env=env_override,
        )


def test_safety_rejects_live_provider_mode_argument() -> None:
    with pytest.raises(LiveEndpointBlockedError):
        validate_benchmark_safety(
            target_host="http://127.0.0.1:8000",
            provider_mode="live",
            env={},
        )


@pytest.mark.parametrize("scenario", list(BenchmarkScenario))
def test_workload_generator_is_deterministic_for_fixed_seed(
    scenario: BenchmarkScenario,
) -> None:
    cfg = BenchmarkConfig(
        scenario=scenario,
        target_host="http://127.0.0.1:8000",
        seed=12345,
        api_keys=("ag_test_key_alpha_000000000000000000000000000",),
    )
    gen_a = WorkloadGenerator(cfg, worker_index=1)
    gen_b = WorkloadGenerator(cfg, worker_index=1)
    seq_a = [gen_a.next_request() for _ in range(15)]
    seq_b = [gen_b.next_request() for _ in range(15)]
    assert seq_a == seq_b


def test_report_metrics_and_secret_redaction() -> None:
    secret_key = "ag_SUPER_SECRET_BENCH_KEY_9999999999999999999"
    cfg = BenchmarkConfig(
        scenario=BenchmarkScenario.L2_SEMANTIC,
        target_host="http://127.0.0.1:8000",
        seed=7,
        api_keys=(secret_key,),
        target_type="local_mock_harness",
    )
    collector = BenchmarkMetricsCollector()
    collector.add(
        BenchmarkSample(
            label="warmup",
            status_code=200,
            latency_ms=999.0,
            cache_outcome="MISS",
            provider="mock",
            is_error=False,
            is_warmup=True,
        )
    )
    samples = [
        BenchmarkSample("hit_l1", 200, 10.0, "HIT-L1", None, False, False),
        BenchmarkSample("hit_l2", 200, 20.0, "HIT-L2", None, False, False),
        BenchmarkSample("miss", 200, 50.0, "MISS", "mock", False, False),
        BenchmarkSample(
            "neg_miss", 200, 40.0, "BYPASS", "mock", False, False, True, False
        ),
        BenchmarkSample("rate_429", 429, 5.0, "BYPASS", None, True, False),
    ]
    for sample in samples:
        collector.add(sample)

    report = collector.build_report(config=cfg, measured_duration_s=2.0)
    assert report.simulated is True
    assert report.warmup_requests == 1
    assert report.measured_requests == 5
    assert report.p50_ms == 20.0
    assert report.p95_ms == 50.0
    assert report.p99_ms == 50.0
    assert report.rps == 2.5
    assert report.error_count == 1
    assert report.error_rate == pytest.approx(0.2)
    assert report.rate_limited_count == 1
    assert report.cache_hit_rate == pytest.approx(0.4)
    assert report.l1_hit_rate == pytest.approx(0.2)
    assert report.l2_hit_rate == pytest.approx(0.2)
    assert report.upstream_call_count == 2
    assert report.negative_case_count == 1
    assert report.false_hit_count == 0

    dumped = report.model_dump_json()
    assert secret_key not in dumped
    assert "<redacted-key-1>" in dumped

    md = format_markdown_summary(report)
    assert "simulated=True" in md
    assert secret_key not in md
