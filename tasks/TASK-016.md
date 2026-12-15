# TASK-016 — Runtime & Metrics Hardening
Status: DONE | Preferred agent: Codex | Dependencies: 002,004,005,009,010

## Scope
Resolve V1-A02, V1-A04 and V1-A07 in [the audit](../docs/AUDIT_V1.md). Bound metrics work, enforce an ingress deadline and close interrupted startup resources. Preserve tenant isolation and current error envelopes.

## Allowed writes
`app/main.py`, `app/api/{routes,settings}.py`, `app/resilience/router.py`, `app/observability/metrics.py`, `app/storage/{postgres,redis,lifecycle}.py`, new `infra/migrations/0002_metrics_query_indexes.sql` if required, `tests/integration/test_gateway.py`, `tests/observability/test_metrics_integration.py`, `tests/resilience/test_router.py`, new `tests/storage/test_startup_cancellation.py`, and this card. Keep the original migration intact. TASK-017 may touch `routes.py` and `metrics.py` only after this task merges. Other changes require owner approval.

## Acceptance
- Enforce a finite default and maximum metrics window and bounded query time and concurrency. Keep the query authenticated and tenant-scoped. Aggregate counts, latency percentiles and cost/usage totals on PostgreSQL without transferring one result row per historical request. Preserve nearest-rank, simulated and unknown-value semantics. Record the chosen limits and query/index evidence.
- Start a single monotonic budget at chat ingress, covering body read, auth/rate limiting, cache, upstream, and synchronous work required before the reply. Pass only remaining time through retry and fallback. Prevent post-deadline I/O from delaying the reply or producing late cache writes. Retain the normalized 504/error envelope, cancellation propagation, and at-most-once metric recording even when timeout handling has limited budget.
- On interruption during pool opening or Redis startup, close each acquired handle once, clean up partially started dependencies and propagate cancellation. Keep ordinary startup and shutdown behavior.

## Regression tests
- Real PostgreSQL/pgvector fixture coverage for old and boundary records, tenant isolation, aggregation parity and large histories. Exercise bounded concurrent queries and DB timeout/failure handling. Verify new migration replay if used.
- Deterministic ASGI/Router cases for slow body, auth, cache, provider and metrics, remaining-budget retry/fallback, and cancellation without double recording or cache writes.
- Cancel while PostgreSQL open or Redis ping is pending and assert resource cleanup and cancellation propagation. Run relevant integration and resilience tests with real Redis, PostgreSQL/pgvector and ONNX where required, plus Ruff lint/format and `uv lock --check --offline`. Record exact commands, exit codes, pass/skip counts and blockers. Use REVIEW on acceptance. Owner marks DONE after merge.

## Handoff
- Agent / branch — Codex, `task/016-runtime-hardening` from `15605d8`.
- Changed files — Gateway and lifespan (`app/api/routes.py`, `app/main.py`), Router budget (`app/resilience/router.py`), PostgreSQL aggregates (`app/observability/metrics.py`), storage startup (`app/storage/{lifecycle,postgres,redis}.py`), and regression tests in `tests/integration/test_gateway.py`, `tests/observability/test_metrics_integration.py`, `tests/resilience/test_router.py` and `tests/storage/test_startup_cancellation.py`.
- V1-A02 — Default metrics window 24 hours, maximum 7 days, two concurrent summaries per gateway, 2-second client/server query limit and PostgreSQL `work_mem` set to 4 MB for summary transactions. SQL returns one aggregate row. Real PostgreSQL coverage verifies inclusive boundaries, tenant isolation, nearest-rank percentiles on 10,001 in-window rows, and `EXPLAIN` with sequential scans disabled to verify eligibility of the existing `idx_request_metrics_tenant_created_at` index (no migration needed). A real lock test verifies admission rejection, timeout and recovery.
- V1-A04 — Monotonic ingress deadline with a telemetry tail capped at 50 ms and half the configured budget. Forward the remaining request budget to the Router, cancel stalled work, and drain slow driver cancellation cleanup at shutdown. Metrics use only remaining time and drop safely on expiry. Tests cover stalled request phases, external cancellation, slow cancellation cleanup, cache writes, and retry/fallback budgets. The existing 50 ms regression passed after checking early Windows selector wakes against a high-resolution monotonic clock.
- V1-A07 — Cancelled PostgreSQL open or Redis ping closes provisional handles. Interrupted startup also releases resources opened earlier, including when migration is interrupted. Tests verify cancellation propagation and one close per handle.
- `python -B -m pytest -q -r s --tb=short -p no:cacheprovider` — exit 0, 205 passed in 102.23s, zero skipped on Windows Python 3.12.0. Real local Redis, PostgreSQL/pgvector and pinned CPU ONNX used. Upstreams were deterministic mocks.
- `python -m ruff check --no-cache app tests infra scripts` and `python -m ruff format --no-cache --check app tests infra scripts` — exit 0, 72 files formatted. `uv lock --check --offline` (0.13.15) — exit 0, 78 packages. `git diff --check` — exit 0.
- Limits — A write already submitted to a storage server before cancellation may complete on that server. Cancelled requests do not retry writes.
- Next action — Closed after owner-approved merge.

### Repeated cancellation follow-up

- Baseline — `1d2cb08` on `task/016-runtime-hardening`. Three added real-service regressions reproduced PostgreSQL and Redis connections surviving interrupted cleanup and a concurrent shutdown returning early.
- Fixed — `app/storage/{postgres,redis,lifecycle}.py` retain provisional and active handles through close. Each cleanup has a retained task, all shutdown callers join it, and caller cancellation propagates after cleanup even when repeated. PostgreSQL uses its bounded worker join and Redis uses the configured socket disconnect timeout. Shutdown can be called again after completion.
- Regression coverage — `tests/storage/test_startup_cancellation.py` pauses real PostgreSQL pool shutdown and Redis client close, cancels again while cleanup is running, releases the barrier, and verifies that the captured connections are closed. Redis coverage also verifies concurrent shutdown waits for the same cleanup. The existing startup, Router and metrics tests were preserved.
- `python -B -m pytest -q -r s --tb=short -p no:cacheprovider` — exit 0, 208 passed in 89.56s, zero skipped. Real PostgreSQL/pgvector, Redis and local pinned ONNX were used with mock upstreams. Targeted startup, Router and metrics run — 34 passed.
- `python -m ruff check --no-cache app tests infra scripts` and `python -m ruff format --no-cache --check app tests infra scripts` — exit 0, 72 files formatted. `uv lock --check --offline` — exit 0, 78 packages. `git diff --check` — exit 0.

### Startup and shutdown coordination follow-up

- Baseline — `b6dc7b9` on `task/016-runtime-hardening`. The audit reproduced real PostgreSQL and Redis connections opened after overlapping shutdown had already dropped their handles.
- Fixed — `app/storage/{postgres,redis,lifecycle}.py` use the same startup/shutdown coordinator at manager and driver level. Startup calls serialize, and already-ready stores are reused. Shutdown interrupts the active acquisition, invalidates queued startups, and waits for acquisition and rollback before releasing resources. New startup calls during shutdown receive a controlled error and may retry after shutdown. Concurrent shutdown callers share the close task. Driver timeout configuration is unchanged.
- Regression coverage — `tests/storage/test_startup_cancellation.py` exercises manager and direct-store shutdown during real PostgreSQL/Redis acquisition, connections that finish opening despite interruption, startup during shutdown, concurrent and repeated startup/shutdown, interrupted migrations, partial startup failure and retry, and retained ownership when cleanup itself fails. The previous repeated cancellation tests remain intact.
- `python -B -m pytest -q -r s --tb=short -p no:cacheprovider` — exit 0, 218 passed in 90.99s, zero skipped. Real PostgreSQL/pgvector, Redis and pinned CPU ONNX were used with mock upstreams. Targeted lifecycle run — 16 passed.
- `python -m ruff check --no-cache app tests infra scripts` and `python -m ruff format --no-cache --check app tests infra scripts` — exit 0, 72 files formatted. `uv lock --check --offline` — exit 0, 78 packages. `git diff --check` — exit 0.

### Merge verification

- Final lifecycle review — 16 targeted tests passed, including both previous release blockers against real PostgreSQL and Redis.
- Merged into `main` at `d9a75c1` from `1c0462e` and `3f215f5`. TASK-015 benchmark code and tests are unchanged.
- `scripts/ci_check.ps1 -PythonVersion 3.12 -Offline` — 223 passed in 112.74s, zero skipped. Real PostgreSQL/pgvector, Redis, pinned ONNX and Locust ran. Compose, the 78-package lock and Ruff lint/format across 75 files passed.
