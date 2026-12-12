# TASK-012 — Benchmark harness
Status: BLOCKED | Preferred agent: Antigravity | Dependencies: 003,005,007
## Scope
Locust scenarios and deterministic local mock workload; fail closed for live endpoints.
## Allowed writes
scripts/benchmark/, tests/benchmark/; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Reproducible config, warmup, workload and output; no external calls; smoke harness tested.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
Agent: unassigned
Branch: —
Progress: none
Tests: not run
Commit: —
Blockers: none recorded
Next action: verify dependencies and implement scope.
