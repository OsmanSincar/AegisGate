# TASK-003 — Provider contracts and mock
Status: BLOCKED | Preferred agent: Codex | Dependencies: 001
## Scope
Implement provider request/response/error contracts and deterministic mock/chaos provider.
## Allowed writes
app/providers/base.py, app/providers/mock.py, app/providers/__init__.py, tests/providers/test_mock.py; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Scripted success, 500, 429, timeout and cancellation tests pass; no network.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
Agent: unassigned
Branch: —
Progress: none
Tests: not run
Commit: —
Blockers: none recorded
Next action: verify dependencies and implement scope.
