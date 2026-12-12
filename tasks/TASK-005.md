# TASK-005 — Resilience engine
Status: BLOCKED | Preferred agent: Codex | Dependencies: 003
## Scope
Bounded deadline, retry, fallback, breaker state machine and cancellation.
## Allowed writes
app/resilience/, tests/resilience/; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Acceptance matrix 1–7 passes including concurrent half-open and cancellation.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
Agent: unassigned
Branch: —
Progress: none
Tests: not run
Commit: —
Blockers: none recorded
Next action: verify dependencies and implement scope.
