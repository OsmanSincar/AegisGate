-- Migration: 0001_initial_schema.sql
-- Verified embedding model for semantic_entries: intfloat/multilingual-e5-small (dimension D = 384).

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS tenants (
    id UUID PRIMARY KEY,
    name TEXT NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS api_keys (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
    key_digest TEXT NOT NULL UNIQUE,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT ( CURRENT_TIMESTAMP AT TIME ZONE 'UTC' ),
    revoked_at TIMESTAMPTZ NULL,
    CONSTRAINT api_keys_key_digest_nonempty CHECK (length(btrim(key_digest)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_api_keys_tenant_id ON api_keys (tenant_id);

-- D = 384 verified from intfloat/multilingual-e5-small config.json (hidden_size = 384).
-- Filter tenant_id, user_scope, context_hash, embedding_revision, intent_id and expires_at BEFORE cosine ranking.
CREATE TABLE IF NOT EXISTS semantic_entries (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    user_scope TEXT NOT NULL,
    context_hash TEXT NOT NULL,
    intent_id TEXT NOT NULL,
    embedding_revision TEXT NOT NULL,
    embedding vector(384) NOT NULL,
    answer JSONB NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT ( CURRENT_TIMESTAMP AT TIME ZONE 'UTC' )
);

CREATE INDEX IF NOT EXISTS idx_semantic_entries_scope_expiry
    ON semantic_entries (
        tenant_id,
        user_scope,
        context_hash,
        embedding_revision,
        intent_id,
        expires_at
    );

CREATE INDEX IF NOT EXISTS idx_semantic_entries_expires_at
    ON semantic_entries (expires_at);

-- Do not store raw prompt, raw response, or raw API key in request_metrics.
CREATE TABLE IF NOT EXISTS request_metrics (
    id UUID PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
    cache_outcome TEXT NOT NULL,
    provider_attempts JSONB NOT NULL,
    usage JSONB NULL,
    latency_ms DOUBLE PRECISION NOT NULL CHECK (latency_ms >= 0),
    status INTEGER NOT NULL,
    estimated_cost NUMERIC(18, 8) NULL,
    pricing_version TEXT NULL,
    simulated BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT ( CURRENT_TIMESTAMP AT TIME ZONE 'UTC' )
);

CREATE INDEX IF NOT EXISTS idx_request_metrics_tenant_created_at
    ON request_metrics (tenant_id, created_at DESC);
