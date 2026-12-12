# TASK-011 — CI
Status: BLOCKED | Preferred agent: Antigravity | Dependencies: 002,003
## Scope
CI lint/unit/integration with isolated services; no paid calls.
## Allowed writes
.github/workflows/, scripts/ci_check.ps1; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
CI config valid; local equivalent commands pass; secrets absent.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
Agent: unassigned
Branch: —
Progress: none
Tests: not run
Commit: —
Blockers: none recorded
Next action: verify dependencies and implement scope.
