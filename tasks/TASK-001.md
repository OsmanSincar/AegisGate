# TASK-001 — Bootstrap
Status: READY | Preferred agent: Codex | Dependencies: —
## Scope
FastAPI skeleton, config, lint/test commands, dependency selection; no live providers.
## Allowed writes
pyproject.toml, dependency lock, app/main.py, app/config.py, app/__init__.py, tests/test_health.py, .gitignore, .env.example; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Liveness test passes; clean dependency install; no secrets; exact commands documented.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
Agent: unassigned
Branch: —
Progress: none
Tests: not run
Commit: —
Blockers: none recorded
Next action: verify dependencies and implement scope.
