# AegisGate V1 results summary

- [Hardening validation and methodology](hardening/VALIDATION_REPORT.md) for candidate `534a98f`
- [Corrected raw JSON](hardening/raw/)
- [Historical validation report](V1_VALIDATION_REPORT.md) and [original raw artifacts](raw/)

The local CI result was 246 passed in 162.62 s, zero skipped, failed or errored. The suite included built-container authenticated chat, real PostgreSQL/pgvector, Redis, CPU ONNX and Locust.

| Run | Requests | p50 / p95 / p99 (ms) | RPS | Error | L1 / L2 HIT | Simulated provider dispatches | False HIT / expected HIT misses |
|---|---:|---:|---:|---:|---:|---:|---:|
| [`cache_off_run1`](hardening/raw/cache_off_run1.json) | 360 | 31.00 / 47.00 / 47.00 | 84.71 | 0.00% | 0.00% / 0.00% | 360 | 0 / 0 |
| [`cache_off_run2`](hardening/raw/cache_off_run2.json) | 354 | 31.00 / 47.00 / 63.00 | 83.59 | 0.00% | 0.00% / 0.00% | 354 | 0 / 0 |
| [`chaos_fallback_run1`](hardening/raw/chaos_fallback_run1.json) | 206 | 47.00 / 79.00 / 219.00 | 55.86 | 0.00% | 0.00% / 0.00% | 247 | 0 / 0 |
| [`concurrent_rate_limit_run1`](hardening/raw/concurrent_rate_limit_run1.json) | 557 | 16.00 / 16.00 / 47.00 | 173.84 | 94.61% | 0.00% / 0.00% | 30 | 0 / 0 |
| [`l1_exact_run1`](hardening/raw/l1_exact_run1.json) | 459 | 16.00 / 47.00 / 78.00 | 106.82 | 0.00% | 79.74% / 0.00% | 93 | 0 / 0 |
| [`l1_exact_run2`](hardening/raw/l1_exact_run2.json) | 372 | 16.00 / 62.00 / 578.00 | 87.86 | 0.00% | 81.18% / 0.00% | 70 | 0 / 0 |
| [`l2_semantic_run1`](hardening/raw/l2_semantic_run1.json) | 548 | 16.00 / 47.00 / 47.00 | 115.37 | 0.00% | 70.80% / 0.00% | 160 | 0 / 0 |
| [`l2_semantic_run2`](hardening/raw/l2_semantic_run2.json) | 546 | 16.00 / 47.00 / 47.00 | 116.87 | 0.00% | 70.70% / 0.00% | 160 | 0 / 0 |
| [`mixed_run1`](hardening/raw/mixed_run1.json) | 524 | 16.00 / 47.00 / 78.00 | 110.69 | 0.00% | 50.19% / 0.00% | 261 | 0 / 0 |

The chaos run recorded 61 primary and 186 fallback dispatches. The quota run admitted 30 and returned HTTP 429 for 527 requests, with 30 dispatches. The separate 14-case semantic check recorded 6/8 correct hits, 2 false misses and 0/6 false hits on negative controls.

The load used deterministic Mock/Chaos providers. Dispatch counts are actual invocations of those simulated providers. These are local performance measurements. Release candidate `dcae339` passed lint, format, lock, Compose and the Python 3.11/3.12 integration matrix in [GitHub Actions CI](https://github.com/OsmanSincar/AegisGate/actions/runs/49568457868). Public release requires a separate owner decision.
