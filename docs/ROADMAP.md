# Roadmap / task board
V1 target 29 December 2026; planning estimates, not a guarantee.
Owner updates this board only after assignment/merge. All tasks initially not started.
| ID | Task | Preferred agent | Dependencies | Status |
|---|---|---|---|---|
| 001 | Bootstrap | Codex | — | READY |
| 002 | Storage and Compose | Antigravity | 001 | BLOCKED |
| 003 | Provider contracts and mock | Codex | 001 | BLOCKED |
| 004 | Authentication and rate limit | Antigravity | 002 | BLOCKED |
| 005 | Resilience engine | Codex | 003 | BLOCKED |
| 006 | Real provider adapters | Antigravity | 003 | BLOCKED |
| 007 | Exact cache and policy | Codex | 002 | BLOCKED |
| 008 | Local embeddings and L2 cache | Codex | 002,007 | BLOCKED |
| 009 | Metrics | Antigravity | 002,004 | BLOCKED |
| 010 | Gateway integration | Codex | 004,005,006,007,008,009 | BLOCKED |
| 011 | CI | Antigravity | 002,003 | BLOCKED |
| 012 | Benchmark harness | Antigravity | 003,005,007 | BLOCKED |
| 013 | V1 validation and measurements | Codex | 010,011,012 | BLOCKED |
| 014 | Release documentation | Antigravity | 013 | BLOCKED |

Suggested waves: 001; 002+003; 004+005 (006 when free); 007+009/011; 008+012; 010; 013; 014. Assign only dependency-ready tasks, not necessarily preferred agent. V2 deferred. If schedule slips, release a clearly labeled partial MVP rather than claim incomplete V1.
