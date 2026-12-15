"""Locust user definition for AegisGate local benchmark scenarios.

Fails closed before spawning any users unless an isolated, harness-owned mock
target has been verified and attached. Arbitrary URLs, clean caller env, or
self-reported response headers alone can never authorize benchmark traffic.
"""

import threading
import time
from typing import Any

from locust import HttpUser, between, events, task
from locust.env import Environment

from scripts.benchmark.config import BenchmarkConfig
from scripts.benchmark.report import (
    BenchmarkMetricsCollector,
    BenchmarkSample,
    evaluate_cache_correctness,
)
from scripts.benchmark.safety import (
    LiveEndpointBlockedError,
    validate_benchmark_safety,
)
from scripts.benchmark.workloads import WorkloadGenerator

_WORKER_LOCK = threading.Lock()
_WORKER_SEQ = 0


def _next_worker_index() -> int:
    global _WORKER_SEQ
    with _WORKER_LOCK:
        _WORKER_SEQ += 1
        return _WORKER_SEQ


def _extract_answer_text(response: Any) -> str | None:
    try:
        data = response.json()
        choices = data.get("choices")
        if isinstance(choices, list) and choices:
            message = choices[0].get("message")
            if isinstance(message, dict) and isinstance(message.get("content"), str):
                return str(message["content"])
    except Exception:
        return None
    return None


@events.init.add_listener
def _enforce_harness_owned_mock_only(environment: Environment, **_kwargs: Any) -> None:
    """Fail closed before Locust spawns any users if no verified harness target is bound."""
    config: BenchmarkConfig | None = getattr(environment, "aegis_config", None)
    if config is None:
        raise LiveEndpointBlockedError(
            "Refusing standalone Locust run against arbitrary host: launch via scripts.benchmark.runner with a verified harness-owned mock target"
        )
    authorized_worker = bool(getattr(environment, "aegis_worker_authorized", False))
    target = getattr(environment, "aegis_target", None)
    validate_benchmark_safety(
        target_host=config.target_host,
        provider_mode=config.provider_mode,
        target=target,
        require_harness_target=not authorized_worker,
    )
    if not hasattr(environment, "aegis_collector"):
        environment.aegis_collector = BenchmarkMetricsCollector()  # type: ignore[attr-defined]
    if not hasattr(environment, "aegis_measure_start"):
        environment.aegis_measure_start = time.monotonic() + config.warmup_s  # type: ignore[attr-defined]


class AegisGateBenchmarkUser(HttpUser):
    """Locust HTTP user driving deterministic AegisGate benchmark workloads."""

    wait_time = between(0.005, 0.015)

    def on_start(self) -> None:
        config: BenchmarkConfig = getattr(self.environment, "aegis_config")
        self._config = config
        # Do not let process proxy variables change the verified destination.
        self.client.trust_env = False
        self._collector: BenchmarkMetricsCollector = getattr(
            self.environment, "aegis_collector"
        )
        self._measure_start: float = getattr(self.environment, "aegis_measure_start")
        self._generator = WorkloadGenerator(config, worker_index=_next_worker_index())

    @task
    def send_chat_completion(self) -> None:
        req = self._generator.next_request()
        start = time.monotonic()
        is_warmup = start < self._measure_start

        with self.client.post(
            "/v1/chat/completions",
            json=req.payload,
            headers=req.headers,
            name=f"/v1/chat/completions [{req.label}]",
            catch_response=True,
            allow_redirects=False,
            timeout=12.0,
        ) as response:
            elapsed_ms = (time.monotonic() - start) * 1000.0
            status = int(response.status_code)
            request_id = response.headers.get("X-Request-ID")
            cache_header = response.headers.get("X-Cache", "BYPASS").upper()
            provider_header = response.headers.get("X-Provider")
            actual_answer = _extract_answer_text(response) if status == 200 else None

            is_correct_hit, is_false_hit, is_false_miss = evaluate_cache_correctness(
                status_code=status,
                cache_outcome=cache_header,
                actual_answer=actual_answer,
                expected_answer=req.expected_answer,
                forbidden_answers=req.forbidden_answers,
                is_negative_semantic_case=req.is_negative_semantic_case,
                expect_cache_hit=req.expect_cache_hit,
            )

            if status == 200 and not is_false_hit:
                response.success()
            else:
                reason = (
                    f"false_cache_hit:{cache_header}"
                    if is_false_hit
                    else f"http_{status}"
                )
                response.failure(reason)

            self._collector.add(
                BenchmarkSample(
                    request_id=request_id,
                    label=req.label,
                    case_kind=req.case_kind,
                    status_code=status,
                    latency_ms=elapsed_ms,
                    cache_outcome=cache_header,
                    provider=provider_header,
                    is_error=status != 200 or is_false_hit,
                    is_warmup=is_warmup,
                    is_negative_semantic_case=req.is_negative_semantic_case,
                    is_correct_hit=is_correct_hit,
                    is_false_hit=is_false_hit,
                    is_false_miss=is_false_miss,
                )
            )
