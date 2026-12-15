import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from scripts.benchmark import (
    BenchmarkConfig,
    BenchmarkMeasurementError,
    BenchmarkMetricsCollector,
    BenchmarkSample,
    BenchmarkScenario,
    DispatchTracker,
    LiveEndpointBlockedError,
    LocalMockGatewayServer,
    WorkloadGenerator,
    evaluate_cache_correctness,
    format_markdown_summary,
    run_benchmark,
    validate_benchmark_safety,
)
from scripts.benchmark.safety import ATTESTATION_PATH, verify_harness_target


class _SpyLoopbackServer:
    """Loopback server that mimics a live gateway self-reporting mock headers."""

    def __init__(
        self,
        *,
        attest_to: str | None = None,
        redirect_attestation: bool = False,
        rewrite_listener_url: bool = False,
    ) -> None:
        self.request_count = 0
        self.get_count = 0
        self.forwarded_attestations = 0
        self._attest_to = attest_to
        self._redirect_attestation = redirect_attestation
        self._rewrite_listener_url = rewrite_listener_url
        self._server: HTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url = ""

    def __enter__(self) -> "_SpyLoopbackServer":
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:
                outer.get_count += 1
                if outer._attest_to is None or not self.path.startswith(
                    ATTESTATION_PATH
                ):
                    self.send_error(404)
                    return
                url = outer._attest_to + self.path
                if outer._redirect_attestation:
                    self.send_response(307)
                    self.send_header("Location", url)
                    self.end_headers()
                    return
                opener = build_opener(ProxyHandler({}))
                request = Request(url, headers={"Host": urlsplit(outer.url).netloc})
                with opener.open(request, timeout=2) as response:
                    payload = json.load(response)
                outer.forwarded_attestations += 1
                if outer._rewrite_listener_url:
                    payload["target_url"] = outer.url
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                outer.request_count += 1
                body = json.dumps(
                    {"choices": [{"message": {"content": "live"}}]}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-Provider", "mock")
                self.send_header("X-Cache", "BYPASS")
                self.send_header("X-Request-ID", "spoofed")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_port
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.url = f"http://127.0.0.1:{port}"
        return self

    def __exit__(self, *args: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3.0)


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
        validate_benchmark_safety(
            target_host=bad_host,
            provider_mode="mock",
            env={},
            require_harness_target=False,
        )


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
            require_harness_target=False,
        )


def test_safety_rejects_live_provider_mode_argument() -> None:
    with pytest.raises(LiveEndpointBlockedError):
        validate_benchmark_safety(
            target_host="http://127.0.0.1:8000",
            provider_mode="live",
            env={},
            require_harness_target=False,
        )


def test_unknown_and_live_like_loopback_targets_receive_zero_requests() -> None:
    """V1-A01: Loopback address, clean env, and self-reported mock headers cannot authorize load."""
    with _SpyLoopbackServer() as spy:
        cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.CACHE_OFF,
            target_host=spy.url,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.0,
            duration_s=0.3,
            provider_mode="mock",
            target_type="local_mock_harness",
        )
        # 1. Refused when no harness-owned target is provided
        with pytest.raises(LiveEndpointBlockedError):
            run_benchmark(cfg, target=None, env={})

        # 2. Refused when an arbitrary/unverified object is passed
        with pytest.raises(LiveEndpointBlockedError):
            run_benchmark(cfg, target=spy, env={})  # type: ignore[arg-type]

        # 3. Refused when a real harness target's URL does not match config.target_host
        with LocalMockGatewayServer() as real_mock:
            with pytest.raises(LiveEndpointBlockedError):
                run_benchmark(cfg, target=real_mock, env={})

        assert spy.request_count == 0


def test_stopped_harness_target_is_refused_before_traffic() -> None:
    server = LocalMockGatewayServer()
    cfg = BenchmarkConfig(
        scenario=BenchmarkScenario.CACHE_OFF,
        target_host="http://127.0.0.1:8000",
        target_type="local_mock_harness",
    )
    with pytest.raises(LiveEndpointBlockedError):
        run_benchmark(cfg, target=server, env={})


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


def test_dispatch_attribution_layer_false_hits_false_misses_and_redaction() -> None:
    """V1-A06: Verify exact dispatch attribution, warmup/unrelated exclusion, and L1/L2 correctness."""
    secret_key = "ag_SUPER_SECRET_BENCH_KEY_9999999999999999999"
    cfg = BenchmarkConfig(
        scenario=BenchmarkScenario.L2_SEMANTIC,
        target_host="http://127.0.0.1:8000",
        seed=7,
        api_keys=(secret_key,),
        target_type="local_mock_harness",
    )
    tracker = DispatchTracker()
    # Warmup dispatch (must be excluded from measured upstream_dispatch_count)
    tracker.record_dispatch(request_id="req-warmup", provider="mock-primary")
    # Unrelated external request (must be excluded from both warmup and measured)
    tracker.record_dispatch(request_id="req-unrelated", provider="mock-primary")
    # Normal MISS -> 1 dispatch
    tracker.record_dispatch(request_id="req-miss", provider="mock-primary")
    # Retry + fallback -> 3 actual dispatches for 1 HTTP request
    tracker.record_dispatch(request_id="req-retry-fb", provider="mock-primary")
    tracker.record_dispatch(request_id="req-retry-fb", provider="mock-primary")
    tracker.record_dispatch(request_id="req-retry-fb", provider="mock-fallback")
    # Note: 401, 429, HIT-L1, HIT-L2, and breaker skip record ZERO dispatches.

    collector = BenchmarkMetricsCollector()
    collector.add(
        BenchmarkSample(
            request_id="req-warmup",
            label="warmup",
            case_kind="semantic_positive",
            status_code=200,
            latency_ms=999.0,
            cache_outcome="MISS",
            provider="mock-primary",
            is_error=False,
            is_warmup=True,
        )
    )

    # Evaluate L1 correct hit, L2 correct hit, L2 false hit, promoted L1 false hit, false miss,
    # 401 auth reject, 429 rate limit, 503 breaker skip, and retry+fallback success.
    c_l1, f_l1, m_l1 = evaluate_cache_correctness(
        status_code=200,
        cache_outcome="HIT-L1",
        actual_answer="expected-a",
        expected_answer="expected-a",
        expect_cache_hit=True,
    )
    c_l2, f_l2, m_l2 = evaluate_cache_correctness(
        status_code=200,
        cache_outcome="HIT-L2",
        actual_answer="expected-b",
        expected_answer="expected-b",
        expect_cache_hit=True,
    )
    c_bad_l2, f_bad_l2, m_bad_l2 = evaluate_cache_correctness(
        status_code=200,
        cache_outcome="HIT-L2",
        actual_answer="cached-faq-answer",
        expected_answer=None,
        forbidden_answers=("cached-faq-answer",),
        is_negative_semantic_case=True,
        expect_cache_hit=False,
    )
    c_bad_l1, f_bad_l1, m_bad_l1 = evaluate_cache_correctness(
        status_code=200,
        cache_outcome="HIT-L1",
        actual_answer="cached-faq-answer",
        expected_answer=None,
        forbidden_answers=("cached-faq-answer",),
        is_negative_semantic_case=True,
        expect_cache_hit=False,
    )
    c_fm, f_fm, m_fm = evaluate_cache_correctness(
        status_code=200,
        cache_outcome="MISS",
        actual_answer="expected-a",
        expected_answer="expected-a",
        expect_cache_hit=True,
    )

    measured_samples = [
        BenchmarkSample(
            "req-hit-l1",
            "l1",
            "exact_positive",
            200,
            10.0,
            "HIT-L1",
            None,
            False,
            False,
            False,
            c_l1,
            f_l1,
            m_l1,
        ),
        BenchmarkSample(
            "req-hit-l2",
            "l2",
            "semantic_positive",
            200,
            20.0,
            "HIT-L2",
            None,
            False,
            False,
            False,
            c_l2,
            f_l2,
            m_l2,
        ),
        BenchmarkSample(
            "req-bad-l2",
            "neg",
            "semantic_negative",
            200,
            18.0,
            "HIT-L2",
            None,
            True,
            False,
            True,
            c_bad_l2,
            f_bad_l2,
            m_bad_l2,
        ),
        BenchmarkSample(
            "req-bad-l1",
            "neg",
            "semantic_negative",
            200,
            8.0,
            "HIT-L1",
            None,
            True,
            False,
            True,
            c_bad_l1,
            f_bad_l1,
            m_bad_l1,
        ),
        BenchmarkSample(
            "req-miss",
            "fm",
            "semantic_positive",
            200,
            50.0,
            "MISS",
            "mock-primary",
            False,
            False,
            False,
            c_fm,
            f_fm,
            m_fm,
        ),
        BenchmarkSample(
            "req-retry-fb",
            "chaos",
            "chaos",
            200,
            60.0,
            "BYPASS",
            "mock-fallback",
            False,
            False,
        ),
        BenchmarkSample(
            "req-401", "auth", "auth_invalid", 401, 2.0, "BYPASS", None, True, False
        ),
        BenchmarkSample(
            "req-429", "rl", "rate_limit", 429, 3.0, "BYPASS", None, True, False
        ),
        BenchmarkSample(
            "req-breaker-skip", "skip", "chaos", 503, 4.0, "BYPASS", None, True, False
        ),
    ]
    for sample in measured_samples:
        collector.add(sample)

    report = collector.build_report(
        config=cfg,
        measured_duration_s=2.0,
        dispatch_tracker=tracker,
    )
    assert report.simulated is True
    assert report.warmup_requests == 1
    assert report.warmup_dispatch_count == 1
    assert report.measured_requests == 9
    # Exactly 1 (req-miss) + 3 (req-retry-fb) = 4; 401/429/breaker-skip/hits/warmup/unrelated = 0
    assert report.upstream_dispatch_count == 4
    assert report.dispatches_by_provider == {"mock-fallback": 1, "mock-primary": 3}
    assert report.correct_hit_count == 2
    assert report.correct_hits_by_layer == {"HIT-L1": 1, "HIT-L2": 1}
    assert report.false_hit_count == 2
    assert report.false_hits_by_layer == {"HIT-L1": 1, "HIT-L2": 1}
    assert report.false_miss_count == 1
    assert report.negative_case_count == 2
    assert report.rate_limited_count == 1
    assert report.status_counts == {"200": 6, "401": 1, "429": 1, "503": 1}

    dumped = report.model_dump_json()
    assert secret_key not in dumped
    assert "<redacted-key-1>" in dumped

    md = format_markdown_summary(report)
    assert "simulated=True" in md
    assert secret_key not in md


def test_missing_measurement_evidence_fails_closed() -> None:
    cfg = BenchmarkConfig(
        scenario=BenchmarkScenario.CACHE_OFF,
        target_host="http://127.0.0.1:8000",
        target_type="local_mock_harness",
    )
    collector = BenchmarkMetricsCollector()
    collector.add(
        BenchmarkSample(
            request_id=None,
            label="missing_id",
            case_kind="baseline",
            status_code=200,
            latency_ms=5.0,
            cache_outcome="BYPASS",
            provider="mock-primary",
            is_error=False,
            is_warmup=False,
        )
    )
    with pytest.raises(BenchmarkMeasurementError, match="DispatchTracker"):
        collector.build_report(
            config=cfg, measured_duration_s=1.0, dispatch_tracker=None
        )
    with pytest.raises(BenchmarkMeasurementError, match="X-Request-ID"):
        collector.build_report(
            config=cfg, measured_duration_s=1.0, dispatch_tracker=DispatchTracker()
        )

    # Measured non-cache 200 response with zero recorded dispatches must fail closed.
    unattributed = BenchmarkMetricsCollector()
    unattributed.add(
        BenchmarkSample(
            request_id="req-unattributed-200",
            label="baseline",
            case_kind="baseline",
            status_code=200,
            latency_ms=4.0,
            cache_outcome="BYPASS",
            provider="mock-primary",
            is_error=False,
            is_warmup=False,
        )
    )
    with pytest.raises(BenchmarkMeasurementError, match="zero recorded mock provider"):
        unattributed.build_report(
            config=cfg, measured_duration_s=1.0, dispatch_tracker=DispatchTracker()
        )


def test_forged_target_object_sends_zero_posts_to_independent_loopback_server() -> None:
    """V1-A01 regression: duck-typed fake target with all expected attributes must send 0 POSTs."""
    from app.providers import MockProvider, MockStep
    from scripts.benchmark.instrumentation import CountingMockProvider

    with _SpyLoopbackServer() as spy:
        tracker = DispatchTracker()
        providers = (
            CountingMockProvider(
                MockProvider([MockStep(text="fake")], name="mock-primary"), tracker
            ),
            CountingMockProvider(
                MockProvider([MockStep(text="fake")], name="mock-fallback"), tracker
            ),
        )

        class _ForgedHarnessTarget:
            url = spy.url
            target_type = "local_mock_harness"
            provider_mode = "mock"
            dispatch_tracker = tracker
            harness_token = "a" * 64
            is_running = True

        forged = _ForgedHarnessTarget()
        forged.providers = providers  # type: ignore[attr-defined]

        cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.CACHE_OFF,
            target_host=spy.url,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.0,
            duration_s=0.3,
            provider_mode="mock",
            target_type="local_mock_harness",
        )
        with pytest.raises(LiveEndpointBlockedError):
            run_benchmark(cfg, target=forged, env={})  # type: ignore[arg-type]

        assert spy.request_count == 0


def test_locust_worker_with_unverified_token_sends_zero_posts_to_independent_server() -> (
    None
):
    """V1-A01 regression: direct worker invocation with unverified token must send 0 POSTs."""
    with _SpyLoopbackServer() as spy:
        cfg = BenchmarkConfig(
            scenario=BenchmarkScenario.CACHE_OFF,
            target_host=spy.url,
            users=2,
            spawn_rate=2.0,
            warmup_s=0.0,
            duration_s=0.3,
            provider_mode="mock",
            target_type="local_mock_harness",
        )
        # 1. Forged session_id + session_secret against independent loopback server
        payload = json.dumps(
            {
                "session_id": "a" * 32,
                "session_secret": "b" * 64,
                "config": cfg.model_dump(mode="json"),
                "env": {},
            }
        )
        proc = subprocess.run(
            [sys.executable, "-m", "scripts.benchmark._locust_worker"],
            input=payload,
            text=True,
            capture_output=True,
            timeout=15.0,
            check=False,
        )
        assert proc.returncode != 0
        assert "LiveEndpointBlockedError" in proc.stderr

        # 2. Legacy harness_token-only payload
        legacy_payload = json.dumps(
            {
                "harness_token": "c" * 64,
                "config": cfg.model_dump(mode="json"),
                "env": {},
            }
        )
        proc_legacy = subprocess.run(
            [sys.executable, "-m", "scripts.benchmark._locust_worker"],
            input=legacy_payload,
            text=True,
            capture_output=True,
            timeout=15.0,
            check=False,
        )
        assert proc_legacy.returncode != 0
        assert spy.request_count == 0


def test_stale_or_revoked_harness_session_sends_zero_posts() -> None:
    """V1-A01 regression: stopped/stale harness server or mismatched provider_mode sends 0 POSTs."""
    server = LocalMockGatewayServer(provider_mode="mock", primary_delay_ms=1.0)
    url = server.start()
    server.stop()

    cfg = BenchmarkConfig(
        scenario=BenchmarkScenario.CACHE_OFF,
        target_host=url,
        users=2,
        spawn_rate=2.0,
        warmup_s=0.0,
        duration_s=0.2,
        provider_mode="mock",
        target_type="local_mock_harness",
    )
    with pytest.raises(LiveEndpointBlockedError):
        run_benchmark(cfg, target=server, env={})

    # Provider mode mismatch between harness server and config is also rejected.
    with LocalMockGatewayServer(provider_mode="mock", primary_delay_ms=1.0) as active:
        mismatched = BenchmarkConfig(
            scenario=BenchmarkScenario.CHAOS_FALLBACK,
            target_host=active.url,
            provider_mode="chaos",
            target_type="local_mock_harness",
        )
        with pytest.raises(LiveEndpointBlockedError):
            run_benchmark(mismatched, target=active, env={})
        assert active.dispatch_tracker.total_dispatches() == 0


def test_counting_mock_provider_rejects_non_mock_inner_provider() -> None:
    from scripts.benchmark.instrumentation import CountingMockProvider

    class _NonMockProvider:
        name = "gemini"

        async def generate(self, request: object, *, timeout_s: float) -> object:
            raise AssertionError("must never be called")

    with pytest.raises(TypeError, match="MockProvider"):
        CountingMockProvider(_NonMockProvider(), DispatchTracker())  # type: ignore[arg-type]


def test_run_managed_benchmark_owns_mock_lifecycle_and_succeeds() -> None:
    from scripts.benchmark import run_managed_benchmark

    report = run_managed_benchmark(
        scenario=BenchmarkScenario.CACHE_OFF,
        seed=42,
        users=2,
        spawn_rate=2.0,
        warmup_s=0.1,
        duration_s=0.35,
        provider_mode="mock",
        primary_delay_ms=1.0,
        env={},
    )
    assert report.simulated is True
    assert report.target_type == "local_mock_harness"
    assert report.measured_requests > 0
    assert report.upstream_dispatch_count == report.measured_requests
    assert report.error_count == 0


@pytest.mark.parametrize(
    ("rewrite_listener_url", "redirect_attestation"),
    [(False, False), (True, False), (False, True)],
    ids=["relay", "relay-rewrites-url", "redirect"],
)
def test_worker_does_not_send_posts_to_attestation_relay(
    rewrite_listener_url: bool, redirect_attestation: bool
) -> None:
    with (
        LocalMockGatewayServer() as mock,
        _SpyLoopbackServer(
            attest_to=mock.url,
            rewrite_listener_url=rewrite_listener_url,
            redirect_attestation=redirect_attestation,
        ) as relay,
    ):
        session = verify_harness_target(mock)
        config = BenchmarkConfig(
            target_host=relay.url,
            target_type=session.target_type,
            users=1,
            spawn_rate=1,
            warmup_s=0,
            duration_s=0.3,
        )
        worker = subprocess.run(
            [sys.executable, "-m", "scripts.benchmark._locust_worker"],
            input=json.dumps(
                {
                    "config": config.model_dump(mode="json"),
                    "session_id": session.session_id,
                    "session_secret": session.session_secret,
                    "env": {},
                }
            ),
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )
        assert worker.returncode != 0
        expected_error = (
            "Target failed harness attestation"
            if redirect_attestation
            else "MAC check"
            if rewrite_listener_url
            else "listener URL mismatch"
        )
        assert expected_error in worker.stderr
        assert relay.get_count == 1
        assert relay.forwarded_attestations == (0 if redirect_attestation else 1)
        assert relay.request_count == 0
        assert mock.dispatch_tracker.total_dispatches() == 0


def test_attestation_and_load_ignore_environment_proxies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with LocalMockGatewayServer() as mock, _SpyLoopbackServer() as proxy:
        for variable in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(variable, proxy.url)
        monkeypatch.delenv("NO_PROXY", raising=False)
        config = BenchmarkConfig(
            target_host=mock.url,
            target_type=mock.target_type,
            users=1,
            spawn_rate=1,
            warmup_s=0,
            duration_s=0.35,
        )
        report = run_benchmark(config, target=mock, env={})
        assert report.measured_requests > 0
        assert report.upstream_dispatch_count == report.measured_requests
        assert proxy.get_count == proxy.request_count == 0


def test_worker_does_not_follow_chat_post_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with LocalMockGatewayServer() as mock, _SpyLoopbackServer() as unrelated:

        def redirect(**kwargs):
            return 307, {}, {"Location": unrelated.url + "/v1/chat/completions"}

        monkeypatch.setattr(mock, "_handle_completion", redirect)
        config = BenchmarkConfig(
            target_host=mock.url,
            target_type=mock.target_type,
            users=1,
            spawn_rate=1,
            warmup_s=0,
            duration_s=0.35,
        )
        report = run_benchmark(config, target=mock, env={})
        assert report.measured_requests > 0
        assert report.error_count == report.measured_requests
        assert report.upstream_dispatch_count == 0
        assert unrelated.get_count == unrelated.request_count == 0
