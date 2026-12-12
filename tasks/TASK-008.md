# TASK-008 — Local embeddings and L2 cache
Status: BLOCKED | Preferred agent: Codex | Dependencies: 002,007
## Scope
Pinned local model, bounded off-loop inference, filtered cosine search, policy validation, expiry.
## Allowed writes
app/cache/embedding.py, app/cache/semantic.py, tests/cache/test_semantic.py, tests/cache/test_embedding.py; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Approved paraphrase hits; negative/number/intent changes miss; dimension, isolation, TTL tested.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
Agent: unassigned
Branch: —
Progress: none
Tests: not run
Commit: —
Blockers: none recorded
Next action: verify dependencies and implement scope.
