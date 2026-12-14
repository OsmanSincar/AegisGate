# AegisGate V1 Results Summary

This summary indexes the measured V1 validation and benchmark artifacts produced in TASK-013 and verified before release documentation in TASK-014.

- **Full Report:** [V1_VALIDATION_REPORT.md](V1_VALIDATION_REPORT.md)
- **Raw JSON Artifacts:** `docs/results/raw/`
  - Cold vs warm startup: `cold_start.json`
  - Baseline (`cache_off`): `cache_off_run1.json`, `cache_off_run2.json`
  - L1 exact cache (`l1_exact`): `l1_exact_run1.json`, `l1_exact_run2.json`
  - L2 semantic cache (`l2_semantic`): `l2_semantic_run1.json`, `l2_semantic_run2.json`
  - Mixed traffic (`mixed`): `mixed_run1.json`
  - Chaos fallback (`chaos_fallback`): `chaos_fallback_run1.json`
  - Concurrent rate limiting (`concurrent_rate_limit`): `concurrent_rate_limit_run1.json`
  - Semantic accuracy (`N = 14`): `semantic_accuracy.json`

## Headline Verified Findings (`simulated=true`)

- **Test Suite (CPython `3.12.0`):** `191 passed, 0 skipped` via `scripts/ci_check.ps1`, including real CPU ONNX (`intfloat/multilingual-e5-small`, 384d), isolated Docker Compose PostgreSQL 16/pgvector and Redis 7, Locust smoke harness, and real-HTTP E2E acceptance tests.
- **Python 3.11 Compatibility (CPython `3.11.18`):** `127 passed` on the non-Docker unit/contract test subset (`uv run --locked --python 3.11 --isolated`). Full 191-test Compose/ONNX matrix on 3.11 is configured in `.github/workflows/ci.yml` and awaits remote CI push.
- **Latency & Throughput (`primary_delay_ms=25.0`, simulated):**
  - `cache_off`: p50 `31.0 ms`, `93.5 - 97.5 RPS`, `0.00%` error.
  - `l1_exact`: p50 `15.0 - 16.0 ms`, `129.0 - 137.3 RPS`, `79.7%` L1 hit rate.
  - `l2_semantic` (steady-state with L1 promotion): p50 `16.0 ms`, `124.5 - 139.7 RPS`, `71.3 - 71.4%` hit rate, `0` false hits.
  - `chaos_fallback`: p50 `47.0 ms`, `60.1 RPS`, `0.00%` error rate across primary `500`/`429` faults.
  - `concurrent_rate_limit` (quota `30` req/60s, 6 users): `30` allowed HTTP `200` and `562` rejected HTTP `429` out of `592` requests (`0` quota overruns).
- **Semantic Accuracy (`N = 14`, real CPU ONNX, `threshold = 0.92`):** `6 TP`, `0 FP`, `2 FN`, `6 TN`.
- **Not Executed:** Live Gemini/Groq opt-in smoke tests (require owner opt-in and live API keys) and remote GitHub Actions execution (awaits push).
