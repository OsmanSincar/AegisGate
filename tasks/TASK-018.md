# TASK-018 — Final Revalidation
Status: DONE | Preferred agent: Codex | Dependencies: 015,016,017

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

- Branch `task/018-final-revalidation`, advanced from `7897f46` to candidate `534a98f` after TASK-015's listener binding fix `e39c8cd` merged.
- Verified V1-A01–A08 with the local reproduction matrix in [the validation report](../docs/results/hardening/VALIDATION_REPORT.md). Corrected reports, separate raw data and a reproduction script are in [hardening results](../docs/results/hardening/). Baseline raw files and V1-A09 technical debt are preserved.
- `scripts/ci_check.ps1 -PythonVersion 3.12 -Offline` returned 0. 246 passed in 162.62 s, zero skipped, failed or errored. Ruff, format, Compose, lock, pinned hashes and the Git history pattern scan passed.
- Release candidate — The owner accepted the local evidence. Release candidate `dcae339` passed lint, format, lock, Compose and the Python 3.11/3.12 integration matrix in [GitHub Actions CI](https://github.com/OsmanSincar/AegisGate/actions/runs/49568457868). Public release requires a separate owner decision. Both Python jobs reported 247 tests, with zero skips, failures or errors.
- Next action — The owner decides publication after CI also verifies this status commit. No live provider calls were made.

### Python 3.11 CI follow-up

- [Run 49565655987](https://github.com/OsmanSincar/AegisGate/actions/runs/49565655987) returned the expected HTTP 504 but exhausted the best-effort metrics budget before a row could be recorded. The former test required that row.
- Test-only fix `dcae339` keeps the 50 ms budget and uses a controlled monotonic clock. One case checks PostgreSQL persistence. The other exhausts the budget in a stalled writer and checks cancellation, no row and exactly one drop. Both cases assert HTTP 504 and exactly one provider attempt.
- Targeted regression run passed 14 tests. Full local CI passed 247 tests with zero skipped, failures or errors. The runtime code, providers and benchmark data are unchanged.
