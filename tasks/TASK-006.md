# TASK-006 — Real provider adapters
Status: DONE | Preferred agent: Antigravity | Dependencies: 003
## Scope
Implement HTTP adapters with configurable models; mocked transport tests; no automatic live calls.
## Allowed writes
app/providers/gemini.py, app/providers/groq.py, tests/providers/test_adapters.py; this task card only. Any other file requires owner approval. Read relevant existing code and docs; no broad refactor.
## Acceptance
Response normalization and timeout/429/500 mapping tested; optional smoke instructions.
Run relevant pytest tests and lint using bootstrap commands; report exact command, exit code and counts. Do not mark DONE until acceptance passes; use REVIEW when ready to merge. Owner marks DONE after merge.
## Handoff

- Agent — Codex
- Branch — `task/006-providers`, based on `main` at `aa886f5`.
- Progress — Gemini and Groq implement `BaseProvider` and use a caller-owned `httpx.AsyncClient`, an injected credential, and a configured map from logical aliases to upstream model IDs. Both adapters perform a single non-streaming attempt and leave retries and fallback to the router. Mappings follow the [Gemini GenerateContent reference](https://ai.google.dev/api/generate-content) and the [Groq chat completions reference](https://console.groq.com/docs/api-reference#create-chat-completion).
- Behavior — Normalizes payloads, finish reasons, usage, HTTP and transport failures. HTTP 429 accepts seconds or an HTTP date per [RFC 9110](https://www.rfc-editor.org/rfc/rfc9110.html#name-retry-after). Timeouts are bounded per attempt, external cancellation propagates, and the adapters return sanitized errors. Gemini preserves the reported candidate-token count and provider total, which may include additional thinking tokens.
- Changed files — `app/providers/gemini.py`, `app/providers/groq.py`, `tests/providers/test_adapters.py`, `pyproject.toml`, `uv.lock`, and this card.
- Dependency approval — Owner approved promoting the existing HTTPX requirement from dev to runtime. The locked HTTPX version and package set were unchanged.
- `uv lock --check --offline` — exit 0, lock resolved and checked.
- `uv run --isolated --no-dev --locked --offline python -c "from app.providers.gemini import GeminiProvider; from app.providers.groq import GroqProvider; print(GeminiProvider.name, GroqProvider.name)"` — exit 0, both adapters imported with 17 runtime packages.
- `uv run --locked --offline python -m pytest -q tests/providers/test_adapters.py` — exit 0, 62 tests passed with HTTPX mock transport.
- `uv run --locked --offline python -m pytest -q` — exit 0, 95 tests passed.
- `uv run --locked --offline ruff check app tests` — exit 0, 0 violations.
- `uv run --locked --offline ruff format --check app tests` — exit 0, 16 files already formatted.
- Commit — `1653782` fast-forwarded into `main` with owner approval. The main-only baseline passed 95 tests, both Ruff checks, and the lock check.
- Blockers — None in the mocked acceptance scope. Live model IDs and credentials were not exercised. Any later live smoke test requires an explicit opt-in and separately supplied credentials.
- Next action — Gateway integration remains dependent on its other prerequisite tasks.
