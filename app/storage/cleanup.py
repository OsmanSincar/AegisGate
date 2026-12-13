from datetime import UTC, datetime

from psycopg import AsyncConnection

from app.storage.postgres import PostgresPool


async def cleanup_expired_semantic_entries_on_connection(
    conn: AsyncConnection[tuple[object, ...]],
    *,
    batch_size: int = 500,
    now: datetime | None = None,
) -> int:
    """Delete up to batch_size expired semantic_entries rows safely."""
    if batch_size <= 0 or batch_size > 10_000:
        raise ValueError("batch_size must be between 1 and 10000")
    cutoff = datetime.now(tz=UTC) if now is None else now
    if cutoff.tzinfo is None:
        raise ValueError("cutoff timestamp must be timezone-aware (UTC)")

    async with conn.transaction():
        async with conn.cursor() as cur:
            await cur.execute(
                """
                WITH expired AS (
                    SELECT id
                    FROM semantic_entries
                    WHERE expires_at <= %s
                    ORDER BY expires_at ASC
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                )
                DELETE FROM semantic_entries AS target
                USING expired
                WHERE target.id = expired.id
                """,
                (cutoff, batch_size),
            )
            return max(0, cur.rowcount)


async def cleanup_expired_semantic_entries(
    postgres: PostgresPool,
    *,
    batch_size: int = 500,
    now: datetime | None = None,
) -> int:
    async with postgres.pool.connection() as conn:
        return await cleanup_expired_semantic_entries_on_connection(
            conn,
            batch_size=batch_size,
            now=now,
        )
