# TASK-005 — Resilience engine
Status: REVIEW | Preferred agent: Codex | Dependencies: 003
## Scope
Bounded deadline, retry, fallback, breaker state machine and cancellation.
## Allowed writes
app/resilience/, tests/resilience/; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Acceptance matrix 1–7 passes including concurrent half-open and cancellation.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff

- Agent — Codex
- Branch — `task/005-resilience`, based on `main` at `baf5c09`.
- Progress — Added a per-upstream breaker and router using the existing provider protocol. Verified acceptance cases 1–7, concurrent HALF_OPEN probes, and cancellation. Provider code and shared contracts were left unchanged.
- Policy — Defaults are a 12-second total budget, 4 seconds per attempt, 3 consecutive retryable failures, and a 15-second breaker cooldown. A 429 skips the primary retry and uses the provider's Retry-After or the configured cooldown when unspecified. Exhausted routes yield a controlled 503; an exhausted total deadline yields 504.
- Changed files — `app/resilience/__init__.py`, `app/resilience/breaker.py`, `app/resilience/router.py`, `tests/resilience/test_router.py`, and this card.
- `uv sync --locked --offline --python 3.12` — exit 0, 24 packages installed from cache.
- `uv run --locked --offline python -m pytest -q tests/resilience` — exit 0, 16 tests passed.
- `uv run --locked --offline python -m pytest -q` — exit 0, 29 tests passed.
- `uv run --locked --offline ruff check app tests` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests` — exit 0, 12 files already formatted.
- Commit — TASK-005 resilience commit on `task/005-resilience`, containing this handoff.
- Blockers — None. Tests used local providers, injected time, and asyncio synchronization.
- Next action — Owner reviews the resilience commit.
