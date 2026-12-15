# AegisGate V1 Validation and Benchmark Report

> **Historical baseline.** The results below predate V1 release hardening and the upstream-call column used a response-status heuristic. The old commands and raw artifacts are retained for provenance. See the [hardening validation report](hardening/VALIDATION_REPORT.md) for exact provider dispatches and the current reproduction command.

> **Honesty & Scope Notice:** All load tests and latency/throughput benchmarks below used the **real FastAPI gateway (`app.main.create_app`), real isolated Docker Compose PostgreSQL 16 + pgvector, real Redis 7, and real CPU ONNX (`intfloat/multilingual-e5-small`, 384d)**, paired with **deterministic `MockProvider` / `Chaos` upstreams** (`simulated: true`). These benchmark numbers **must not** be presented as live Gemini/Groq API performance or real dollar savings. Separate opt-in single-request **direct provider adapter** smoke tests for Gemini and Groq are recorded in Section 7.

## 1. Test Environment & Software Versions

- **Git Base Commit:** `2b9efa7` (branch `task/013-validation`)
- **OS / Platform:** `Windows-11-10.0.26300-SP0`
- **CPU:** 12 logical cores
- **Primary Python Runtime:** CPython `3.12.0` (`uv 0.13.15`, `uv.lock` 78 packages resolved, 74 installed on Windows)
- **Python 3.11 Runtime Verification:** CPython `3.11.18` (isolated `uv run --locked --python 3.11 --isolated`, 74 packages installed)
- **Services:** Docker Engine `29.10.1`, `pgvector/pgvector:pg16`, `redis:7-alpine` (isolated per-run Compose project + ephemeral host ports, torn down via `down -v`)
- **Embedding Model:** `intfloat/multilingual-e5-small` (pinned revision `ccc66d3bcd826f577e26b9a4072cc5fe3a7ad6a3`, CPU ONNX Runtime `1.32.0`, 384-dim L2-normalized vectors, cosine threshold `0.92`, SHA-256 verified)
- **Load Generator:** Locust `2.48.0` (headless via `scripts/benchmark/runner.py`, fail-closed live-endpoint guard active)

## 2. Clean Install, Python 3.11/3.12, and 12-Scenario Acceptance Matrix

All 12 normative acceptance scenarios from `docs/TEST_STRATEGY.md` were verified end-to-end over real HTTP (`uvicorn` + `create_app()`) with real PostgreSQL/pgvector, Redis, and CPU ONNX in `tests/e2e/test_v1_acceptance_e2e.py`, plus full unit/integration coverage in `tests/`:

| # | Scenario | Verification | Outcome |
|---|---|---|---|
| 1 | Healthy primary returns normal response | `tests/e2e/test_v1_acceptance_e2e.py`, `tests/integration/test_gateway.py` | PASS (`200`, `X-Cache: BYPASS`) |
| 2 | HTTP 500 triggers bounded retry/fallback | `test_e2e_resilience_matrix_over_http`, `test_router.py` | PASS (`200`, `X-Provider: mock-fallback`) |
| 3 | HTTP 429 honors cooldown, no immediate retry | `test_e2e_resilience_matrix_over_http`, `test_router.py` | PASS |
| 4 | Timeout triggers fallback; deadline -> `504` | `test_e2e_resilience_matrix_over_http`, `test_router.py` | PASS (`504`, `attempts=1`) |
| 5 | Consecutive failures open breaker, calls skipped | `test_e2e_resilience_matrix_over_http`, `test_breaker.py` | PASS |
| 6 | `HALF_OPEN` single probe recovers / reopens | `test_e2e_resilience_matrix_over_http`, `test_gateway.py` | PASS |
| 7 | Both providers fail -> controlled `503` | `test_e2e_resilience_matrix_over_http` | PASS (`503`) |
| 8 | Identical eligible request -> `HIT-L1`, zero embedding | `test_e2e_health_cache_isolation_and_rate_limit_over_http` | PASS (`HIT-L1`, `usage=null`) |
| 9 | Approved paraphrase -> `HIT-L2`, L1 promotion preserves expiry | `test_e2e_health_cache_isolation_and_rate_limit_over_http`, `test_semantic.py` | PASS (`HIT-L2` -> `HIT-L1`) |
| 10 | Negation/number/intent/ambiguous -> miss/bypass | `test_e2e_health_cache_isolation_and_rate_limit_over_http`, `semantic_accuracy.json` | PASS (`0` false hits) |
| 11 | Cross-tenant/user isolation, revoked key `401`, scoped `/metrics` | `test_e2e_health_cache_isolation_and_rate_limit_over_http`, `test_security_integration.py` | PASS |
| 12 | Concurrent Redis quota never exceeds window limit | `test_e2e_health_cache_isolation_and_rate_limit_over_http`, `concurrent_rate_limit_run1.json` | PASS (`4` allowed HTTP `200` + `4` rejected HTTP `429` in E2E; `30` allowed HTTP `200` + `562` rejected HTTP `429` out of `592` requests in Locust) |

- **Clean install & Docker Compose verification:**
  - Clean locked Python 3.12 install verified via `uv sync --locked --offline --python 3.12` (74 packages installed in a fresh worktree `.venv`).
  - `docker compose -f compose.yaml --profile app config -q` exited `0`, and isolated `postgres` (`pgvector/pgvector:pg16`) + `redis` (`redis:7-alpine`) Compose projects started cleanly to `healthy` and passed `GET /health/ready` (`200`, `postgres: ok`, `redis: ok`) before `down -v` teardown.
  - **Explicit gap:** Full `Dockerfile` image build (`docker compose --profile app build gateway`) was **not** executed during this run; only `compose.yaml --profile app config` validation and isolated `postgres`/`redis` Compose containers were verified.
- **Python 3.11 runtime compatibility (unit subset only):**
  - Executed `uv run --locked --python 3.11 --isolated python -m pytest -q tests/test_health.py tests/providers/ tests/resilience/ tests/cache/test_policy.py tests/observability/test_metrics_unit.py tests/benchmark/test_benchmark_safety_and_workloads.py` -> **exit 0, 127 passed in 3.78s** on CPython `3.11.18` (74 locked packages installed).
  - **Scope note:** This CPython 3.11 run verified the 127-test non-Docker unit/contract subset only; the full 191-test suite (including Docker Compose PostgreSQL/pgvector, Redis, CPU ONNX, and E2E HTTP tests) was executed on CPython `3.12.0` (`191 passed, 0 skipped`).

## 3. Cold-Start vs Warm Latency (`docs/results/raw/cold_start.json`)

Measured on a freshly started FastAPI gateway with `primary_delay_ms = 25.0 ms` (simulated):

| Path | Condition | Measured Latency (ms) | `X-Cache` |
|---|---|---:|---|
| Baseline (`X-Cache-Mode: off`) | Cold first request | `50.621` | `BYPASS` |
| L1 Exact (`X-Cache-Mode: exact`) | Cold miss (populates Redis) | `46.365` | `MISS` |
| L1 Exact (`X-Cache-Mode: exact`) | Warm repeat hit (Redis only) | `8.023` | `HIT-L1` |
| L2 Semantic (`X-Cache-Mode: semantic`) | Cold seed (CPU ONNX + pgvector + upstream) | `45.959 - 63.213` | `MISS` |
| L2 Semantic (`X-Cache-Mode: semantic`) | Warm unpromoted paraphrase (CPU ONNX + pgvector) | `16.023 - 19.756` | `HIT-L2` |

## 4. Repeated Post-Warmup Locust Benchmarks (Real FastAPI Gateway, Simulated Providers)

All runs used `primary_delay_ms=25.0`, `fallback_delay_ms=40.0`, `simulated=true`, `target_type=local_gateway`. Raw JSON files are stored in `docs/results/raw/`.

| Scenario (Raw File) | Seed | Users | Warmup / Measured Reqs | p50 (ms) | p95 (ms) | p99 (ms) | RPS | Error Rate | 429 Count | Cache Hit Rate (L1 / L2) | Upstream Calls | Neg Cases / False Hits |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|
| `cache_off` (`cache_off_run1.json`) | 42 | 4 | 109 / 384 | 31.0 | 47.0 | 63.0 | 93.453 | 0.00% | 0 | 0.00% (0.00% / 0.00%) | 384 | 0 / 0 |
| `cache_off` (`cache_off_run2.json`) | 42 | 4 | 93 / 402 | 31.0 | 47.0 | 47.0 | 97.455 | 0.00% | 0 | 0.00% (0.00% / 0.00%) | 402 | 0 / 0 |
| `l1_exact` (`l1_exact_run1.json`) | 101 | 4 | 133 / 562 | 15.0 | 31.0 | 47.0 | 137.274 | 0.00% | 0 | 79.72% (79.72% / 0.00%) | 114 | 0 / 0 |
| `l1_exact` (`l1_exact_run2.json`) | 101 | 4 | 134 / 532 | 16.0 | 32.0 | 47.0 | 128.970 | 0.00% | 0 | 79.70% (79.70% / 0.00%) | 108 | 0 / 0 |
| `l2_semantic` (`l2_semantic_run1.json`) | 202 | 4 | 210 / 642 | 16.0 | 32.0 | 47.0 | 139.747 | 0.00% | 0 | 71.34% (71.34% / 0.00%)* | 184 | 184 / 0 |
| `l2_semantic` (`l2_semantic_run2.json`) | 202 | 4 | 202 / 574 | 16.0 | 32.0 | 47.0 | 124.539 | 0.00% | 0 | 71.43% (71.43% / 0.00%)* | 164 | 164 / 0 |
| `mixed` (`mixed_run1.json`) | 505 | 4 | 193 / 575 | 16.0 | 47.0 | 47.0 | 125.163 | 0.00% | 0 | 52.17% (52.17% / 0.00%)* | 275 | 54 / 0 |
| `chaos_fallback` (`chaos_fallback_run1.json`) | 303 | 4 | 33 / 218 | 47.0 | 78.0 | 94.0 | 60.138 | 0.00% | 0 | 0.00% (0.00% / 0.00%) | 218 | 0 / 0 |
| `concurrent_rate_limit` (`concurrent_rate_limit_run1.json`) | 404 | 6 | 0 / 592 | 16.0 | 16.0 | 79.0 | 190.354 | 94.93% | 562 | 0.00% (0.00% / 0.00%) | 30 | 0 / 0 |

\* *Note on L2 steady-state promotion:* During warmup, approved FAQ paraphrases hit PostgreSQL/pgvector (`HIT-L2`, `16.0 - 19.8 ms`) and are promoted to Redis L1 with preserved TTL. Consequently, post-warmup steady-state repeats serve from L1 (`HIT-L1`) with zero ONNX inference calls, while all negative/ambiguous cases bypass to upstream with `0` false hits. Unpromoted L2 hit latency and accuracy are measured separately in Section 5.

## 5. Semantic Cache Accuracy Evaluation (`docs/results/raw/semantic_accuracy.json`)

Evaluated on fresh unpromoted queries against real CPU ONNX (`intfloat/multilingual-e5-small`, 384d, cosine threshold `0.92`) with total sample size **`N = 14`** (`8` positive curated FAQ paraphrases + `6` negative/ambiguous controls):

- **Confusion Matrix Summary (`N = 14`):**
  - **True Positives (`TP` / `HIT-L2`):** `6` (out of `8` positive paraphrases, `75.0%` recall; latency `16.023 - 19.756 ms`)
  - **False Positives (`FP` / wrong `HIT-L2`):** `0` (out of `6` negative/ambiguous controls, `0.0%` false-hit rate)
  - **False Negatives (`FN` / `MISS` on approved paraphrase):** `2` (out of `8` positive paraphrases, `25.0%`) — `"When is customer support open?"` and `"How many days do I have to request an annual refund?"` scored below the conservative `0.92` threshold and safely routed to upstream (`52.123 - 52.784 ms`).
  - **True Negatives (`TN` / `BYPASS` on negative/ambiguous query):** `6` (out of `6` negative/ambiguous controls, `100.0%` specificity)
- **Rate-Limit Breakdown (`concurrent_rate_limit_run1.json`):** Out of `592` concurrent requests (6 users, quota `30` req/60s), **`30` requests were allowed with HTTP `200`** (`upstream_call_count = 30`) and **`562` requests were rejected with HTTP `429`** (`0` quota overruns).
- **Limitation:** `0 FP` on this `N = 14` evaluated dataset does **not** guarantee zero false hits on arbitrary out-of-distribution text; semantic caching remains strictly opt-in for curated single-turn FAQ allowlists.

## 6. Reproducible Verification Commands

```powershell
# Full local CI suite (lock, Ruff lint/format, Compose config, unit + Postgres/Redis/ONNX + E2E + Locust smoke)
$env:AEGISGATE_TEST_MODEL_DIR = "models/multilingual-e5-small"
.\scripts\ci_check.ps1 -PythonVersion 3.12 -Offline

# Python 3.11 runtime verification
uv run --locked --python 3.11 --isolated python -m pytest -q tests/test_health.py tests/providers/ tests/resilience/ tests/cache/test_policy.py tests/observability/test_metrics_unit.py tests/benchmark/test_benchmark_safety_and_workloads.py

# Headless Locust run against a running local gateway (mock/chaos only)
uv run --locked --offline python -m scripts.benchmark.runner --scenario l1_exact --host http://127.0.0.1:8000 --seed 101 --users 4 --spawn-rate 4 --warmup-s 1 --duration-s 4 --provider-mode mock --output-json docs/results/raw/l1_exact_run1.json
```

## 7. Opt-In Live Provider Adapter Smoke Tests & Remote CI Verification

### 7.1 Direct Live Provider Adapter Smoke Tests (`simulated=false`, Separate from Benchmarks)

Executed with owner opt-in under free quota directly against `GeminiProvider.generate` and `GroqProvider.generate` (`cache=off`, no automatic retry or fallback, `temperature=0`, prompt `"Reply with exactly: OK"`, metrics built via `MetricsService.build_record` with `simulated=false`, `estimated_cost=null`, zero raw prompt/key persistence):

| Provider Adapter | Model (`selected` -> `actual`) | `max_tokens` | `finish_reason` | Reply | Latency (ms) | Usage (`prompt` / `completion` / `total`) | Outcome |
|---|---|---:|---|---|---:|---|---|
| `GeminiProvider` | `gemini-2.5-flash` -> `gemini-3.5-flash-lite` | `32` | `stop` | `"OK"` | `1904.21` | `6 / 1 / 7` | PASS |
| `GroqProvider` (initial) | `openai/gpt-oss-20b` -> `openai/gpt-oss-20b` | `32` | `length` | `""` | `301.42` | `76 / 32 / 108` | Incomplete: reasoning tokens consumed the 32-token budget before visible output (protected from caching by `is_cacheable_response`) |
| `GroqProvider` (follow-up) | `openai/gpt-oss-20b` -> `openai/gpt-oss-20b` | `256` | `stop` | `"OK"` | `325.28` | `76 / 41 / 117` | PASS |

- **Scope boundary:** These single-request smoke checks validate the **live provider adapters and metric builder** only. They do **not** represent full live-provider HTTP gateway load testing or live production failover measurements.

### 7.2 Remote GitHub Actions CI & Container Build Verification

- **GitHub Actions CI (`main` at `d1403c9`, run `49316989447`):** All 3 jobs passed (`conclusion: success`, `0` failed steps):
  - `Lint, format, lock, and Compose config`: `success`
  - `Unit and isolated integration tests (Python 3.11)`: `success` (full Compose/pgvector/Redis/ONNX/E2E/Locust suite, zero skips)
  - `Unit and isolated integration tests (Python 3.12)`: `success` (full Compose/pgvector/Redis/ONNX/E2E/Locust suite, zero skips)
- **Gateway `Dockerfile` Image Build:** Verified during TASK-014 via `docker compose --profile app up -d --build --wait postgres redis gateway` -> all 3 containers `Healthy`, `GET /health/live` (`{"status":"ok"}`), `GET /health/ready` (`{"status":"ready","dependencies":{"postgres":"ok","redis":"ok"}}`), cleanly torn down via `down -v --remove-orphans --rmi local`.
