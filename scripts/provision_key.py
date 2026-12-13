import argparse
import os
import secrets
import sys
from uuid import UUID, uuid4

from psycopg import Error as PostgresError

from app.security.auth import digest_api_key
from app.storage.config import StorageConfig
from app.storage.postgres import PostgresPool
from app.storage.runtime import run_async


class TenantNotActive(Exception):
    pass


async def provision_key(
    postgres: PostgresPool, *, tenant_id: UUID, hmac_secret: bytes
) -> str:
    key = "ag_" + secrets.token_urlsafe(32)
    digest = digest_api_key(key, hmac_secret)
    async with postgres.pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO api_keys (id, tenant_id, key_digest)
                SELECT %s, id, %s FROM tenants WHERE id = %s AND active
                RETURNING id
                """,
                (uuid4(), digest, tenant_id),
            )
            if await cur.fetchone() is None:
                raise TenantNotActive()
    return key


async def _provision(config: StorageConfig, tenant_id: UUID, secret: bytes) -> str:
    postgres = PostgresPool(config)
    await postgres.open()
    try:
        return await provision_key(postgres, tenant_id=tenant_id, hmac_secret=secret)
    finally:
        await postgres.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Provision an API key for an active tenant."
    )
    parser.add_argument("--tenant-id", type=UUID, required=True)
    args = parser.parse_args(argv)

    if not sys.stdout.isatty():
        print(
            "Use an interactive terminal to receive the one-time API key.",
            file=sys.stderr,
        )
        return 2
    secret = os.environ.get("AEGISGATE_API_KEY_HMAC_SECRET", "").encode("utf-8")
    if len(secret) < 32:
        print(
            "AEGISGATE_API_KEY_HMAC_SECRET must contain at least 32 bytes.",
            file=sys.stderr,
        )
        return 2

    try:
        key = run_async(_provision(StorageConfig.from_env(), args.tenant_id, secret))
    except TenantNotActive:
        print("Tenant does not exist or is inactive.", file=sys.stderr)
        return 1
    except (PostgresError, OSError, ValueError):
        print("API key provisioning failed.", file=sys.stderr)
        return 1

    print(key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
