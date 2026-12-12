# TASK-001 — Bootstrap
Status: REVIEW | Preferred agent: Codex | Dependencies: —
## Scope
FastAPI skeleton, config, lint/test commands, dependency selection; no live providers.
## Allowed writes
pyproject.toml, dependency lock, app/main.py, app/config.py, app/__init__.py, tests/test_health.py, .gitignore, .env.example; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Liveness test passes; clean dependency install; no secrets; exact commands documented.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Bootstrap commands

Use Python 3.11 or newer and uv. Verification used Python 3.12.0 and uv 0.13.15. Run from the repository root.

```powershell
python -m pip install uv==0.13.15
uv sync --locked --default-index https://pypi.org/simple --python 3.12
uv lock --check --offline
uv run --locked --offline python -m pytest -q
uv run --locked --offline ruff check app tests
uv run --locked --offline ruff format --check app tests
uv run --locked --offline uvicorn app.main:app --host 127.0.0.1 --port 8000
```

`GET /health/live` returns HTTP 200 and `{"status":"ok"}` without credentials. To override the application title, set `AEGISGATE_APP_NAME` in the process environment or copy `.env.example` to `.env` and add `--env-file .env` before `uvicorn` in the last command.

FastAPI and Pydantic provide the ASGI application and typed settings. Uvicorn runs the service. The development group uses HTTPX's in-process ASGI transport, pytest and Ruff. `uv.lock` pins direct and transitive package versions.

## Handoff

- Agent — Codex
- Branch — `task/001-bootstrap`
- Progress — FastAPI liveness, typed configuration, lockfile and test/lint setup ready for owner review. `.env.example` contains only the default application name.
- Changed files — `pyproject.toml`, `uv.lock`, `app/__init__.py`, `app/config.py`, `app/main.py`, `tests/test_health.py`, `.env.example` and this task card.
- `uv lock --default-index https://pypi.org/simple` — exit 0, 25 packages resolved.
- `uv sync --locked --default-index https://pypi.org/simple --python 3.12` — exit 0, 24 packages installed into a new Windows environment.
- `uv lock --check --offline` — exit 0, lock verified against the project.
- `uv run --locked --offline python -m pytest -q` — exit 0, 2 passed.
- `uv run --locked --offline ruff check app tests` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests` — exit 0, 4 files already formatted.
- Commit — TASK-001 bootstrap commit on `task/001-bootstrap`, containing this handoff.
- Blockers — None within TASK-001.
- Next action — Owner reviews the bootstrap commit.
