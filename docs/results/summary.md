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

- **Test Suite (Local CPython `3.12.0` & Remote GitHub Actions Python `3.11` / `3.12`):** `191 passed, 0 skipped` locally via `scripts/ci_check.ps1`; remote GitHub Actions run `49316989447` on `main` (`d1403c9`) passed `lint-and-lock`, `Python 3.11`, and `Python 3.12` jobs with zero failed steps.
- **Gateway `Dockerfile` Build:** Verified via isolated `docker compose --profile app up -d --build --wait postgres redis gateway` (`/health/live` and `/health/ready` both `200`).
- **Latency & Throughput (`primary_delay_ms=25.0`, simulated Mock/Chaos providers only):**
  - `cache_off`: p50 `31.0 ms`, `93.5 - 97.5 RPS`, `0.00%` error.
  - `l1_exact`: p50 `15.0 - 16.0 ms`, `129.0 - 137.3 RPS`, `79.7%` L1 hit rate.
  - `l2_semantic` (steady-state with L1 promotion): p50 `16.0 ms`, `124.5 - 139.7 RPS`, `71.3 - 71.4%` hit rate, `0` false hits.
  - `chaos_fallback`: p50 `47.0 ms`, `60.1 RPS`, `0.00%` error rate across primary `500`/`429` faults.
  - `concurrent_rate_limit` (quota `30` req/60s, 6 users): `30` allowed HTTP `200` and `562` rejected HTTP `429` out of `592` requests (`0` quota overruns).
- **Semantic Accuracy (`N = 14`, real CPU ONNX, `threshold = 0.92`):** `6 TP`, `0 FP`, `2 FN`, `6 TN`.
- **Opt-In Live Provider Adapter Smoke Tests (`simulated=false`, direct adapter calls — separate from benchmarks & not full live gateway tests):**
  - `GeminiProvider` (`gemini-2.5-flash` -> `gemini-3.5-flash-lite`, `max_tokens=32`): `finish_reason="stop"`, `"OK"`, `1904.21 ms`, `6/1/7` tokens, `cost=null`.
  - `GroqProvider` (`openai/gpt-oss-20b`, initial `max_tokens=32`): `finish_reason="length"`, `""`, `301.42 ms`, `76/32/108` tokens (reasoning tokens filled budget; non-cacheable).
  - `GroqProvider` (`openai/gpt-oss-20b`, follow-up `max_tokens=256`): `finish_reason="stop"`, `"OK"`, `325.28 ms`, `76/41/117` tokens, `cost=null`.
