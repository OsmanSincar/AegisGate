# AegisGate

AegisGate is a modular-monolith AI gateway for OpenAI-shaped chat completions (`POST /v1/chat/completions`) built with Python, FastAPI, PostgreSQL/pgvector, Redis, and local CPU ONNX embeddings.

## Problem Statement

Applications calling hosted LLM APIs often couple authentication, per-tenant quota enforcement, caching, upstream failover, and usage telemetry inside application code—or adopt aggressive semantic caching that leaks data across tenants or serves wrong answers for negated or parameterized prompts.

AegisGate centralizes these concerns in a single, testable gateway with strict V1 boundaries:
- **Server-side tenant identity and fail-closed rate limiting** before any cache lookup or upstream call.
- **Conservative, opt-in two-level caching** (Redis L1 exact + PostgreSQL/pgvector L2 semantic) restricted to server-approved non-personal and curated FAQ workloads, with zero cross-tenant or cross-user sharing.
- **Bounded upstream resilience** with a monotonic total request deadline, per-attempt timeouts, bounded retries, single fallback, and per-provider circuit breakers.
- **Honest, secret-free telemetry** that never persists raw prompts, responses, or API keys, records `null` cost when pricing or usage is unknown, and separates simulated from real traffic.

## Core Features & Technology Stack

| Layer | Implementation |
|---|---|
| HTTP & Composition | Python 3.11+, FastAPI, Pydantic v2, Uvicorn, async `httpx` |
| Persistence & Vector Search | PostgreSQL 16 + `pgvector` (`psycopg` v3 async pool, versioned checksummed SQL migrations) |
| Rate Limiting & L1 Cache | Redis 7 (`redis.asyncio`, atomic Lua fixed-window quota, mandatory TTLs) |
| Local Embeddings (L2) | ONNX Runtime (CPU), `tokenizers`, `numpy` — pinned `intfloat/multilingual-e5-small` (`384` dims, SHA-256 verified) |
| Providers & Resilience | Gemini & Groq HTTP adapters, deterministic `MockProvider` / Chaos sequences, `Router` + `CircuitBreaker` |
| Testing, Lint & Load | `pytest`, Ruff, `uv` (`0.13.15` + committed `uv.lock`), Docker Compose, Locust (`2.48.0`) |

## Architecture & Request Flow

```mermaid
flowchart LR
    Client["Client"] -->|"POST /v1/chat/completions"| Auth["Validate & HMAC-SHA256 Auth (PostgreSQL)"]
    Auth -->|"401 / 422 / 503"| Client
    Auth --> RL["Atomic Fixed-Window Rate Limit (Redis Lua)"]
    RL -->|"429 / 503 (fail closed)"| Client
    RL --> Policy["Cache Eligibility & Allowlist Policy"]
    Policy -->|"off / ineligible"| Router["Resilience Router (12s deadline, Breaker)"]
    Policy -->|"exact / semantic"| L1["L1 Exact Cache (Redis)"]
    L1 -->|"HIT-L1 (usage=null)"| Metrics["Async Metrics (PostgreSQL, drop-safe)"]
    L1 -->|"MISS + semantic"| Emb["Local CPU ONNX Embedding (384d)"]
    Emb --> L2["L2 Filtered Cosine Search (pgvector >= 0.92)"]
    L2 -->|"HIT-L2 -> Promote L1 (keep TTL)"| Metrics
    L2 -->|"MISS / unavailable"| Router
    Router -->|"Primary -> Retry/Fallback"| Upstream["Upstream Provider (Gemini / Groq / Mock)"]
    Upstream -->|"finish_reason=stop & non-blank"| WriteCache["Write Eligible L1 / L2"]
    Upstream -->|"incomplete / non-stop"| Metrics
    WriteCache --> Metrics
    Metrics --> Client
```

### Module Layout

- `app/main.py` — ASGI application factory and lifespan composition.
- `app/api/` — HTTP schemas, routes (`/health/live`, `/health/ready`, `/v1/chat/completions`, `/metrics`), settings, and telemetry wrappers.
- `app/security/` — HMAC-SHA256 API key authentication (`AuthService`) and atomic Redis rate limiter (`RateLimiter`).
- `app/cache/` — Canonical request hashing, eligibility policy (`CachePolicy`, `is_cacheable_response`), Redis `ExactCache`, local CPU ONNX `EmbeddingService`, and pgvector `SemanticCache`.
- `app/providers/` — `BaseProvider` protocol, `GeminiProvider`, `GroqProvider`, and deterministic `MockProvider`.
- `app/resilience/` — `Router` (deadline, retry, fallback, 429 cooldown) and per-provider `CircuitBreaker`.
- `app/storage/` — Async `PostgresPool`, `RedisStore`, versioned SQL migration runner, bounded expired-row cleanup, and secret-safe readiness probes.
- `app/observability/` — Tenant-scoped `MetricsService` and explicit versioned `PricingCatalog`.
- `infra/` — Versioned SQL migrations (`infra/migrations/0001_initial_schema.sql`), migration CLI, and cleanup CLI.
- `scripts/benchmark/` — Fail-closed local Locust benchmark harness and reporter.

## Installation & Quick Start (Windows PowerShell)

### Prerequisites

- Python `3.11` or `3.12` (full integration verification used CPython `3.12.0`; unit subset verified on CPython `3.11.18`)
- `uv==0.13.15`
- Docker Engine with Docker Compose v2

### 1. Install Locked Dependencies

```powershell
python -m pip install uv==0.13.15
uv sync --locked --default-index https://pypi.org/simple --python 3.12
uv lock --check --offline
```

### 2. Download & Verify the Pinned Local ONNX Model (Required for L2 Semantic Cache)

The gateway starts cleanly even if local model files are absent (disabling L2 while preserving L1 and upstream generation). To enable L2 semantic caching and run the full ONNX test suite, download the pinned artifacts from `intfloat/multilingual-e5-small` at commit `ccc66d3bcd826f577e26b9a4072cc5fe3a7ad6a3` into the git-ignored `models/multilingual-e5-small/` directory and verify both SHA-256 digests:

```powershell
$modelDir = "models/multilingual-e5-small"
$revision = "ccc66d3bcd826f577e26b9a4072cc5fe3a7ad6a3"
$base = "https://huggingface.co/intfloat/multilingual-e5-small/resolve/$revision"
New-Item -ItemType Directory -Force -Path $modelDir | Out-Null
curl.exe --fail --location --output "$modelDir/model.onnx" "$base/onnx/model.onnx"
curl.exe --fail --location --output "$modelDir/tokenizer.json" "$base/tokenizer.json"

# Verify SHA-256 digests (also enforced at runtime by app/cache/embedding.py)
Get-FileHash "$modelDir/model.onnx", "$modelDir/tokenizer.json" -Algorithm SHA256
```

Expected SHA-256 digests:
- `model.onnx`: `ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665`
- `tokenizer.json`: `0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39`

### 3. Start PostgreSQL (pgvector) & Redis via Docker Compose

```powershell
docker compose -f compose.yaml -p aegisgate_local up -d --wait postgres redis
uv run --locked --offline python -m infra.apply_migrations
```

### 4. Provision a Tenant & API Key Locally

API keys are never stored raw; only HMAC-SHA256 digests are persisted in `api_keys`.

```powershell
$env:AEGISGATE_API_KEY_HMAC_SECRET = "replace-with-at-least-32-bytes-of-random-secret"
# Insert a tenant row into PostgreSQL, then provision a key via scripts/provision_key.py:
uv run --locked --offline python -m scripts.provision_key --tenant-id <TENANT_UUID>
```

### 5. Run the Gateway

```powershell
# Start the ASGI server (uses Windows-compatible SelectorEventLoop via app.storage.run_async)
uv run --locked --offline python -m app.main
```

## Docker Compose Usage

`compose.yaml` defines no fixed `container_name`, so isolated projects can run side by side using `-p <project>` and port overrides. Before using the `app` profile, supply the runtime HMAC secret, both adapter credentials and a gateway configuration with matching `gemini_models` and `groq_models` logical aliases. Set `AEGISGATE_MODEL_DIR` to the pinned model directory for L2. Compose mounts it read-only. The app healthcheck probes `/health/ready` and requires configured authentication and providers.

```powershell
# Infrastructure only (recommended for local development & tests)
docker compose -f compose.yaml -p aegisgate_dev up -d --wait postgres redis

# Full containerized stack including the gateway Dockerfile image (profile: app)
docker compose -f compose.yaml -p aegisgate_app --profile app up -d --build --wait postgres redis gateway

# Clean teardown including ephemeral volumes
docker compose -f compose.yaml -p aegisgate_app --profile app down -v --remove-orphans
```

## Environment Variables & Configuration

See `.env.example` for the minimal default (`AEGISGATE_APP_NAME=AegisGate`). Never commit `.env` files or secrets.

| Variable | Default | Purpose |
|---|---|---|
| `AEGISGATE_APP_NAME` | `AegisGate` | FastAPI application title |
| `AEGISGATE_DATABASE_DSN` | `postgresql://aegisgate:aegisgate_local_dev@127.0.0.1:5432/aegisgate` | PostgreSQL connection string |
| `AEGISGATE_REDIS_URL` | `redis://127.0.0.1:6379/0` | Redis connection URL |
| `AEGISGATE_CACHE_TTL_S` | `300` | Shared L1/L2 cache TTL in seconds |
| `AEGISGATE_API_KEY_HMAC_SECRET` | *(unset)* | Server secret (>=32 bytes) for HMAC-SHA256 API key digests |
| `AEGISGATE_GATEWAY_CONFIG` | `{}` | JSON object validated by `GatewaySettings` (tenant allowlists, scopes, FAQ map, timeouts, rate limits, pricing) |
| `AEGISGATE_MODEL_DIR` | `./models/multilingual-e5-small` | Host model directory mounted read-only by Compose |
| `AEGISGATE_TEST_MODEL_DIR` | `models/multilingual-e5-small` | Path to pinned local ONNX artifacts for tests |
| `GEMINI_API_KEY`, `GROQ_API_KEY` | *(unset)* | Optional live provider credentials (unused in tests/benchmarks) |

Minimal `AEGISGATE_GATEWAY_CONFIG` example:

```json
{
  "tenant_models": {
    "00000000-0000-0000-0000-000000000001": ["chat"]
  },
  "requests_per_window": 60,
  "rate_window_s": 60,
  "total_timeout_s": 12,
  "attempt_timeout_s": 4,
  "failure_threshold": 3,
  "cooldown_s": 15
}
```

## API Usage & `curl` Examples

```bash
# Liveness (no auth, process only)
curl -s http://127.0.0.1:8000/health/live

# Readiness (dependency probes without leaking secrets or DSNs)
curl -s http://127.0.0.1:8000/health/ready

# Chat completion (OpenAI-shaped subset, stream=false only, cache opt-in)
curl -i -X POST http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer <YOUR_PROVISIONED_API_KEY>" \
  -H "Content-Type: application/json" \
  -H "X-Cache-Mode: exact" \
  -d '{
    "model": "chat",
    "messages": [
      {"role": "system", "content": "You are a concise support assistant for AegisGate."},
      {"role": "user", "content": "What is the default request timeout?"}
    ],
    "temperature": 0,
    "max_tokens": 64,
    "stream": false
  }'

# Tenant-scoped JSON metrics aggregates (authenticated)
curl -s http://127.0.0.1:8000/metrics \
  -H "Authorization: Bearer <YOUR_PROVISIONED_API_KEY>"
```

Response headers include `X-Request-ID`, `X-Cache` (`HIT-L1`, `HIT-L2`, `MISS`, or `BYPASS`), and `X-Provider` when generated upstream. Errors follow `{ "error": { "code", "message", "request_id" } }` with controlled status codes (`401`, `422`, `429`, `503`, `504`) and no raw upstream bodies.

## Security, Resilience & Cache Policies

- **Authentication & Isolation:** Tenant and key identity are resolved strictly server-side from HMAC-SHA256 digests with constant-time comparison; client tenant headers are not trusted. Cache keys are isolated by tenant and user scope. `/metrics` aggregates are scoped to the authenticated tenant.
- **Atomic Rate Limiting:** Fixed-window Redis Lua script executes `INCR` + `PEXPIRE` atomically and fails closed (`503`) if Redis is unavailable.
- **Resilience:** The monotonic ingress deadline (`12s` default) covers request parsing, security, cache, providers and best-effort metrics. The per-attempt timeout (`4s` default) is capped by the remaining budget, at most 1 primary retry on transient `5xx`/network/timeout, 1 fallback attempt, `429` cooldown skipping same-provider retries, and per-provider circuit breaker (`CLOSED -> OPEN -> HALF_OPEN` single probe). Deadline-capped timeouts do not trigger spurious retries or fallback.
- **Cache Safety:** Default `BYPASS`. Exact L1 requires server allowlist match; semantic L2 requires curated single-turn FAQ intent allowlist + pre-ranking SQL filter (`tenant_id`, `user_scope`, `context_hash`, `embedding_revision`, `intent_id`, `expires_at`) + cosine similarity `>= 0.92`. Incomplete provider answers (`finish_reason != "stop"` or blank text) are never written to L1 or L2. Cache hits return `usage: null` and are never billed as new upstream tokens.

- **Message order and metrics:** System messages form a leading block followed by at least one user or assistant message. `/metrics` returns tenant-scoped PostgreSQL summaries for the latest 24 hours. The service caps explicit summary windows at seven days, queries at two seconds and simultaneous summaries at two per gateway.

## Measured Benchmark Results (Simulated Providers Only)

Candidate `534a98f` ran on real FastAPI, PostgreSQL/pgvector, Redis and CPU ONNX, using deterministic Mock/Chaos providers with 25 ms primary and 40 ms fallback delays. The hardened Locust runner verifies the loopback listener before traffic and counts actual invocations of the simulated Mock/Chaos providers. These counts represent local mock execution and imply no live provider traffic. See the [validation report](docs/results/hardening/VALIDATION_REPORT.md) and [historical baseline](docs/results/V1_VALIDATION_REPORT.md).

| Run | Requests | p50 / p95 / p99 (ms) | RPS | Error | L1 / L2 HIT | Simulated provider dispatches | False HIT / expected HIT misses |
|---|---:|---:|---:|---:|---:|---:|---:|
| [`cache_off_run1`](docs/results/hardening/raw/cache_off_run1.json) | 360 | 31.00 / 47.00 / 47.00 | 84.71 | 0.00% | 0.00% / 0.00% | 360 | 0 / 0 |
| [`cache_off_run2`](docs/results/hardening/raw/cache_off_run2.json) | 354 | 31.00 / 47.00 / 63.00 | 83.59 | 0.00% | 0.00% / 0.00% | 354 | 0 / 0 |
| [`chaos_fallback_run1`](docs/results/hardening/raw/chaos_fallback_run1.json) | 206 | 47.00 / 79.00 / 219.00 | 55.86 | 0.00% | 0.00% / 0.00% | 247 | 0 / 0 |
| [`concurrent_rate_limit_run1`](docs/results/hardening/raw/concurrent_rate_limit_run1.json) | 557 | 16.00 / 16.00 / 47.00 | 173.84 | 94.61% | 0.00% / 0.00% | 30 | 0 / 0 |
| [`l1_exact_run1`](docs/results/hardening/raw/l1_exact_run1.json) | 459 | 16.00 / 47.00 / 78.00 | 106.82 | 0.00% | 79.74% / 0.00% | 93 | 0 / 0 |
| [`l1_exact_run2`](docs/results/hardening/raw/l1_exact_run2.json) | 372 | 16.00 / 62.00 / 578.00 | 87.86 | 0.00% | 81.18% / 0.00% | 70 | 0 / 0 |
| [`l2_semantic_run1`](docs/results/hardening/raw/l2_semantic_run1.json) | 548 | 16.00 / 47.00 / 47.00 | 115.37 | 0.00% | 70.80% / 0.00% | 160 | 0 / 0 |
| [`l2_semantic_run2`](docs/results/hardening/raw/l2_semantic_run2.json) | 546 | 16.00 / 47.00 / 47.00 | 116.87 | 0.00% | 70.70% / 0.00% | 160 | 0 / 0 |
| [`mixed_run1`](docs/results/hardening/raw/mixed_run1.json) | 524 | 16.00 / 47.00 / 78.00 | 110.69 | 0.00% | 50.19% / 0.00% | 261 | 0 / 0 |

The chaos run recorded 61 primary and 186 fallback dispatches. The quota run admitted 30 and returned HTTP 429 for 527 requests, with 30 dispatches. The 429 responses are included in the error rate. The separate 14-case semantic check recorded 6/8 correct hits, 2 false misses and 0/6 false hits on negative controls. See the [cold and warm timings](docs/results/hardening/raw/cold_start.json).

## Opt-In Live Provider Adapter Smoke Tests (Separate from Benchmarks)

Historical TASK-014 direct single-request opt-in smoke tests were executed against the real `GeminiProvider` and `GroqProvider` HTTP adapters (`cache=off`, no automatic retry/fallback, `simulated=false`, unknown pricing -> `estimated_cost=null`, verified secret-free metric records):

| Provider Adapter | Model (`selected` -> `actual`) | Request Budget | `finish_reason` | Reply | Latency (ms) | Usage (`prompt` / `completion` / `total`) | Notes |
|---|---|---|---|---|---:|---|---|
| `GeminiProvider` | `gemini-2.5-flash` -> `gemini-3.5-flash-lite` | `max_tokens=32` | `stop` | `"OK"` | `1904.21` | `6 / 1 / 7` | Passed on first live request |
| `GroqProvider` (attempt 1) | `openai/gpt-oss-20b` -> `openai/gpt-oss-20b` | `max_tokens=32` | `length` | `""` | `301.42` | `76 / 32 / 108` | Reasoning tokens filled the 32-token budget before visible output; incomplete response (excluded from cache by `is_cacheable_response`) |
| `GroqProvider` (attempt 2) | `openai/gpt-oss-20b` -> `openai/gpt-oss-20b` | `max_tokens=256` | `stop` | `"OK"` | `325.28` | `76 / 41 / 117` | Passed with complete visible reply |

> **Scope Distinction:** These single-request checks verify the **provider adapters and metric record builder directly** against live Gemini and Groq endpoints. They are **not** full live HTTP gateway load tests and are kept strictly separate from the simulated Locust benchmarks above.

## Reproducing Tests & Benchmarks

```powershell
# Full local CI suite (lock, Ruff lint/format, Compose config, 247 tests with zero skips)
$env:AEGISGATE_TEST_MODEL_DIR = "models/multilingual-e5-small"
.\scripts\ci_check.ps1 -PythonVersion 3.12 -Offline

# Individual bootstrap commands
uv lock --check --offline
uv run --locked --offline ruff check app tests infra scripts
uv run --locked --offline ruff format --check app tests infra scripts
uv run --locked --offline python -m pytest -q

# Python 3.11 unit compatibility check
uv run --locked --python 3.11 --isolated python -m pytest -q tests/test_health.py tests/providers/ tests/resilience/ tests/cache/test_policy.py tests/observability/test_metrics_unit.py tests/benchmark/test_benchmark_safety_and_workloads.py

# Reproduce the integrated Mock/Chaos results with isolated Docker services
uv run --locked --offline python -m docs.results.hardening.reproduce
```

## Known Limitations & Current Verification Status

- **Single-Worker Breaker State:** Circuit breaker state is in-process (`app/resilience/breaker.py`); multi-worker breaker consistency is not claimed in V1.
- **V1 Scope Boundaries:** No streaming (`stream=true` rejected with `422`), tool calling, multimodal inputs, cross-encoder/NLI reranking, Grafana/UI dashboard, or intelligent model routing (deferred to V2).
- **Semantic cache boundaries:** The separate 14-case semantic check recorded 6/8 correct hits, 2 false misses and 0/6 false hits on negative controls. The tested queries are curated.
- **Current Verification Status:**
  - **Release candidate:** Local CI on `534a98f` passed 246 tests with zero skips. Release candidate `dcae339` passed lint, format, lock, Compose and the Python 3.11/3.12 integration matrix in [GitHub Actions CI](https://github.com/OsmanSincar/AegisGate/actions/runs/49568457868). Public release requires a separate owner decision.
  - **Live Provider Adapter Smoke Tests:** Verified via single opt-in requests directly against `GeminiProvider` and `GroqProvider` (see table above). Full end-to-end live-provider HTTP gateway traffic and live failover were not load-tested.
  - **Simulated Benchmarks Only:** All Locust throughput/latency tables reflect local deterministic Mock/Chaos providers (`simulated=true`), not live upstream API performance.
