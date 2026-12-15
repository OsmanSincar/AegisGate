# V1 final source audit

Audit baseline `cf84ae9` on `main`, reviewed 15 December 2026. Paths and line numbers below refer to that revision. The owner accepted the findings and suspended public release. The repository stays private pending final revalidation and an explicit owner decision.

The audit covered authentication and isolation, concurrency and resilience, caches, storage failures, provider adapters, metrics and costs, resource lifecycle, Docker, CI, tests, and performance claims. The independent baseline run with real PostgreSQL, pgvector, Redis, and CPU ONNX and mock upstreams used `python -B -m pytest -q -r s -p no:cacheprovider` and returned **191 passed in 93.71s, zero skipped**. No live provider calls were made during the audit. No CRITICAL finding or cross-tenant data exposure was confirmed. The passing suite did not exercise the failure cases below.

## HIGH

### V1-A01 — Benchmark can target a live-configured gateway

- Location `scripts/benchmark/safety.py:83`, `scripts/benchmark/runner.py:27`.
- Root cause and impact. The guard checks a loopback address and the benchmark process environment. The target process can be configured independently with real providers, so load can incur provider traffic and costs.
- Reproduction and evidence. The guard accepted a loopback target with a clean caller environment. The configuration gap was demonstrated without sending live traffic. Provider calls and resulting costs are conditional impacts.
- Resolution in TASK-015. Load only an isolated gateway created with known deterministic Mock/Chaos providers under harness control. Missing proof of mock mode must stop the run before any workload requests.
- Status — **RESOLVED IN CODE (TASK-015, `438d2a2` merged at `dc06e69`; pending TASK-018 final revalidation).** `run_benchmark` enforces `verify_harness_target` against a running `HarnessTargetProtocol` bound to `CountingMockProvider` instances and `DispatchTracker`, refusing arbitrary URLs, standalone Locust targets, and live-configured environments with zero requests sent.

### V1-A02 — Metrics endpoint materializes unbounded tenant history

- Location `app/api/routes.py:326`, `app/observability/metrics.py:300` and `:504`.
- Root cause and impact. An authenticated client can request the aggregate without a bounded time range. PostgreSQL returns every matching row, and Python materializes and sorts the history on the event loop. Latency and memory grow with the history and concurrent queries.
- Reproduction and evidence. A synthetic cursor at 10,000 rows confirmed complete materialization. Service degradation under load is a risk inferred from the behavior. No crash was observed.
- Resolution in TASK-016. Enforce a server-side time window and resource limits. Aggregate in PostgreSQL with tenant predicates and preserve the documented metric semantics.
- Status — **RESOLVED IN CODE (TASK-016, merged at `d9a75c1`; pending TASK-018 final revalidation).** PostgreSQL returns tenant-scoped aggregates within a 24-hour default and seven-day maximum window. Summary queries use a two-second timeout and at most two concurrent queries per gateway. Real PostgreSQL tests verify isolation, boundaries and recovery after timeout.

### V1-A03 — Documented Compose gateway lacks runtime inputs

- Location `README.md:130`, `compose.yaml:46`.
- Root cause and impact. The app profile omits authentication and provider configuration and an ONNX model mount. Passing liveness does not establish that authenticated chat is ready to serve. The documented profile can appear healthy with chat unavailable or L2 disabled.
- Reproduction and evidence. `docker compose --profile app config --format json` with fixture inputs showed only the app name, database DSN and Redis URL in the gateway environment and no gateway volume. CI covered Compose configuration and host-side service fixtures without an authenticated chat smoke test against the built gateway container.
- Resolution in TASK-017. Wire runtime inputs securely and require an authenticated chat smoke test through the built gateway container. Update the public setup instructions in TASK-018.
- Status — **RESOLVED IN CODE (TASK-017, `4368a82` merged at `4ba2075`; pending TASK-018 documentation alignment and final revalidation).** `compose.yaml` wires runtime-only HMAC secret, gateway JSON config, provider credentials, and a read-only `/app/models/multilingual-e5-small:ro` bind mount with `/health/ready` healthcheck; `.dockerignore` and `Dockerfile` keep secrets and model binaries outside image layers; `/health/ready` returns 503 (`not_ready`) when auth or providers are unconfigured while preserving 200 when model assets are absent; `tests/deployment/test_compose_smoke.py` verifies authenticated chat (`MISS`/`HIT-L1`), 401/422 rejections, read-only model visibility, and zero secret/model leaks against the built container with isolated mock upstreams.

## MEDIUM

### V1-A04 — Documented total request deadline covers only upstream work

- Location `README.md:12`, `app/api/routes.py:111`, `app/resilience/router.py:80`.
- Root cause and impact. The Router starts a monotonic budget when it begins upstream work. Request body handling, authentication, cache and metrics are outside that budget, so client latency can exceed the advertised limit.
- Reproduction and evidence. An ASGI test with authentication delayed 120 ms and a 30 ms Router budget returned HTTP 200 after roughly 141 ms. The existing Router deadline retained its intended upstream scope.
- Resolution in TASK-016. Start the deadline at ingress, propagate the remaining time, and ensure retries, fallback, cancellation and deadline error mapping remain bounded. Align the release documentation in TASK-018.
- Status — **RESOLVED IN CODE (TASK-016, merged at `d9a75c1`; pending TASK-018 documentation alignment and final revalidation).** A monotonic ingress deadline bounds body reads, security checks, cache, upstream work and best-effort metrics. Retry and fallback use the remaining budget. Gateway tests cover stage stalls and cancellation.

### V1-A05 — Gemini thinking tokens are omitted from estimated cost

- Location `app/providers/gemini.py:120`, `app/observability/pricing.py:116`.
- Root cause and impact. Gemini candidate output tokens are mapped to completion tokens, and pricing uses that count without its billable thinking tokens. Estimates undercount output charges when thinking is reported.
- Reproduction and evidence. HTTPX MockTransport supplied 10 prompt, 5 candidate, 20 thinking and 35 total tokens. At fixture rates of $1 input and $2 output per million, the estimator returned $0.00002000 instead of $0.00006000. Gemini lists thinking in output pricing. [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing)
- Resolution in TASK-017. Track billable output separately while preserving public usage semantics. Preserve null when required pricing inputs are unknown.
- Status — **RESOLVED IN CODE (TASK-017, `4368a82` merged at `4ba2075`; pending TASK-018 final revalidation).** `ProviderUsage` and `TokenUsageMetric` track `billable_output_tokens` and `billable_output_known` separately from public `completion_tokens`; Gemini adds valid non-negative `thoughtsTokenCount` without double counting (`$0.00006000` at `$1/$2` per million for 10/5/20/35) and marks malformed counts unknown (`estimated_cost=None`); Groq bills `completion_tokens` once; public HTTP `usage`, unbilled cache hits, and unbilled simulated traffic are preserved.

### V1-A06 — Benchmark dispatch and false-hit figures measure the wrong events

- Location `scripts/benchmark/report.py:163`, `scripts/benchmark/locustfile.py:96`.
- Root cause and impact. Dispatches are inferred from HTTP/cache status. A pre-provider 401 counts as a dispatch and retry plus fallback can count as one. The negative semantic case counter only sees HIT-L2, so it misses an incorrect answer later served from L1 after promotion. These figures can misstate savings and correctness.
- Reproduction and evidence. A synthetic 401 with zero provider calls reported one upstream call. Inspection confirmed the HIT-L2-only filter. No false answer from the existing real ONNX fixture was demonstrated by this finding.
- Resolution in TASK-015. Count actual provider dispatches and evaluate workload answers against deterministic expectations on each cache layer. Regenerate performance evidence in TASK-018.
- Status — **RESOLVED IN CODE (TASK-015, `438d2a2` merged at `dc06e69`; pending TASK-018 benchmark regeneration and final revalidation).** `CountingMockProvider` + `DispatchTracker` record exact provider-entry dispatches keyed by `X-Request-ID` (separating warmup, excluding unrelated traffic, counting retries/fallbacks, reporting 0 for 401/429/cache hits/breaker skips, and failing closed on missing evidence), and `evaluate_cache_correctness` attributes `correct_hits_by_layer` and `false_hits_by_layer` across both `HIT-L1` and `HIT-L2`. Historical numbers at `cf84ae9` remain untouched until TASK-018.

### V1-A07 — Startup cancellation can leak provisional storage resources

- Location `app/storage/postgres.py:42`, `app/storage/redis.py:33`.
- Root cause and impact. Startup awaits open/ping before registering ownership, and `except Exception` misses `asyncio.CancelledError`. Shutdown can lose access to a provisional pool or client and leave resources open on interrupted startup.
- Reproduction and evidence. Controlled stubs blocked open/ping. Cancelling startup and calling outer shutdown left both provisional closer call counts at zero.
- Resolution in TASK-016. Establish ownership before cancellable work or close provisional handles on every exit. Propagate cancellation and verify close-once behavior.
- Status — **RESOLVED IN CODE (TASK-016, `1d2cb08` with fixes `b6dc7b9` and `3f215f5` merged at `d9a75c1`; pending TASK-018 final revalidation).** Startup and shutdown are coordinated at manager and driver level. Shutdown joins acquisition and cleanup before releasing ownership. The targeted review reran 16 tests, including real PostgreSQL and Redis regressions for repeated cancellation and connections that finish opening during shutdown.

### V1-A08 — Interleaved system messages have inconsistent provider semantics

- Location `app/providers/gemini.py:46`, `app/providers/groq.py:49`.
- Root cause and impact. Gemini lifts all system messages into a top-level instruction, whereas Groq preserves the sequence. Accepted conversations with interleaved system messages can carry different instructions after fallback.
- Reproduction and evidence. An interleaved sequence sent to both adapters via MockTransport produced different instruction placement in the captured wire payloads. No live model output was tested.
- Resolution in TASK-017. Enforce a shared canonical sequence, with leading system messages only. Verify the same accepted input and rejection rule across both adapters and document the contract in TASK-018.
- Status — **RESOLVED IN CODE (TASK-017, `4368a82` merged at `4ba2075`; pending TASK-018 contract documentation and final revalidation).** Shared `validate_message_sequence` enforces a leading-only system block with at least one non-system message in HTTP validation (`app/api/routes.py`, returning 422 before caching/dispatch) and directly in `GeminiProvider` and `GroqProvider` (non-retryable `INVALID_REQUEST` with zero outbound calls); multi-system order preservation across Gemini->Groq fallback is verified via MockTransport.

## LOW — V1.1 technical debt

### V1-A09 — Stored metrics omit pricing source and effective date

- Location `app/observability/pricing.py:121`, `app/observability/metrics.py:160`, `infra/migrations/0001_initial_schema.sql:63`.
- Root cause and impact. `CostEstimate` carries the source and effective date, but the metric record and schema retain only the pricing version. Historical cost provenance cannot be reconstructed from the stored request metric alone.
- Reproduction and evidence. Follow a priced estimate into the record and persisted columns. The source and date are lost at that boundary.
- V1.1 follow-up. Persist the provenance or provide an immutable version-to-provenance lookup and verify historical reconstruction. This item is deferred from the V1 release gate.

## Release gate

Public release remains on hold until TASK-015 through TASK-017 are integrated, TASK-018 independently closes every HIGH and MEDIUM finding, and the owner explicitly approves release. Preserve baseline measurement evidence when publishing corrected measurements within the repository. The numbers at `cf84ae9` are historical and the upstream dispatch and false-hit claims remain unverified under the corrected definitions.
