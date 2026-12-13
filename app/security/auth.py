import asyncio
import hmac
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from math import isfinite
from uuid import UUID

from psycopg import Error as PostgresError
from psycopg_pool import PoolClosed

from app.storage.postgres import PostgresPool

_API_KEY_FORMAT = re.compile(r"[A-Za-z0-9_-]{43,128}")


class InvalidAPIKey(Exception):
    def __init__(self) -> None:
        super().__init__("Invalid API key")


class SecurityStoreUnavailable(Exception):
    def __init__(self) -> None:
        super().__init__("Security store unavailable")


@dataclass(frozen=True, slots=True)
class TenantContext:
    tenant_id: UUID
    key_id: UUID
    user_scope: str
    allowed_models: frozenset[str]


def digest_api_key(key: str, secret: bytes) -> str:
    if len(secret) < 32:
        raise ValueError("API key HMAC secret must contain at least 32 bytes")
    return hmac.digest(secret, key.encode("ascii"), "sha256").hex()


class AuthService:
    def __init__(
        self,
        postgres: PostgresPool,
        *,
        hmac_secret: bytes,
        allowed_models: Mapping[UUID, Collection[str]],
        timeout_s: float = 2,
    ) -> None:
        if len(hmac_secret) < 32:
            raise ValueError("API key HMAC secret must contain at least 32 bytes")
        if not isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be finite and positive")
        self._postgres = postgres
        self._hmac_secret = hmac_secret
        self._allowed_models = {
            tenant_id: frozenset(models) for tenant_id, models in allowed_models.items()
        }
        self._timeout_s = timeout_s

    async def authenticate(self, key: str) -> TenantContext:
        if not _API_KEY_FORMAT.fullmatch(key):
            raise InvalidAPIKey()
        digest = digest_api_key(key, self._hmac_secret)

        if not self._postgres.is_open:
            raise SecurityStoreUnavailable()
        try:
            async with asyncio.timeout(self._timeout_s):
                async with self._postgres.pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            """
                            SELECT t.id, k.id, k.key_digest
                            FROM api_keys AS k
                            JOIN tenants AS t ON t.id = k.tenant_id
                            WHERE k.key_digest = %s
                              AND k.active AND k.revoked_at IS NULL AND t.active
                            """,
                            (digest,),
                        )
                        row = await cur.fetchone()
        except (PostgresError, PoolClosed, TimeoutError):
            raise SecurityStoreUnavailable() from None

        if row is None:
            raise InvalidAPIKey()
        tenant_id, key_id, stored_digest = row
        if not isinstance(stored_digest, str) or not hmac.compare_digest(
            digest.encode("ascii"), stored_digest.encode("utf-8")
        ):
            raise InvalidAPIKey()
        return TenantContext(
            tenant_id=tenant_id,
            key_id=key_id,
            user_scope=str(key_id),
            allowed_models=self._allowed_models.get(tenant_id, frozenset()),
        )
