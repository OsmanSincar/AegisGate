# Roadmap / task board
V1 target 29 December 2026; planning estimates, not a guarantee.
Owner updates this board only after assignment/merge.
| ID | Task | Preferred agent | Dependencies | Status |
|---|---|---|---|---|
| 001 | Bootstrap | Codex | — | DONE |
| 002 | Storage and Compose | Antigravity | 001 | DONE |
| 003 | Provider contracts and mock | Codex | 001 | DONE |
| 004 | Authentication and rate limit | Codex | 002 | DONE |
| 005 | Resilience engine | Codex | 003 | DONE |
| 006 | Real provider adapters | Antigravity | 003 | DONE |
| 007 | Exact cache and policy | Codex | 002 | DONE |
| 008 | Local embeddings and L2 cache | Codex | 002,007 | DONE |
| 009 | Metrics | Codex | 002,004 | DONE |
| 010 | Gateway integration | Codex | 004,005,006,007,008,009 | DONE |
| 011 | CI | Antigravity | 002,003 | DONE |
| 012 | Benchmark harness | Codex | 003,005,007 | DONE |
| 013 | V1 validation and measurements | Codex | 010,011,012 | DONE |
| 014 | Release documentation | Antigravity | 013 | DONE |

## V1 Release Hardening

Public release is on hold following the [final audit of `cf84ae9`](AUDIT_V1.md). The original V1 implementation tasks remain DONE.

| ID | Task | Preferred agent | Dependencies | Status |
|---|---|---|---|---|
| 015 | Benchmark Safety & Accuracy | Codex | 010,012,013 | READY |
| 016 | Runtime & Metrics Hardening | Codex | 002,004,005,009,010 | READY |
| 017 | Deployment & Provider Correctness | Codex | 006,010,011,016 | BLOCKED |
| 018 | Final Revalidation | Codex | 015,016,017 | BLOCKED |

TASK-015 and TASK-016 can start in parallel in separate worktrees. TASK-017 can start after TASK-016 merges. TASK-018 starts after all three fixes merge and owns release-facing contract and results updates. The repository remains private pending independent revalidation and explicit owner approval.

## V1.1 technical debt

- V1-A09 (LOW) — Preserve pricing source and effective date for historical metrics, or provide immutable lookup by pricing version. See [audit evidence](AUDIT_V1.md#v1-a09--stored-metrics-omit-pricing-source-and-effective-date). Deferred from the V1 release gate. V2 remains deferred.
