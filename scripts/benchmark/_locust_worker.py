"""Internal isolated Locust worker subprocess invoked by scripts.benchmark.runner.

Running Locust in a short-lived worker process keeps gevent.monkey.patch_all()
strictly isolated from the parent harness process (uvicorn / psycopg / asyncio / pytest).
Before spawning any Locust users or sending any POST traffic, the worker performs a
cryptographic HMAC challenge-response attestation against the target server.
"""

import json
import sys
import time
from dataclasses import asdict

import gevent
from locust.env import Environment

from scripts.benchmark.config import BenchmarkConfig
from scripts.benchmark.locustfile import AegisGateBenchmarkUser
from scripts.benchmark.report import BenchmarkMetricsCollector
from scripts.benchmark.safety import (
    LiveEndpointBlockedError,
    validate_benchmark_safety,
    verify_target_attestation,
)


def main() -> int:
    raw = sys.stdin.read()
    if not raw.strip():
        raise LiveEndpointBlockedError(
            "Worker requires harness session credentials on stdin"
        )
    payload = json.loads(raw)
    session_id = payload.get("session_id", "")
    session_secret = payload.get("session_secret", "")
    if (
        not isinstance(session_id, str)
        or len(session_id) < 32
        or not isinstance(session_secret, str)
        or len(session_secret) < 64
    ):
        raise LiveEndpointBlockedError(
            "Worker refused startup: missing harness session attestation credentials"
        )

    config = BenchmarkConfig.model_validate(payload["config"])
    normalized_host = validate_benchmark_safety(
        target_host=config.target_host,
        provider_mode=config.provider_mode,
        env=payload.get("env", {}),
        require_harness_target=False,
    )

    # Cryptographically prove the listening loopback server owns this active mock
    # harness session BEFORE spawning any Locust users or sending any POST traffic.
    attested_host = verify_target_attestation(
        target_host=normalized_host,
        session_id=session_id,
        session_secret=session_secret,
        expected_target_type=config.target_type,
        expected_provider_mode=config.provider_mode,
    )

    collector = BenchmarkMetricsCollector()
    environment = Environment(
        user_classes=[AegisGateBenchmarkUser],
        host=attested_host,
    )
    environment.aegis_config = config  # type: ignore[attr-defined]
    environment.aegis_collector = collector  # type: ignore[attr-defined]
    environment.aegis_worker_authorized = True  # type: ignore[attr-defined]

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
    result = {
        "measured_duration_s": actual_measured_s,
        "samples": [asdict(s) for s in collector.snapshot()],
    }
    sys.stdout.write(json.dumps(result))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
