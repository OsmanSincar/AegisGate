# TASK-004 — Authentication and rate limit
Status: DONE | Preferred agent: Codex | Dependencies: 002
## Scope
API key HMAC, tenant lookup, atomic Redis limiter, fail closed.
## Allowed writes
app/security/, tests/security/, scripts/provision_key.py; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Invalid/revoked keys denied; concurrent quota, expiry, tenant isolation, Redis failure tests pass.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff

- Agent — Codex
- Branch — `task/004-auth`, based on `main` at `6fddb2c`.
- Progress — AuthService looks up an HMAC-SHA256 digest in PostgreSQL, denies invalid, inactive and revoked keys and inactive tenants, and derives tenant and key scope from the stored record. Models are configured per tenant and default to an empty allowlist. See [Python HMAC documentation](https://docs.python.org/3/library/hmac.html#hmac.compare_digest).
- Rate policy — Each authenticated tenant has one Redis counter per configured window duration, shared across keys and limiter instances. The first allowed request starts the fixed TTL. Requests on either side of expiry can consume two quotas in quick succession. Redis errors, malformed results and timeouts fail closed. See [Redis INCR](https://redis.io/docs/latest/commands/incr/).
- Provisioning — Run `uv run --locked python -m scripts.provision_key --tenant-id TENANT_UUID` in an interactive terminal for an existing active tenant, with storage configured and `AEGISGATE_API_KEY_HMAC_SECRET` supplied securely in the environment (at least 32 bytes). The raw credential is displayed once, after the transaction, while PostgreSQL stores only its digest.
- Changed files — `app/security/__init__.py`, `app/security/auth.py`, `app/security/rate_limit.py`, `scripts/provision_key.py`, `tests/security/__init__.py`, `tests/security/test_security_integration.py`, and this card.
- `uv lock --check --offline` — exit 0, 31 packages resolved.
- `uv run --locked --offline python -m pytest -q -r s tests/security` — exit 0, 5 passed and 0 skipped with Docker Engine 29.10.1 and isolated PostgreSQL and Redis. Concurrent requests from two clients admitted exactly 7 of 40 for the first tenant, while all 4 for the second tenant were accepted.
- `uv run --locked --offline python -m pytest -q -r s` — exit 0, 107 passed and 0 skipped.
- `uv run --locked --offline ruff check app tests infra scripts` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests infra scripts` — exit 0, 36 files already formatted.
- `uv run --locked --offline python -m scripts.provision_key --help` — exit 0.
- Commit — `23759bd` fast-forwarded into `main` after security review. On `main`, 107 pytest tests passed with no skips, both Ruff checks passed, and the 31-package lock checked successfully.
- Blockers — None. The gateway will consume the security services during integration.
- Next action — TASK-009 is ready for assignment.
