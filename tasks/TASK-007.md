# TASK-007 — Exact cache and policy
Status: DONE | Preferred agent: Codex | Dependencies: 002
## Scope
Canonical hashing, isolation, TTL, eligibility and curated FAQ policy.
## Allowed writes
app/cache/exact.py, app/cache/policy.py, app/cache/types.py, app/cache/__init__.py, tests/cache/test_exact.py, tests/cache/test_policy.py; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Identical eligible request hits; context/tenant changes miss; TTL and bypass tests pass.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff

- Agent — Codex
- Branch — `task/007-exact-cache`, based on `main` at `ad38167`.
- Progress — Canonical SHA-256 hashing preserves ordered roles and message text, the logical model and generation parameters. The Redis key also scopes by authenticated tenant and user, system prompt, route version and cache policy version. Per-call request IDs are excluded.
- Policy — Cache defaults to OFF. Exact requests need a server-approved fingerprint under the authenticated tenant, an allowed model and temperature zero. Semantic mode validates only explicitly configured single-turn FAQ paraphrases, capped at 32 per intent. No semantic lookup or embedding implementation was added.
- L1 behavior — The read-through helper runs after authentication and rate limiting. A hit returns without invoking its downstream supplier and carries no new upstream token usage. Redis failures bypass the cache. Default TTL is 300 seconds, and an entry cannot outlive its stated expiry.
- Changed files — `app/cache/__init__.py`, `app/cache/exact.py`, `app/cache/policy.py`, `app/cache/types.py`, `tests/cache/test_exact.py`, `tests/cache/test_policy.py`, and this card.
- `uv run --locked --offline python -m pytest -q -r s tests/cache` — exit 0, 11 passed, 0 skipped. Real Redis covered HIT/MISS, tenant and prompt isolation, TTL, malformed entries, and server timeout with mock generation.
- `uv run --locked --offline python -m pytest -q -r s` — exit 0, 118 passed, 0 skipped with Docker Engine 29.10.1.
- `uv run --locked --offline ruff check app tests infra scripts` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests infra scripts` — exit 0, 42 files already formatted.
- `uv lock --check --offline` — exit 0, 31 packages resolved.
- Commit — `671d7f0` fast-forwarded into `main` after cache isolation and policy review. On `main`, 118 pytest tests passed with no skips, both Ruff checks passed, and the 31-package lock checked successfully. Additional local checks confirmed that unapproved opt-ins avoid Redis and a Redis write failure preserves the generated response.
- Blockers — None. No real LLM calls were used.
- Next action — TASK-008 and TASK-012 are ready for assignment.
