# TASK-009 — Metrics
Status: DONE | Preferred agent: Codex | Dependencies: 002,004
## Scope
Tenant scoped metrics and honest token/cost recording.
## Allowed writes
app/observability/, tests/observability/; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Unknown cost null; mock labeled; no secrets; tenant query isolation; failure behavior tested.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
- Agent — Antigravity
- Branch — `task/009-metrics` (branched from `main` at `ad38167`)
- Progress — Implemented `app/observability/` (`models.py`, `pricing.py`, `metrics.py`, `__init__.py`) using existing `PostgresPool`, `ProviderResponse`/`ProviderUsage`, and `TenantContext` contracts without modifying any shared files or dependencies. Enforced `extra="forbid"` to prevent raw prompt/response/key persistence, null `estimated_cost`/`pricing_version` for unknown models, missing usage, cache hits (`HIT-L1`/`HIT-L2`), and simulated/mock calls, explicit separation of real vs simulated usage/cost in tenant-scoped JSON aggregates (`p50_ms`/`p95_ms`/`p99_ms`, `rps`, `error_rate`, `cache_outcomes`, `workload_mix`), and non-failing dropped-metric handling with secret-free warning logs on storage failures.
- Changed files — `app/observability/__init__.py`, `app/observability/models.py`, `app/observability/pricing.py`, `app/observability/metrics.py`, `tests/observability/__init__.py`, `tests/observability/test_metrics_unit.py`, `tests/observability/test_metrics_integration.py`, `tasks/TASK-009.md`.
- `uv lock --check --offline` — exit 0, 31 packages resolved (29 installed in Windows Python 3.12.0 venv).
- `uv run --locked --offline python -m pytest tests/observability -q` — exit 0, 6 passed (4 unit + 2 isolated Compose PostgreSQL integration tests).
- `uv run --locked --offline python -m pytest -q` — exit 0, 113 passed in 17.16s.
- `uv run --locked --offline ruff check app tests` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests` — exit 0, 40 files already formatted.
- Commit — `15506bd`, merged into `main` via `34205bc` with owner approval. Post-merge verification on `main`: `uv run --locked --offline python -m pytest -q` (exit 0, 124 passed, 0 skipped), `ruff check app tests` (exit 0, 0 violations), `ruff format --check app tests` (exit 0, 46 files), `uv lock --check --offline` (exit 0, 31 packages).
- Blockers — none.
- Next action — Closed (`DONE`); TASK-010 remains `BLOCKED` until TASK-008 completes.
