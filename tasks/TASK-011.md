# TASK-011 — CI
Status: DONE | Preferred agent: Antigravity | Dependencies: 002,003
## Scope
CI lint/unit/integration with isolated services; no paid calls.
## Allowed writes
.github/workflows/, scripts/ci_check.ps1; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
CI config valid; local equivalent commands pass; secrets absent.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
- Agent — Antigravity
- Branch — `task/011-ci` (branched from `main` at `bd4e2ca`)
- Progress — Added `.github/workflows/ci.yml` (`lint-and-lock` + `test` matrix for Python 3.11 and 3.12 on `ubuntu-latest`, pinned `uv==0.13.15`, `uv lock --check --offline`, `uv sync --locked`, Ruff lint/format, Docker Compose config/engine check, full unit + PostgreSQL/pgvector + Redis Compose pytest run, strict zero-skipped JUnit XML gate, `permissions: contents: read`, and explicit empty/disabled live LLM key env vars) and local PowerShell equivalent `scripts/ci_check.ps1`. Compatible with future `uv.lock` additions without hardcoded package lists.
- Changed files — `.github/workflows/ci.yml`, `scripts/ci_check.ps1`, `tasks/TASK-011.md`.
- Workflow YAML check (`python -c "import yaml..."`) — exit 0 (`YAML valid, jobs: ['lint-and-lock', 'test']`, matrix `['3.11', '3.12']`, `permissions: {'contents': 'read'}`).
- `scripts/ci_check.ps1 -PythonVersion 3.12 -UvPath <uv.exe> -Offline` — exit 0:
  - `uv lock --check --offline` — exit 0, 31 packages resolved.
  - `uv run --locked --offline ruff check app tests` — exit 0, 0 violations.
  - `uv run --locked --offline ruff format --check app tests` — exit 0, 46 files already formatted.
  - `docker compose -f compose.yaml --profile app config -q` — exit 0 (Docker Engine `29.10.1`).
  - `uv run --locked --offline python -m pytest -ra --junitxml=.pytest-ci-report.xml` — exit 0, 124 passed in 24.43s (`total=124 skipped=0 failures=0 errors=0`), 0 leftover containers.
- Note — GitHub-hosted runner execution (including Python 3.11 matrix leg) has not been verified remotely yet because no push to GitHub has occurred.
- Commit — `c6946d3`, merged into `main` via `b90f455` with owner approval. Post-merge verification on `main` via `scripts/ci_check.ps1 -PythonVersion 3.12 -UvPath <uv.exe> -Offline`: exit 0 (`total=124 skipped=0 failures=0 errors=0` in 24.84s, 0 ruff violations, 46 files formatted, 31-package lock check passed).
- Blockers — none.
- Next action — Closed (`DONE`); remote GitHub Actions verification pending future push.
