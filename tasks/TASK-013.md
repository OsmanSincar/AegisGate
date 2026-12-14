# TASK-013 — V1 validation and measurements
Status: DONE | Preferred agent: Codex | Dependencies: 010,011,012
## Scope
Run complete test matrix and repeated benchmarks; opt-in live smoke only with owner approval and configured credentials.
## Allowed writes
tests/e2e/, docs/results/; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Raw results and environment recorded; simulated vs real clearly separated; failures documented; no fabricated results.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
- Agent — Antigravity
- Branch — `task/013-validation` (branched from `main` at `2b9efa7`)
- Progress — Implemented real-HTTP E2E validation suite (`tests/e2e/test_v1_acceptance_e2e.py`) exercising `app.main.create_app()` over `uvicorn` with real isolated Docker Compose PostgreSQL/pgvector, Redis, and CPU ONNX (`intfloat/multilingual-e5-small`, 384d) across all 12 acceptance scenarios. Executed repeated headless Locust benchmarks (`cache_off` x2, `l1_exact` x2, `l2_semantic` x2, `mixed`, `chaos_fallback`, `concurrent_rate_limit`) plus cold-start vs warm measurements and positive/negative/ambiguous semantic accuracy evaluation (`6/8` true L2 hits, `2/8` false misses at conservative `0.92` threshold, `0/6` false hits). Recorded all 11 raw JSON files under `docs/results/raw/` and full report in `docs/results/V1_VALIDATION_REPORT.md` with `simulated=true` clearly labeled.
- Changed files — `tests/e2e/__init__.py`, `tests/e2e/test_v1_acceptance_e2e.py`, `docs/results/V1_VALIDATION_REPORT.md`, `docs/results/raw/*.json` (11 raw result files), `tasks/TASK-013.md`.
- `scripts/ci_check.ps1 -PythonVersion 3.12 -UvPath <uv.exe> -Offline` (with `AEGISGATE_TEST_MODEL_DIR`) — exit 0, `191 passed in 79.12s` (`total=191 skipped=0 failures=0 errors=0`), 0 leftover containers.
- Python 3.11 runtime check — `uv run --locked --python 3.11 --isolated python -m pytest -q tests/test_health.py tests/providers/ tests/resilience/ tests/cache/test_policy.py tests/observability/test_metrics_unit.py tests/benchmark/test_benchmark_safety_and_workloads.py` -> exit 0, `127 passed in 3.78s` on CPython `3.11.18` (74 packages installed cleanly).
- `uv run --locked --offline ruff check app tests infra scripts` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests infra scripts` — exit 0, 71 files already formatted.
- `uv lock --check --offline` — exit 0, 78 packages resolved.
- Open items — Live Gemini/Groq opt-in smoke tests were not executed (no live credentials or owner opt-in for paid calls). Remote GitHub Actions run awaits push. `Dockerfile` image build (`docker compose --profile app build gateway`) was not executed (`compose.yaml --profile app config` and isolated `postgres`/`redis` containers were verified).
- Commit — `805740b` and `e29fc7a`, merged into `main` via `3fe338b` with owner approval. Post-merge verification on `main`: `scripts/ci_check.ps1 -PythonVersion 3.12 -UvPath <uv.exe> -Offline` with `AEGISGATE_TEST_MODEL_DIR` -> exit 0 (`191 passed in 90.00s`, `skipped=0`), `ruff check/format app tests infra scripts` (exit 0, 0 violations, 71 files), `uv lock --check --offline` (exit 0, 78 packages).
- Blockers — none for TASK-013 closure; live provider smoke requires explicit owner opt-in + API keys.
- Next action — Closed (`DONE`); TASK-014 is now `READY`.
