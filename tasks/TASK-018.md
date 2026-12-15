# TASK-018 — Final Revalidation
Status: BLOCKED | Preferred agent: Codex | Dependencies: 015,016,017

## Scope
Independently verify integrated fixes for V1-A01 through V1-A08 in [the audit](../docs/AUDIT_V1.md). Reproduce benchmarks and validate release documentation and CI. V1-A09 remains V1.1 technical debt.

## Allowed writes
`README.md`, `docs/CONTRACTS.md`, `docs/results/`, `docs/AUDIT_V1.md` for verification evidence, and this card only. Preserve the baseline artifacts in `docs/results/raw/` and write corrected raw output under `docs/results/hardening/raw/`. Record defects and return them to the owner of the affected task for a separate fix. Other changes require owner approval.

## Acceptance
- Recheck every HIGH and MEDIUM finding against the integrated candidate commit. Record reproduction commands, observations and pass/fail for each audit ID. Review auth, tenant/cache isolation, quotas, error behavior, cancellation, lifecycle, cost accounting, CI and secret hygiene. An unresolved regression or unverified required check keeps the release gate closed.
- Repeat measured runs against the real gateway using real PostgreSQL/pgvector, Redis and pinned CPU ONNX with deterministic Mock/Chaos upstreams and TASK-015’s fail-closed harness. Record commit, environment, workload, repetitions, warmup and measured samples, failures, actual dispatches, false hits by cache layer, and latency/throughput. Keep `simulated=true` and avoid claims of live latency or real savings.
- Update README setup and performance tables from corrected outputs. Update normative contracts to match tested runtime limits, deadline and provider behavior. Cross-check every published figure against the candidate raw artifacts and keep baseline and corrected results clearly labeled.
- Run the full local CI checks and verify the required GitHub Actions matrix on the exact candidate, including authenticated container smoke, lock, Ruff lint/format and full pytest with real storage and ONNX. Require zero unexpected skips and zero skipped required integrations. Verify no secrets or model binaries are tracked. Remote CI evidence must come from an owner-authorized run. With evidence missing, record the blocker and keep public release on hold.

## Regression checks
- Re-run the deterministic regressions of TASK-015 through TASK-017 plus the full suite. Compare repeated benchmark outputs and verify baseline/corrected artifact links and labels. Record commands, exit codes, counts, candidate SHA and CI run references. No live API calls. Move to REVIEW only when acceptance passes. Owner marks DONE and decides release after merge.

## Handoff
- Agent / branch — unassigned; suggested branch `task/018-final-revalidation`.
- Progress / changed files / test results — planning only; verification pending.
- Next action — branch from current main after TASK-015, TASK-016 and TASK-017 merge.
