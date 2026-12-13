# TASK-002 — Storage and Compose
Status: REVIEW | Preferred agent: Antigravity | Dependencies: 001
## Scope
Redis/PostgreSQL lifecycle, schema and migrations, readiness helper; select verified ONNX vector dimension with owner before migration.
## Allowed writes
infra/, compose.yaml, Dockerfile, app/storage/, tests/storage/; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Compose isolated project starts; migrations reproducible; DB/Redis integration tests pass; readiness fails safely.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
- Agent — Antigravity
- Branch — `task/002-storage`
- Progress — Verified `intfloat/multilingual-e5-small` dimension `D = 384` (`hidden_size: 384` in model `config.json`) with owner approval; implemented isolated Docker Compose (`pgvector/pgvector:pg16`, `redis:7-alpine`, optional `app` gateway profile without fixed `container_name`) and `Dockerfile`; added versioned `0001_initial_schema.sql` (`tenants`, `api_keys`, `semantic_entries` with `vector(384)` and composite scope/expiry B-tree index, `request_metrics`), checksum-tracked advisory-locked migration runner, bounded expired semantic entry cleanup (`infra/apply_migrations.py`, `infra/cleanup_expired.py`), async PostgreSQL/Redis lifecycle + Windows-compatible selector event loop helper, collision-safe Redis key builders with mandatory TTL, and secret-safe concurrent readiness helper. Owner approved `pyproject.toml` and `uv.lock` updates for `psycopg[binary,pool]>=3.2,<4` and `redis>=5.2,<8`.
- Changed files — `pyproject.toml`, `uv.lock`, `compose.yaml`, `Dockerfile`, `infra/migrations/0001_initial_schema.sql`, `infra/apply_migrations.py`, `infra/cleanup_expired.py`, `app/storage/__init__.py`, `app/storage/config.py`, `app/storage/runtime.py`, `app/storage/postgres.py`, `app/storage/redis.py`, `app/storage/migrations.py`, `app/storage/cleanup.py`, `app/storage/readiness.py`, `app/storage/lifecycle.py`, `tests/storage/__init__.py`, `tests/storage/test_readiness_and_keys.py`, `tests/storage/test_storage_integration.py`, `tasks/TASK-002.md`.
- `uv lock --check --offline` — exit 0 (31 packages resolved, 29 installed in Windows Python 3.12.0 venv).
- `uv run --locked --offline python -m pytest -q` — exit 0, 9 passed (2 health + 4 storage unit + 3 isolated Docker Compose PostgreSQL/pgvector & Redis integration tests).
- `uv run --locked --offline ruff check app tests` — exit 0, 0 violations (`ruff check app tests infra` also exit 0, 0 violations).
- `uv run --locked --offline ruff format --check app tests` — exit 0, 16 files already formatted (`ruff format --check app tests infra` exit 0, 18 files formatted).
- `docker compose -f compose.yaml --profile app config -q` — exit 0.
- Commit — recorded on `task/002-storage` HEAD (see branch log).
- Blockers — none. ONNX model loading/inference remains deferred to TASK-008 as scoped.
- Next action — Owner review and merge `task/002-storage` into `main`, then update `docs/STATUS.md` and `docs/ROADMAP.md`.
