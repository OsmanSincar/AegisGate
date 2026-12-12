# TASK-013 — V1 validation and measurements
Status: BLOCKED | Preferred agent: Codex | Dependencies: 010,011,012
## Scope
Run complete test matrix and repeated benchmarks; opt-in live smoke only with owner approval and configured credentials.
## Allowed writes
tests/e2e/, docs/results/; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Raw results and environment recorded; simulated vs real clearly separated; failures documented; no fabricated results.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
Agent: unassigned
Branch: —
Progress: none
Tests: not run
Commit: —
Blockers: none recorded
Next action: verify dependencies and implement scope.
