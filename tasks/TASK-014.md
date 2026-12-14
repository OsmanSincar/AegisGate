# TASK-014 — Release documentation
Status: DONE | Preferred agent: Antigravity | Dependencies: 013
## Scope
English README, setup, architecture, actual performance and known limits.
## Allowed writes
README.md, docs/results/summary.md; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Fresh setup instructions verified; results linked; no unverified claims; owner decides release.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff
- Agent — Antigravity
- Branch — `task/014-release` (branched from `main` at `dacc420`)
- Progress — Wrote English `README.md` (problem statement, stack, Mermaid architecture/request flow, Quick Start, pinned ONNX model download + exact SHA-256 verification, Docker Compose usage, environment variables & `AEGISGATE_GATEWAY_CONFIG` example, `curl` API examples, security/resilience/cache policies, measured simulated benchmark results sourced from `docs/results/V1_VALIDATION_REPORT.md` & `docs/results/raw/*.json`, reproduction commands, known limitations, and explicit status of unexecuted external checks) and `docs/results/summary.md`.
- Pre-release checks:
  - `Dockerfile` gateway image build & run via `docker compose -f compose.yaml -p aegisgate_t014_docker --profile app up -d --build --wait postgres redis gateway` -> exit 0, all 3 containers `Healthy`; `GET /health/live` -> `{"status":"ok"}`, `GET /health/ready` -> `{"status":"ready","dependencies":{"postgres":"ok","redis":"ok"}}`; cleaned up via `down -v --remove-orphans --rmi local`.
  - Tracked-file hygiene audit -> 0 `.onnx`, `models/`, `.env`, local absolute paths, API keys, or private keys in tracked files; `.env.example` (`AEGISGATE_APP_NAME=AegisGate`) and `.gitignore` verified clean.
  - Version consistency verified across `pyproject.toml` (`0.1.0`, `requires-python >=3.11`), `Dockerfile` (`python:3.12-slim`, `uv==0.13.15`), `compose.yaml` (`pgvector/pgvector:pg16`, `redis:7-alpine`), and `.github/workflows/ci.yml` (`uv==0.13.15`, matrix `3.11`/`3.12`).
- Changed files — `README.md`, `docs/results/summary.md`, `tasks/TASK-014.md`.
- `scripts/ci_check.ps1 -PythonVersion 3.12 -UvPath <uv.exe> -Offline` (with `AEGISGATE_TEST_MODEL_DIR`, clean `.venv` install of 74 packages) — exit 0, `191 passed in 89.87s` (`total=191 skipped=0 failures=0 errors=0`), 0 leftover containers.
- `uv run --locked --offline ruff check app tests infra scripts` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests infra scripts` — exit 0, 71 files already formatted.
- `uv lock --check --offline` — exit 0, 78 packages resolved.
- Explicit open items documented — Live Gemini/Groq opt-in smoke tests not executed, remote GitHub Actions CI run pending push, Python 3.11 verified on the 127-test non-Docker unit subset (full 191-test Compose/ONNX suite verified on CPython `3.12.0`).
- Commit — `38c6451`, merged into `main` via `b72a992` with owner approval. Final post-merge verification on `main`: `scripts/ci_check.ps1 -PythonVersion 3.12 -UvPath <uv.exe> -Offline` with `AEGISGATE_TEST_MODEL_DIR` -> exit 0 (`191 passed in 81.90s`, `skipped=0`), `ruff check/format app tests infra scripts` (exit 0, 0 violations, 71 files), `uv lock --check --offline` (exit 0, 78 packages), full Git history secret scan clean, and `README.md` vs `docs/results/raw/*.json` consistency verified.
- Blockers — none.
- Next action — Closed (`DONE`); all 14/14 V1 tasks complete. Owner decides remote push / release.
