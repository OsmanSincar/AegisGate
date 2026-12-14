# TASK-008 — Local embeddings and L2 cache
Status: DONE | Preferred agent: Codex | Dependencies: 002,007
## Scope
Pinned local model, bounded off-loop inference, filtered cosine search, policy validation, expiry.
## Allowed writes
app/cache/embedding.py, app/cache/semantic.py, tests/cache/test_semantic.py, tests/cache/test_embedding.py; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Approved paraphrase hits; negative/number/intent changes miss; dimension, isolation, TTL tested.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Local model setup

Download the official CPU-compatible `onnx/model.onnx` and `tokenizer.json` from [intfloat/multilingual-e5-small at ccc66d3](https://huggingface.co/intfloat/multilingual-e5-small/tree/ccc66d3bcd826f577e26b9a4072cc5fe3a7ad6a3). Place them under ignored `models/multilingual-e5-small/` as `model.onnx` and `tokenizer.json`. The loader checks both SHA-256 digests before opening the session. Set `AEGISGATE_TEST_MODEL_DIR` to an existing artifact directory to reuse assets across worktrees. Tests perform no model downloads.

```powershell
$modelDir = 'models/multilingual-e5-small'
$revision = 'ccc66d3bcd826f577e26b9a4072cc5fe3a7ad6a3'
$base = "https://huggingface.co/intfloat/multilingual-e5-small/resolve/$revision"
New-Item -ItemType Directory -Force -Path $modelDir | Out-Null
curl.exe --fail --location --output "$modelDir/model.onnx" "$base/onnx/model.onnx"
curl.exe --fail --location --output "$modelDir/tokenizer.json" "$base/tokenizer.json"
```

## Handoff

- Agent — Codex
- Branch — `task/008-semantic-cache`, based on `main` at `28cdba3`.
- Progress — One reusable ONNX CPU session per service instance. Inference runs off the event loop with bounded concurrency, masked mean pooling and 384-dimensional L2-normalized vectors. Timed-out or cancelled requests retain their worker slot until the inference exits. See the [model card](https://huggingface.co/intfloat/multilingual-e5-small).
- Cache policy — Exact L1 runs first. A semantic request needs an approved single-turn FAQ fingerprint. pgvector filters tenant, user, context, intent, model revision and expiry before ranking. The default cosine threshold is 0.92. Two different matching answers produce a miss. L2 promotion preserves the original expiry and drops upstream usage. Optional cache failures preserve generation.
- Verification — CPU output length 384, norm 1.0. Actual approved opening-hours paraphrases scored 0.99247 and hit in pgvector. The distinct closing-hours intent scored 0.94845 and missed. Unapproved negation and number changes bypassed. L1 hits invoked neither embedding nor generation.
- Changed files — `app/cache/embedding.py`, `app/cache/semantic.py`, `tests/cache/test_embedding.py`, `tests/cache/test_semantic.py`, and this card. Owner approved `pyproject.toml`, `uv.lock`, and the single `HIT-L2` addition in `app/cache/types.py`.
- `uv sync --locked --python 3.12` — exit 0, 43 packages installed. All 31 existing locked package versions were preserved.
- `uv run --locked --offline python -m pytest -q -r s tests/cache/test_embedding.py tests/cache/test_semantic.py` — exit 0, 9 passed with real CPU ONNX and isolated PostgreSQL/pgvector.
- `uv run --locked --offline python -m pytest -q -r s` — exit 0, 127 passed, 0 skipped, including the final separate negation and number assertions.
- `uv run --locked --offline ruff check app tests infra scripts` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests infra scripts` — exit 0, 46 files.
- `uv lock --check --offline` — exit 0, 47 packages resolved.
- Commit — `a516c58` and startup fix `a2f749a` integrated into `main` via merge `ec53cab`.
- Blockers — None. Model assets are ignored by Git. No real LLM calls were made.
- Next action — TASK-010 is ready for assignment.

## Model initialization follow-up

- Startup — Use `await SemanticCache.start(postgres, model_dir=...)` once when constructing the component. Missing or invalid local files disable L2 and emit one fixed warning without the path, model data or exception details.
- Degraded behavior — The same tenant policy and exact cache handle requests while L2 is unavailable. A warm entry remains `HIT-L1`. An eligible L1 miss invokes generation and can populate L1. Requests do not retry model loading. Inference failures after a successful start retain the existing bypass behavior.
- Focused verification — `uv run --locked --offline python -m pytest -q -r s tests/cache/test_semantic.py -k 'start or embedding_error'` exited 0 with 4 passed and 4 deselected. The new cases cover missing and invalid model startup, sanitized logging, L1 HIT and MISS with MockProvider, and a real ONNX/pgvector hit through the successful startup path.
- Full verification — `uv run --locked --offline python -m pytest -q -r s` exited 0 with 130 passed and 0 skipped. `uv run --locked --offline ruff check app tests infra scripts` exited 0 with 0 violations. `uv run --locked --offline ruff format --check app tests infra scripts` exited 0 with 46 files formatted. `uv lock --check --offline` exited 0 with 47 packages resolved.
- Follow-up files — `app/cache/semantic.py`, `tests/cache/test_semantic.py` and this card. The gateway assembly remains in TASK-010.

## Main integration verification

- `scripts/ci_check.ps1 -UvPath <uv> -Offline` with `AEGISGATE_TEST_MODEL_DIR` set to the pinned local assets passed 136 tests with 0 skipped, failures or errors. The suite used real CPU ONNX, PostgreSQL/pgvector and Redis.
- Lock check passed, 47 packages resolved, and all 31 previously locked package versions were preserved. The lock has Linux wheels for the added CPU dependencies on Python 3.11 and 3.12.
- `uv run --locked --offline ruff check app tests infra scripts` and `uv run --locked --offline ruff format --check app tests infra scripts` passed. The format check covered 53 files.
- The approved CI model step prepares the pinned files in the runner temporary directory and verifies both SHA-256 hashes. Workflow parsing, shell syntax, checksums, and environment output were checked locally with the downloaded files. The remote workflow has yet to run.
