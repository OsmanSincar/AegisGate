# Decisions
D001: modular monolith, not microservices, for V1 scope.
D002: Redis L1 exact + PostgreSQL/pgvector L2 semantic; local ONNX embedding.
D003: conservative semantic cache opt-in, curated FAQ intents, no NLI/Cross-Encoder until evidence warrants.
D004: tenant/user isolation and atomic Redis rate limits are mandatory.
D005: two live provider adapters + deterministic Mock/Chaos for independent tests.
D006: single worker breaker state, no distributed breaker claims.
D007: separate Git worktrees and scoped task cards; owner handles merges and shared status.
D008: no streaming/dashboard/intelligent routing in V1; dashboard/routing V2.
D009: OpenAI-shaped subset, fixed-window limiter, HMAC key digest, 12s total deadline, 300s cache TTL are proposed implementation defaults chosen in blueprint; owner may approve changes before corresponding task.
