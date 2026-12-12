# TASK-004 — Authentication and rate limit
Status: BLOCKED | Preferred agent: Antigravity | Dependencies: 002
## Scope
API key HMAC, tenant lookup, atomic Redis limiter, fail closed.
## Allowed writes
app/security/, tests/security/, scripts/provision_key.py; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Invalid/revoked keys denied; concurrent quota, expiry, tenant isolation, Redis failure tests pass.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
Agent: unassigned
Branch: —
Progress: none
Tests: not run
Commit: —
Blockers: none recorded
Next action: verify dependencies and implement scope.
