# Test strategy / Definition of Done
Use pytest unit tests with injected clock/transport and integration tests with isolated real Redis/PostgreSQL. Test dependencies and fixtures pinned. No live network in ordinary CI; live provider smoke tests explicitly opt-in with small request count. Chaos behavior deterministic (scripted sequences, injectable delay/clock), no random flaky tests. Locust targets local gateway + mock HTTP/provider only, never live API endpoints. Fail startup of benchmark if live providers configured.
## Acceptance matrix
1. Healthy primary returns normal response.
2. HTTP 500 triggers bounded retry/fallback.
3. HTTP 429 honors cooldown and no immediate same-provider retry.
4. Timeout triggers fallback within total deadline.
5. Consecutive failures open breaker, calls skipped.
6. HALF_OPEN single probe, success closes, failure reopens; concurrent probes tested.
7. Both providers fail -> controlled 503/504.
8. Identical eligible request -> L1 hit with zero embedding calls.
9. Approved paraphrase -> L2 hit; L1 promotion preserves expiry.
10. Similar but different intent, negation, number or context -> miss; unapproved queries bypass semantic cache.
11. Different tenant/user cannot access either cache; revoked key denied; metrics tenant scoped.
12. Concurrent Redis limit never exceeds configured window quota; TTL/Redis outage tested.
Also test cancellation, cache expiry, malformed requests and no secrets in logs. Verify live adapters separately with opt-in smoke tests.
## Benchmark
Compare cache off, L1, L2 and mixed traffic under fixed seed, request mix, provider delays, duration, concurrency and warmup. Record hardware, versions, commit, run config and raw results. Repeat comparable runs; report p50/p95/p99, RPS, error rate, hit rate, embedding time and upstream call count. Include negative/ambiguous cases and false-hit count; do not promise zero false hits beyond evaluated dataset. Real and simulated results separated. No fabricated savings or production-ready claim.
