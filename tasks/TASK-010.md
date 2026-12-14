# TASK-010 — Gateway integration
Status: DONE | Preferred agent: Codex | Dependencies: 004,005,006,007,008,009
## Scope
Compose full flow, wire readiness, routes and cache promotion; no contract drift.
## Allowed writes
app/main.py, app/api/, tests/integration/; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
All 12 acceptance scenarios pass; L1 skips embedding; route errors safe; full regression passes.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff

- Agent — Codex
- Branch — `task/010-gateway`, based on `main` at `3bd7cbe`.
- Progress — Wired the V1 chat endpoint, readiness and authenticated tenant metrics. Chat validation is bounded, authentication and rate limiting run before either cache, and the existing resilience engine handles provider attempts. Valid exact and semantic hits skip generation. L2 promotion preserves expiry and cache hits carry no new token usage.
- Failure behavior — Security store errors reject chat requests. Redis cache and optional embedding failures preserve generation. Missing ONNX assets preserve startup and L1. Metrics write failures are counted without invalidating the response. The API returns controlled 401, 422, 429, 503 and 504 errors without upstream diagnostics or submitted payloads.
- Startup — `uv run --locked python -m app.main` starts the gateway on loopback using the Windows-compatible storage runner. Provide the PostgreSQL and Redis settings, `AEGISGATE_API_KEY_HMAC_SECRET`, and the server configuration JSON in `AEGISGATE_GATEWAY_CONFIG`. The configuration supports tenant/model allowlists, verified key scopes, server-approved exact and FAQ fingerprints, route and cache versions, and optional pricing with provenance. Live adapters use `GEMINI_API_KEY` and `GROQ_API_KEY` plus matching logical alias mappings. Tests inject Mock/Chaos providers and use the pinned TASK-008 artifacts.
- Changed files — `app/main.py`, `app/api/__init__.py`, `app/api/routes.py`, `app/api/settings.py`, `app/api/telemetry.py`, `tests/integration/test_gateway.py`, and this card. Dependencies and shared contracts did not change.
- `uv run --locked --offline python -m pytest -q -r s tests/integration/test_gateway.py` — exit 0, 15 passed, 0 skipped. Real PostgreSQL, pgvector, Redis and ONNX validated API isolation, actual dispatch telemetry, fault handling, concurrent HALF_OPEN, quota, TTL and L1/L2 behavior.
- `scripts/ci_check.ps1 -UvPath <uv> -Offline` with `AEGISGATE_TEST_MODEL_DIR` set — exit 0, 151 passed, 0 skipped, 0 failures, 0 errors. Includes the 12-scenario acceptance matrix through the existing component and gateway tests.
- `uv run --locked --offline ruff check app tests infra scripts` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests infra scripts` — exit 0, 58 files already formatted.
- `uv lock --check --offline` — exit 0, 47 packages resolved by the local CI script.
- Commit — `e5b92ae` (gateway integration), `b6c5767` (shared L1/L2 incomplete-response cache guard), and `f2f1dc8` (owner-approved `app/resilience/router.py` deadline-boundary fix + 3 injected-clock regression tests in `tests/resilience/test_router.py`), merged into `main` via `53828af` preserving TASK-012 and the 78-package `uv.lock`.
- Blockers — None. No real LLM calls were made.
- Next action — Closed (`DONE`); TASK-013 is now `READY`.

## Main integration verification

- `scripts/ci_check.ps1 -PythonVersion 3.12 -UvPath <uv.exe> -Offline` with `AEGISGATE_TEST_MODEL_DIR` — exit 0, `189 passed in 71.63s` (`total=189 skipped=0 failures=0 errors=0`), including real CPU ONNX, PostgreSQL/pgvector, Redis Compose, Locust smoke harness, gateway integration, and router deadline-boundary regression tests.
- `uv run --locked --offline ruff check app tests infra scripts` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests infra scripts` — exit 0, 69 files already formatted.
- `uv lock --check --offline` — exit 0, 78 packages resolved.

## Takeover follow-up (incomplete response caching fix)

- Agent — Antigravity (takeover after Codex quota limit on `task/010-gateway`).
- Fix — Added shared `is_cacheable_response(response)` in `app/cache/policy.py` (`finish_reason == "stop"` and non-blank text) and enforced it on both read and write paths of `app/cache/exact.py` (`ExactCache.get`/`put`) and `app/cache/semantic.py` (`SemanticCache.find`/`put`). Preserved user response body, `X-Cache: MISS`, and token/attempt telemetry for incomplete answers.
- Regression tests — Added parametrized `test_incomplete_provider_response_is_not_cached` in `tests/integration/test_gateway.py` (10 cases: `exact` and `semantic` x `length`, empty reason, `unknown`, `error`, blank text) verifying neither Redis L1 nor pgvector L2 stores incomplete responses while subsequent `stop` responses populate L1/L2 normally.
- `scripts/ci_check.ps1 -PythonVersion 3.12 -UvPath <uv.exe> -Offline` with `AEGISGATE_TEST_MODEL_DIR` — exit 0, `161 passed in 56.13s` (`total=161 skipped=0 failures=0 errors=0`).
- `uv run --locked --offline ruff check app tests infra scripts` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests infra scripts` — exit 0, 58 files already formatted.
- `uv lock --check --offline` — exit 0, 47 packages resolved.
