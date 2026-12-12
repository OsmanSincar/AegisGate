# TASK-007 — Exact cache and policy
Status: BLOCKED | Preferred agent: Codex | Dependencies: 002
## Scope
Canonical hashing, isolation, TTL, eligibility and curated FAQ policy.
## Allowed writes
app/cache/exact.py, app/cache/policy.py, app/cache/types.py, app/cache/__init__.py, tests/cache/test_exact.py, tests/cache/test_policy.py; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Identical eligible request hits; context/tenant changes miss; TTL and bypass tests pass.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
Agent: unassigned
Branch: —
Progress: none
Tests: not run
Commit: —
Blockers: none recorded
Next action: verify dependencies and implement scope.
