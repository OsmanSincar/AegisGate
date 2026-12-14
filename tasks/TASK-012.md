# TASK-012 — Benchmark harness
Status: REVIEW | Preferred agent: Codex | Dependencies: 003,005,007
## Scope
Locust scenarios and deterministic local mock workload; fail closed for live endpoints.
## Allowed writes
scripts/benchmark/, tests/benchmark/; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Reproducible config, warmup, workload and output; no external calls; smoke harness tested.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
- Agent — Antigravity
- Branch — `task/012-benchmark` (branched from `main` at `9ae1c3e`)
- Progress — Added `locust>=2.32,<3` to `[dependency-groups] dev` in `pyproject.toml` and locked in `uv.lock` with owner approval (no unrelated package upgrades). Implemented `scripts/benchmark/` (`safety.py`, `config.py`, `workloads.py`, `report.py`, `local_mock_server.py`, `locustfile.py`, `runner.py`, `__init__.py`) covering all five required scenarios (`cache_off`, `l1_exact`, `l2_semantic` with negative/ambiguous/negated/number-changed false-hit controls, `chaos_fallback`, `concurrent_rate_limit`, plus `mixed`), fail-closed live-endpoint/key guard, warmup vs measured split, p50/p95/p99/RPS/error-rate/cache-hit-rate JSON & Markdown reporting with redacted API keys and `simulated=True` labeling, and a loopback `LocalMockGatewayServer` smoke target using real `MockProvider` + `Router`.
- Changed files — `pyproject.toml`, `uv.lock`, `scripts/benchmark/__init__.py`, `scripts/benchmark/safety.py`, `scripts/benchmark/config.py`, `scripts/benchmark/workloads.py`, `scripts/benchmark/report.py`, `scripts/benchmark/local_mock_server.py`, `scripts/benchmark/locustfile.py`, `scripts/benchmark/runner.py`, `tests/benchmark/__init__.py`, `tests/benchmark/test_benchmark_safety_and_workloads.py`, `tests/benchmark/test_benchmark_smoke.py`, `tasks/TASK-012.md`.
- `uv lock --check --offline` — exit 0, 62 packages resolved (60 installed in Windows Python 3.12.0 venv).
- `uv run --locked --offline ruff check app tests scripts/benchmark` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests` — exit 0, 49 files already formatted (`scripts/benchmark` also 0 changes).
- `scripts/ci_check.ps1 -PythonVersion 3.12 -UvPath <uv.exe> -Offline` — exit 0, `149 passed in 42.32s` (`total=149 skipped=0 failures=0 errors=0`, including 25 new benchmark unit & headless Locust smoke tests).
- Scope note — Because TASK-008 (ONNX embeddings/L2) and TASK-010 (gateway HTTP integration) are not yet merged, smoke tests target `LocalMockGatewayServer` (`target_type="local_mock_harness"`, `simulated=True`); real end-to-end gateway benchmark measurements remain scoped to TASK-013.
- Commit — recorded on `task/012-benchmark` HEAD (see branch log).
- Blockers — none for TASK-012 harness acceptance; full end-to-end gateway measurement waits for TASK-008 + TASK-010 (TASK-013).
- Next action — Owner review and merge `task/012-benchmark` into `main`, then update `docs/STATUS.md` and `docs/ROADMAP.md`.
