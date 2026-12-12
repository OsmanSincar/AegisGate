# TASK-006 — Real provider adapters
Status: BLOCKED | Preferred agent: Antigravity | Dependencies: 003
## Scope
Implement HTTP adapters with configurable models; mocked transport tests; no automatic live calls.
## Allowed writes
app/providers/gemini.py, app/providers/groq.py, tests/providers/test_adapters.py; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Response normalization and timeout/429/500 mapping tested; optional smoke instructions.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
Agent: unassigned
Branch: —
Progress: none
Tests: not run
Commit: —
Blockers: none recorded
Next action: verify dependencies and implement scope.
