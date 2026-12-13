# TASK-005 — Resilience engine
Status: DONE | Preferred agent: Codex | Dependencies: 003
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
- Progress — The router and per-upstream breaker implement acceptance cases 1–7, including concurrent HALF_OPEN probes and cancellation. During pre-merge review, a stale HTTP 429 was found to apply Retry-After after a successful probe. The generation check now runs before every breaker update under the same lock.
- Policy — Defaults are a 12-second total budget, 4 seconds per attempt, 3 consecutive retryable failures, and a 15-second breaker cooldown. A current-generation 429 skips the primary retry and uses Retry-After or the configured cooldown when unspecified. Exhausted routes yield 503, and exhausted total deadlines yield 504.
- Fix files — `app/resilience/breaker.py`, new `tests/resilience/test_breaker.py`, and this card. Existing tests were kept intact.
- `uv run --locked --offline python -m pytest -q tests/resilience/test_breaker.py` — before the fix, exit 1 with the stale-429 case failing and 3 passing. After the fix, exit 0 with all 4 passing.
- `uv run --locked --offline python -m pytest -q` — exit 0, 33 tests passed.
- `uv run --locked --offline ruff check app tests` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests` — exit 0, 13 files already formatted.
- Commit — `1206f50` adds the resilience engine and `275716f` fixes stale completions. Both were fast-forwarded into `main` with owner approval.
- Blockers — None identified in the follow-up. All tests ran offline.
- Next action — TASK-010 and TASK-012 still require their other dependencies before assignment.
