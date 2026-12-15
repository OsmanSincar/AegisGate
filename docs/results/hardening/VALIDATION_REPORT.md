# V1 hardening validation

Implementation and measurement baseline `534a98fc457e3dfb15ad97108bdfe2757453136d`. All eight original HIGH and MEDIUM findings passed local revalidation. Release candidate `dcae339` passed lint, format, lock, Compose and the Python 3.11/3.12 integration matrix in [GitHub Actions CI](https://github.com/OsmanSincar/AegisGate/actions/runs/49568457868). Public release requires a separate owner decision.

## Audit evidence

The [historical audit](../../AUDIT_V1.md) contains the original cases. The following pytest selectors refer to runs in the full candidate CI suite unless a separate probe is specified.

| Finding | Reproduction and observed result |
|---|---|
| V1-A01 | `tests/benchmark/test_benchmark_safety_and_workloads.py`. The fake target, arbitrary loopback URL, legacy token and unverified credentials sent zero POSTs. A different port relaying the genuine mock's fresh attestation sent zero POSTs, including with a forged Host header or rewritten listener URL. Attestation redirects, workload redirects and environment proxies could not divert load. |
| V1-A02 | `tests/observability/test_metrics_integration.py`. PostgreSQL computed one aggregate row from 10,001 in-window records. Out-of-window and other-tenant records were excluded. The eight-day range was rejected, a third concurrent query was rejected under a real table lock, and queries recovered after timeout. |
| V1-A03 | `tests/deployment/test_compose_smoke.py::test_built_gateway_container_authenticated_chat_smoke`. The built gateway returned 401 without credentials, 422 for interleaved system messages and 200 for authenticated chat. The exact request then hit L1. Fixture upstreams ran on the isolated Compose network. Model assets were read-only and neither models nor credentials appeared in the image. |
| V1-A04 | Repeated the original 120 ms authentication delay with a 30 ms ingress deadline against a real-storage ASGI fixture. Received HTTP 504 `deadline_exceeded` at 28.55 ms with zero provider attempts. `tests/integration/test_gateway.py` independently covers body, auth, cache, upstream, metrics and cancellation. |
| V1-A05 | `tests/providers/test_adapters.py::test_gemini_thinking_tokens_present_absent_and_malformed_cost` and the container smoke. The original 10 prompt, 5 candidate, 20 thinking, 35 total fixture yielded USD 0.00006000 at fixture prices of USD 1 input and USD 2 output per million. Public usage remained 10/5/35. Malformed thinking usage remained unpriced. |
| V1-A06 | `tests/benchmark/test_benchmark_smoke.py` and the [raw runs](raw/). The 401 control produced zero dispatches. Retry and fallback counts used provider entries, and injected false hits were attributed to both L2 and promoted L1. The collector rejected a non-cache HTTP 200 without matching dispatch evidence. |
| V1-A07 | `tests/storage/test_startup_cancellation.py`. Real PostgreSQL and Redis connections closed after repeated cancellation and after startup opened a connection during shutdown. Concurrent shutdown joined cleanup, including on a retry after a simulated close failure. |
| V1-A08 | `tests/providers/test_adapters.py` and the container smoke. Both adapters rejected the original interleaved ordering before HTTP dispatch. The leading-system instruction order was preserved through Gemini-to-Groq fallback using MockTransport. |

## Local CI and history hygiene

- `scripts/ci_check.ps1 -PythonVersion 3.12 -Offline` on the candidate returned 0. 246 passed in 162.62 s, zero skipped, failed or errored. Real PostgreSQL 16 with pgvector, Redis 7, pinned CPU ONNX, Locust and built-container authenticated chat ran.
- `uv lock --check --offline` resolved 78 packages. Ruff lint, format on 78 project Python files, `docker compose -f compose.yaml --profile app config -q` and `git diff --check` passed.
- The all-ref Git patch scan found zero matches for private-key material, common Google/Groq/OpenAI/Anthropic/GitHub/AWS/Slack credential formats or credential-bearing HTTPS URLs. The all-ref path and tracked-path scans found zero model binaries, model directories or `.env` paths. This scan uses explicit patterns and does not detect every possible secret format.
- Model and tokenizer SHA-256 values matched the pinned hashes in `.github/workflows/ci.yml`. No real provider credentials or live LLM calls were used during revalidation.
- V1-A09 remains V1.1 work. Pricing source and effective date still need durable historical provenance.

## Simulated benchmark

Windows-11-10.0.26300-SP0, 12 logical CPUs, CPython 3.12.0, Locust 2.48.0, Docker Engine 29.10.1. The server was the real FastAPI gateway with disposable PostgreSQL/pgvector, Redis and pinned `intfloat/multilingual-e5-small` CPU ONNX. Mock delays were 25 ms primary and 40 ms fallback. Results carry `simulated=true`. They apply to this local test setup.

Seeds, users, spawn rates, configured durations, repetitions, delays and TCP loopback match the [historical runs](../V1_VALIDATION_REPORT.md). The hardened harness starts a fresh gateway and tenant per run, attests the listener's origin, uses deterministic answer checks and counts actual Mock/Chaos provider invocations. The dispatch counts are simulated-provider calls, including actual retry and fallback entries. The historical upstream numbers used a status heuristic. Locust scheduling, cache promotion and transport overhead can change throughput between runs. Expected 429s are included in the reported error rate. One quota run fits within a single 60-second Redis window.

| Run | Seed | Users | Spawn/s | Configured warmup / measure (s) | Observed warmup / measured requests | Warmup dispatches |
|---|---:|---:|---:|---:|---:|---:|
| `cache_off_run1` | 42 | 4 | 4.0 | 1.0 / 4.0 | 88 / 360 | 88 |
| `cache_off_run2` | 42 | 4 | 4.0 | 1.0 / 4.0 | 91 / 354 | 91 |
| `chaos_fallback_run1` | 303 | 4 | 4.0 | 0.5 / 3.5 | 31 / 206 | 39 |
| `concurrent_rate_limit_run1` | 404 | 6 | 6.0 | 0.0 / 3.0 | 0 / 557 | 0 |
| `l1_exact_run1` | 101 | 4 | 4.0 | 1.0 / 4.0 | 129 / 459 | 36 |
| `l1_exact_run2` | 101 | 4 | 4.0 | 1.0 / 4.0 | 117 / 372 | 36 |
| `l2_semantic_run1` | 202 | 4 | 4.0 | 1.5 / 4.5 | 175 / 548 | 60 |
| `l2_semantic_run2` | 202 | 4 | 4.0 | 1.5 / 4.5 | 187 / 546 | 62 |
| `mixed_run1` | 505 | 4 | 4.0 | 1.5 / 4.5 | 166 / 524 | 78 |

| Run | Requests | p50 / p95 / p99 (ms) | RPS | Error | L1 / L2 HIT | Simulated provider dispatches | False HIT / expected HIT misses |
|---|---:|---:|---:|---:|---:|---:|---:|
| [`cache_off_run1`](raw/cache_off_run1.json) | 360 | 31.00 / 47.00 / 47.00 | 84.71 | 0.00% | 0.00% / 0.00% | 360 | 0 / 0 |
| [`cache_off_run2`](raw/cache_off_run2.json) | 354 | 31.00 / 47.00 / 63.00 | 83.59 | 0.00% | 0.00% / 0.00% | 354 | 0 / 0 |
| [`chaos_fallback_run1`](raw/chaos_fallback_run1.json) | 206 | 47.00 / 79.00 / 219.00 | 55.86 | 0.00% | 0.00% / 0.00% | 247 | 0 / 0 |
| [`concurrent_rate_limit_run1`](raw/concurrent_rate_limit_run1.json) | 557 | 16.00 / 16.00 / 47.00 | 173.84 | 94.61% | 0.00% / 0.00% | 30 | 0 / 0 |
| [`l1_exact_run1`](raw/l1_exact_run1.json) | 459 | 16.00 / 47.00 / 78.00 | 106.82 | 0.00% | 79.74% / 0.00% | 93 | 0 / 0 |
| [`l1_exact_run2`](raw/l1_exact_run2.json) | 372 | 16.00 / 62.00 / 578.00 | 87.86 | 0.00% | 81.18% / 0.00% | 70 | 0 / 0 |
| [`l2_semantic_run1`](raw/l2_semantic_run1.json) | 548 | 16.00 / 47.00 / 47.00 | 115.37 | 0.00% | 70.80% / 0.00% | 160 | 0 / 0 |
| [`l2_semantic_run2`](raw/l2_semantic_run2.json) | 546 | 16.00 / 47.00 / 47.00 | 116.87 | 0.00% | 70.70% / 0.00% | 160 | 0 / 0 |
| [`mixed_run1`](raw/mixed_run1.json) | 524 | 16.00 / 47.00 / 78.00 | 110.69 | 0.00% | 50.19% / 0.00% | 261 | 0 / 0 |

The chaos run recorded 61 primary and 186 fallback dispatches. The quota run admitted 30 and returned HTTP 429 for 527 requests, with 30 dispatches.

The separate 14-case semantic check recorded 6/8 correct hits, 2 false misses and 0/6 false hits on negative controls. The unpromoted dataset uses the same eight positive and six negative cases as the historical fixture. Only allowlisted positives are eligible for semantic matching. It primes each intent once with a known answer. Cached results are checked for answer correctness and dispatches. Case IDs refer to the original fixture order. The same fresh gateway recorded [cold and warm request timings](raw/cold_start.json). Zero observed false hits on the fixture establish the scope of this sample.

## Reproduction

Run from the repository root with Docker Engine, the locked development environment and the pinned ONNX model directory. The script reuses the repository's disposable Compose fixture and writes under `docs/results/hardening/raw/`.

```powershell
$env:AEGISGATE_TEST_MODEL_DIR = "models/multilingual-e5-small"
Remove-Item Env:GEMINI_API_KEY, Env:GROQ_API_KEY, Env:OPENAI_API_KEY -ErrorAction SilentlyContinue
.\scripts\ci_check.ps1 -PythonVersion 3.12 -Offline
uv run --locked --offline python -m docs.results.hardening.reproduce
```

To reproduce the history checks, inspect all reachable patches with `git log --all --full-history -m -p --text --no-ext-diff --format=` and their paths with `git rev-list --objects --all` plus `git ls-files`. Compare both model hashes against the workflow's pinned SHA-256 entries. Report counts and paths only if a credential pattern matches.
