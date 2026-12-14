"""Locust user definition for AegisGate local benchmark scenarios.

Refuses startup if any live provider key or non-local host is configured.
"""

import json
import os
import threading
import time
from typing import Any

from locust import HttpUser, between, events, task
from locust.env import Environment

from scripts.benchmark.config import BenchmarkConfig, BenchmarkScenario
from scripts.benchmark.report import BenchmarkMetricsCollector, BenchmarkSample
from scripts.benchmark.safety import validate_benchmark_safety
from scripts.benchmark.workloads import WorkloadGenerator

_WORKER_LOCK = threading.Lock()
_WORKER_SEQ = 0


def _next_worker_index() -> int:
    global _WORKER_SEQ
    with _WORKER_LOCK:
        _WORKER_SEQ += 1
        return _WORKER_SEQ


def _load_config_from_env(host: str | None) -> BenchmarkConfig:
    raw = os.environ.get("AEGISGATE_BENCHMARK_CONFIG_JSON", "").strip()
    if raw:
        data = json.loads(raw)
        if host:
            data["target_host"] = host
        return BenchmarkConfig.model_validate(data)
    scenario_raw = os.environ.get("AEGISGATE_BENCHMARK_SCENARIO", "cache_off").strip()
    provider_mode = os.environ.get("AEGISGATE_BENCHMARK_PROVIDER_MODE", "mock").strip()
    return BenchmarkConfig(
        scenario=BenchmarkScenario(scenario_raw),
        target_host=host or "http://127.0.0.1:8000",
        provider_mode="chaos" if provider_mode == "chaos" else "mock",
    )


@events.init.add_listener
def _enforce_local_mock_only(environment: Environment, **_kwargs: Any) -> None:
    """Fail closed before Locust spawns any users if live endpoints/keys are detected."""
    config: BenchmarkConfig | None = getattr(environment, "aegis_config", None)
    if config is None:
        config = _load_config_from_env(environment.host)
        environment.aegis_config = config  # type: ignore[attr-defined]
    validate_benchmark_safety(
        target_host=config.target_host,
        provider_mode=config.provider_mode,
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
            timeout=12.0,
        ) as response:
            elapsed_ms = (time.monotonic() - start) * 1000.0
            status = int(response.status_code)
            cache_header = response.headers.get("X-Cache", "BYPASS").upper()
            provider_header = response.headers.get("X-Provider")
            is_false_hit = req.is_negative_semantic_case and cache_header == "HIT-L2"

            # In rate-limit and chaos scenarios, expected 429/503 responses are recorded
            # honestly in our collector and counted in error/rate-limit metrics.
            if status == 200 and not is_false_hit:
                response.success()
            else:
                reason = "false_semantic_hit" if is_false_hit else f"http_{status}"
                response.failure(reason)

            self._collector.add(
                BenchmarkSample(
                    label=req.label,
                    status_code=status,
                    latency_ms=elapsed_ms,
                    cache_outcome=cache_header,
                    provider=provider_header,
                    is_error=status >= 400 or is_false_hit,
                    is_warmup=is_warmup,
                    is_negative_semantic_case=req.is_negative_semantic_case,
                    is_false_hit=is_false_hit,
                )
            )
