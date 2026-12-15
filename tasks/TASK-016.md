# TASK-016 — Runtime & Metrics Hardening
Status: READY | Preferred agent: Codex | Dependencies: 002,004,005,009,010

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
- Agent / branch — unassigned; suggested branch `task/016-runtime-hardening`.
- Progress / changed files / test results — planning only; implementation and tests pending.
- Next action — branch from current main when assigned. Can run in parallel with TASK-015.
