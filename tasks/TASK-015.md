# TASK-015 — Benchmark Safety & Accuracy
Status: READY | Preferred agent: Codex | Dependencies: 010,012,013

## Scope
Resolve V1-A01 and V1-A06 in [the audit](../docs/AUDIT_V1.md). Exercise the integrated gateway over HTTP with deterministic Mock/Chaos providers. Keep benchmark work isolated from production runtime and TASK-016.

## Allowed writes
`scripts/benchmark/`, `tests/benchmark/`, and this task card only. Use the existing `create_app(..., providers=...)` injection point and benchmark-owned instrumentation. Read gateway and reporting contracts as needed. Changes outside this list require owner approval.

## Acceptance
- Start measured workloads only against an isolated, harness-controlled target instantiated with known mock providers. Refuse arbitrary URL targets and unverified targets before warmup or measured traffic. A loopback address, caller environment, or self-reported response header alone cannot authorize load. Keep integration and smoke results separately labeled and `simulated=true`.
- Count dispatches at actual mock provider entry, including each retry and fallback invocation. Attribute them to the right run and exclude warmup and unrelated traffic. Report zero for auth/rate-limit rejection, cache hits and breaker skips without dispatch. Treat missing measurement evidence as an invalid run.
- Use deterministic expected answers to distinguish correct hits, false hits and false misses. Attribute wrong answers to the layer that served them, including L1 after L2 promotion. Retain raw counts by layer and workload case without emitting credentials or arbitrary prompt text.

## Regression tests
- Prove unknown and live-like loopback targets receive no workload requests. Verify successful runs remain bound to the harness-owned mock gateway even with differently configured env/targets.
- Verify counts for MISS, HIT-L1, HIT-L2, 401, 429, breaker skip, retry plus fallback, and warmup isolation. Use controlled negative cases to exercise both direct L2 error and L1 promotion, with positive and false-miss controls.
- Run `uv run --locked --offline pytest -q tests/benchmark`, Ruff lint/format on the changed Python files and `uv lock --check --offline`. Record exact commands, exit codes, counts and any blockers. Use REVIEW on acceptance. Owner marks DONE after merge.

## Handoff
- Agent / branch — unassigned; suggested branch `task/015-benchmark-hardening`.
- Progress / changed files / test results — planning only; implementation and tests pending.
- Next action — branch from current main when assigned. Can run in parallel with TASK-016.
