# TASK-003 — Provider contracts and mock
Status: REVIEW | Preferred agent: Codex | Dependencies: 001
## Scope
Implement provider request/response/error contracts and deterministic mock/chaos provider.
## Allowed writes
app/providers/base.py, app/providers/mock.py, app/providers/__init__.py, tests/providers/test_mock.py; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Scripted success, 500, 429, timeout and cancellation tests pass; no network.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff

- Agent — Codex
- Branch — `task/003-providers`
- Progress — Added the async provider protocol, immutable request/messages, normalized response/usage and errors, and a deterministic mock. The mock consumes one step per started attempt, accepts an injected sleep, enforces the attempt budget, and propagates cancellation.
- Changed files — `app/providers/base.py`, `app/providers/mock.py`, `app/providers/__init__.py`, `tests/providers/test_mock.py`, and this card.
- `uv sync --locked --offline --python 3.12` — exit 0, 24 packages installed from cache into the worktree environment.
- `uv run --locked --offline python -m pytest -q tests/providers/test_mock.py` — exit 0, 11 tests passed. Covers success, HTTP 500, HTTP 429 with and without Retry-After, scripted timeout, attempt budget, cancellation, and message immutability.
- `uv run --locked --offline python -m pytest -q` — exit 0, 13 tests passed.
- `uv run --locked --offline ruff check app tests` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests` — exit 0, 8 files already formatted.
- Commit — TASK-003 provider and mock commit on `task/003-providers`, containing this handoff.
- Blockers — None. All verification was offline.
- Next action — Owner reviews the provider and mock commit.
