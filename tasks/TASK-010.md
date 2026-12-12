# TASK-010 — Gateway integration
Status: BLOCKED | Preferred agent: Codex | Dependencies: 004,005,006,007,008,009
## Scope
Compose full flow, wire readiness, routes and cache promotion; no contract drift.
## Allowed writes
app/main.py, app/api/, tests/integration/; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
All 12 acceptance scenarios pass; L1 skips embedding; route errors safe; full regression passes.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
Agent: unassigned
Branch: —
Progress: none
Tests: not run
Commit: —
Blockers: none recorded
Next action: verify dependencies and implement scope.
