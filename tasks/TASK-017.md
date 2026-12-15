# TASK-017 — Deployment & Provider Correctness
Status: READY | Preferred agent: Codex | Dependencies: 006,010,011,016

## Scope
Resolve V1-A03, V1-A05 and V1-A08 in [the audit](../docs/AUDIT_V1.md). Fix container runtime configuration and provider consistency while preserving the V1 HTTP usage response shape.

## Allowed writes
`compose.yaml`, `Dockerfile`, `.dockerignore`, `.env.example`, `.github/workflows/ci.yml`, `scripts/ci_check.ps1`, `app/providers/{base,gemini,groq}.py`, `app/api/routes.py`, `app/observability/{models,metrics,pricing}.py`, `tests/providers/test_adapters.py`, `tests/observability/test_metrics_unit.py`, and new `tests/deployment/` tests and fixtures, plus this card. Start from main after TASK-016 merges so shared runtime files have a single active owner. Keep `README.md` and normative contract edits for TASK-018. Other changes require owner approval.

## Acceptance
- Provide runtime-only wiring for the HMAC secret, provider credentials and alias configuration, and a read-only pinned ONNX model mount. Keep secrets and model files outside source and image layers. Preserve behavior with an unavailable model and clearly distinguish liveness from chat functionality.
- Require local and CI smoke coverage that builds and starts the gateway container from the documented app profile, provisions a fixture key, verifies an invalid key is rejected and makes an authenticated HTTP chat request with a successful deterministic response. Use isolated mock transport or mock upstreams with fixture credentials and no outbound live provider calls. Verify the configured model is visible from inside the container and tear down isolated resources on failure.
- Use Gemini billable thinking tokens where reported without double counting or changing public usage fields. Keep unknown cost null when required counts are unknown. Cache hits and simulated traffic remain unbilled. Record fixture cost evidence.
- Enforce a leading-only system message block at HTTP validation before caching or provider dispatch. Apply the same rule to direct Gemini/Groq adapter use. Equivalent accepted input must preserve the order and content of instructions across primary/fallback even when the upstream wire formats differ.

## Regression tests
- Built-container Compose smoke with real PostgreSQL/pgvector and Redis and a pinned ONNX model mount. Check for credential leaks in image layers and test output using fixture-only secrets.
- HTTPX MockTransport cases for thinking present, absent and malformed, unknown cost, Groq parity, multiple leading system messages, and interleaved system messages rejected before outbound dispatch. Verify priced and cache-hit cases through metrics. Run Ruff lint/format and `uv lock --check --offline` and record exact commands, exit codes, counts and blockers. Use REVIEW on acceptance. Owner marks DONE after merge.

## Handoff
- Agent / branch — unassigned; suggested branch `task/017-deployment-providers`.
- Progress / changed files / test results — planning only; implementation and tests pending.
- Next action — take the shared runtime files from current main when assigned. TASK-016 merged at `d9a75c1`.
