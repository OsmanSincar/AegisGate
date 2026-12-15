# TASK-015 — Benchmark Safety & Accuracy
Status: DONE | Preferred agent: Codex | Dependencies: 010,012,013

## Scope
Resolve V1-A01 and V1-A06 in [the audit](../docs/AUDIT_V1.md). Exercise the integrated gateway over HTTP with deterministic Mock/Chaos providers. Keep benchmark work isolated from production runtime and TASK-016.

## Allowed writes
`scripts/benchmark/`, `tests/benchmark/`, and this task card only. Use the existing `create_app(..., providers=...)` injection point and benchmark-owned instrumentation. Read gateway and reporting contracts as needed. Changes outside this list require owner approval.

## Acceptance
- Start measured workloads only against an isolated, harness-controlled target instantiated with known mock providers. Refuse arbitrary URL targets and unverified targets before warmup or measured traffic. A loopback address, caller environment, or self-reported response header alone cannot authorize load. Keep integration and smoke results separately labeled and `simulated=true`.
- Count dispatches at actual mock provider entry, including each retry and fallback invocation. Attribute them to the right run and exclude warmup and unrelated traffic. Report zero for auth/rate-limit rejection, cache hits and breaker skips without dispatch. Treat missing measurement evidence as an invalid run.
- Use deterministic expected answers to distinguish correct hits, false hits and false misses. Attribute wrong answers to the layer that served them, including L1 after L2 promotion. Retain raw counts by layer and workload case without emitting credentials or arbitrary prompt text.

## Regression tests
- Prove unknown and live-like loopback targets receive no workload requests. Verify successful runs remain bound to the harness-owned mock gateway even with differently configured env/targets.
- Verify counts for MISS, HIT-L1, HIT-L2, 401, 429, breaker skip, retry plus fallback, and warmup isolation. Use controlled negative cases to exercise both direct L2 error and L1 promotion, with positive and false-miss controls.
- Run `uv run --locked --offline pytest -q tests/benchmark`, Ruff lint/format on the changed Python files and `uv lock --check --offline`. Record exact commands, exit codes, counts and any blockers. Use REVIEW on acceptance. Owner marks DONE after merge.

## Handoff
- Agent — Antigravity
- Branch — `task/015-benchmark-hardening` (branched from `main` at `15605d8`)
- Progress — Resolved `V1-A01` and `V1-A06` strictly within `scripts/benchmark/` and `tests/benchmark/` without touching `app/`, `docs/results/`, `pyproject.toml`, or `uv.lock`:
  - Added `scripts/benchmark/instrumentation.py` (`DispatchTracker`, `CountingMockProvider`, `BenchmarkMeasurementError`) counting every actual dispatch at provider entry keyed by `X-Request-ID`, attributing measured vs warmup dispatches exclusively to the run and excluding unrelated traffic.
  - Hardened `scripts/benchmark/safety.py`, `locustfile.py`, `_locust_worker.py`, and `runner.py` with `HarnessTargetProtocol` / `verify_harness_target`: `run_benchmark` refuses arbitrary URLs, unverified targets, stopped targets, or live-configured env before any warmup or measured traffic. Smoke (`local_mock_harness`) and integrated (`integrated_mock_gateway`) targets are separately labeled with `simulated=true`.
  - Added `scripts/benchmark/integrated_gateway.py` (`IntegratedMockGatewayServer`) instantiating real `app.main.create_app(..., providers=(CountingMockProvider(...), CountingMockProvider(...)))` over loopback HTTP with PostgreSQL/pgvector, Redis, and CPU ONNX.
  - Updated `scripts/benchmark/workloads.py` and `report.py` with deterministic expected/forbidden answers and `evaluate_cache_correctness`, attributing `correct_hits_by_layer`, `false_hits_by_layer` (both direct `HIT-L2` and promoted `HIT-L1`), `false_miss_count`, and `case_counts` while failing closed on missing `DispatchTracker` or `X-Request-ID`.
- Changed files — `scripts/benchmark/__init__.py`, `scripts/benchmark/_locust_worker.py`, `scripts/benchmark/config.py`, `scripts/benchmark/instrumentation.py`, `scripts/benchmark/integrated_gateway.py`, `scripts/benchmark/local_mock_server.py`, `scripts/benchmark/locustfile.py`, `scripts/benchmark/report.py`, `scripts/benchmark/runner.py`, `scripts/benchmark/safety.py`, `scripts/benchmark/workloads.py`, `tests/benchmark/test_benchmark_safety_and_workloads.py`, `tests/benchmark/test_benchmark_smoke.py`, `tasks/TASK-015.md`.
- `uv run --locked --offline python -m pytest -q tests/benchmark` (with `AEGISGATE_TEST_MODEL_DIR`) — exit 0, `30 passed in 45.96s` (`skipped=0`).
- `scripts/ci_check.ps1 -PythonVersion 3.12 -UvPath <uv.exe> -Offline` (with `AEGISGATE_TEST_MODEL_DIR`) — exit 0, `196 passed in 104.18s` (`total=196 skipped=0 failures=0 errors=0`), 0 leftover containers.
- `uv run --locked --offline ruff check app tests infra scripts` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests infra scripts` — exit 0, 74 files already formatted.
- `uv lock --check --offline` — exit 0, 78 packages resolved.
- Commit — `438d2a2` on `task/015-benchmark-hardening`, merged into `main` at `dc06e69`.
- Post-merge verification on `main` (`dc06e69`) — `scripts/ci_check.ps1 -PythonVersion 3.12 -Offline` passed (`196 passed in 108.90s`, `skipped=0`, `failures=0`, `errors=0`), `ruff check app tests infra scripts` (0 violations), `ruff format --check app tests infra scripts` (74 files formatted), `uv lock --check --offline` (78 packages resolved).
- Blockers — none. Historical raw benchmark results under `docs/results/` were left untouched (regeneration scoped to TASK-018).
- Next action — Closed (`DONE`); `V1-A01` and `V1-A06` resolved in code, awaiting TASK-018 final revalidation and benchmark regeneration.

### Listener binding follow-up

- Threat model — Protect ordinary parent-launched benchmark runs from sending POSTs to an unrelated or live-configured gateway. The parent harness, its worker launch credentials and the OS loopback socket binding are trusted. The standalone worker is an internal entry point. A caller who controls the host, Python process or worker launch channel can replace the harness and falls outside this boundary.
- The harness signs its own loopback origin (scheme, host and port) in addition to the session, fresh nonce, target type and mode. HTTP Host cannot choose the origin. The worker loads the attested origin and neither the GET handshake nor workload POSTs can use environment proxies or follow redirects.
- The real FastAPI harness hands a pre-bound loopback socket to Uvicorn. Both harnesses keep ownership of their listener for the run. The parent verifies the registry-backed session once and sends its frozen origin to the worker for a separate attestation.
- Regression evidence — A different loopback port relaying the genuine fresh proof received zero POSTs, including when it altered the Host header and edited the listener field. Separate checks cover attestation and workload redirects, environment proxies, arbitrary targets and unverified credentials. All 40 benchmark tests passed before merge, with the real integrated PostgreSQL/pgvector, Redis and ONNX target.
