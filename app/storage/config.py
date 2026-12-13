from os import environ
from pathlib import Path
from typing import Self
from urllib.parse import quote

from pydantic import BaseModel, Field

EMBEDDING_MODEL_ID = "intfloat/multilingual-e5-small"
EMBEDDING_DIMENSION = 384
REDIS_KEY_PREFIX = "aegis:v1"

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "infra" / "migrations"


class StorageConfig(BaseModel):
    database_dsn: str = Field(
        default="postgresql://aegisgate:aegisgate_local_dev@127.0.0.1:5432/aegisgate",
        min_length=1,
    )
    redis_url: str = Field(
        default="redis://127.0.0.1:6379/0",
        min_length=1,
    )
    pg_min_pool_size: int = Field(default=1, ge=1)
    pg_max_pool_size: int = Field(default=10, ge=1)
    connect_timeout_s: float = Field(default=3.0, gt=0.0, le=30.0)
    readiness_timeout_s: float = Field(default=2.0, gt=0.0, le=10.0)
    default_cache_ttl_s: int = Field(default=300, ge=1)

    @classmethod
    def from_env(cls) -> Self:
        kwargs: dict[str, object] = {}
        if "AEGISGATE_DATABASE_DSN" in environ:
            kwargs["database_dsn"] = environ["AEGISGATE_DATABASE_DSN"]
        if "AEGISGATE_REDIS_URL" in environ:
            kwargs["redis_url"] = environ["AEGISGATE_REDIS_URL"]
        if "AEGISGATE_PG_MIN_POOL_SIZE" in environ:
            kwargs["pg_min_pool_size"] = int(environ["AEGISGATE_PG_MIN_POOL_SIZE"])
        if "AEGISGATE_PG_MAX_POOL_SIZE" in environ:
            kwargs["pg_max_pool_size"] = int(environ["AEGISGATE_PG_MAX_POOL_SIZE"])
        if "AEGISGATE_STORAGE_CONNECT_TIMEOUT_S" in environ:
            kwargs["connect_timeout_s"] = float(
                environ["AEGISGATE_STORAGE_CONNECT_TIMEOUT_S"]
            )
        if "AEGISGATE_READINESS_TIMEOUT_S" in environ:
            kwargs["readiness_timeout_s"] = float(
                environ["AEGISGATE_READINESS_TIMEOUT_S"]
            )
        if "AEGISGATE_CACHE_TTL_S" in environ:
            kwargs["default_cache_ttl_s"] = int(environ["AEGISGATE_CACHE_TTL_S"])
        return cls(**kwargs)


def _encode_segment(segment: str, *, field_name: str) -> str:
    cleaned = segment.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty")
    return quote(cleaned, safe="-_")


def build_rate_limit_key(
    tenant_id: str,
    window: int | str,
    *,
    prefix: str = REDIS_KEY_PREFIX,
) -> str:
    """Build collision-safe Redis fixed-window rate-limit key per DATABASE.md."""
    encoded_tenant = _encode_segment(str(tenant_id), field_name="tenant_id")
    encoded_window = _encode_segment(str(window), field_name="window")
    return f"{prefix}:rate:{encoded_tenant}:{encoded_window}"


def build_exact_cache_key(
    scope_hash: str,
    request_hash: str,
    *,
    prefix: str = REDIS_KEY_PREFIX,
) -> str:
    """Build collision-safe Redis L1 exact-cache key per DATABASE.md."""
    encoded_scope = _encode_segment(scope_hash, field_name="scope_hash")
    encoded_request = _encode_segment(request_hash, field_name="request_hash")
    return f"{prefix}:exact:{encoded_scope}:{encoded_request}"
