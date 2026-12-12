# TASK-002 — Storage and Compose
Status: BLOCKED | Preferred agent: Antigravity | Dependencies: 001
## Scope
Redis/PostgreSQL lifecycle, schema and migrations, readiness helper; select verified ONNX vector dimension with owner before migration.
## Allowed writes
infra/, compose.yaml, Dockerfile, app/storage/, tests/storage/; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Compose isolated project starts; migrations reproducible; DB/Redis integration tests pass; readiness fails safely.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
Agent: unassigned
Branch: —
Progress: none
Tests: not run
Commit: —
Blockers: none recorded
Next action: verify dependencies and implement scope.
