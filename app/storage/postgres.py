from asyncio import CancelledError

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from app.storage.config import StorageConfig


class PostgresPool:
    """Manages an async PostgreSQL connection pool lifecycle."""

    def __init__(self, config: StorageConfig) -> None:
        if config.pg_max_pool_size < config.pg_min_pool_size:
            raise ValueError("pg_max_pool_size must be >= pg_min_pool_size")
        self._config = config
        self._pool: AsyncConnectionPool[AsyncConnection[tuple[object, ...]]] | None = (
            None
        )

    @property
    def is_open(self) -> bool:
        return self._pool is not None and not self._pool.closed

    @property
    def pool(self) -> AsyncConnectionPool[AsyncConnection[tuple[object, ...]]]:
        if self._pool is None or self._pool.closed:
            raise RuntimeError("PostgreSQL pool is not open")
        return self._pool

    async def open(self) -> None:
        if self.is_open:
            return
        pool: AsyncConnectionPool[AsyncConnection[tuple[object, ...]]] = (
            AsyncConnectionPool(
                conninfo=self._config.database_dsn,
                min_size=self._config.pg_min_pool_size,
                max_size=self._config.pg_max_pool_size,
                timeout=self._config.connect_timeout_s,
                kwargs={"connect_timeout": max(1, int(self._config.connect_timeout_s))},
                open=False,
            )
        )
        try:
            await pool.open(wait=True, timeout=self._config.connect_timeout_s)
        except (Exception, CancelledError) as error:
            try:
                await pool.close()
            except Exception as cleanup_error:
                error.add_note(
                    f"Startup cleanup failed ({type(cleanup_error).__name__})"
                )
            raise
        self._pool = pool

    async def close(self) -> None:
        if self._pool is not None:
            pool = self._pool
            self._pool = None
            if not pool.closed:
                await pool.close()

    async def check_ready(self) -> bool:
        if not self.is_open:
            return False
        async with self.pool.connection(
            timeout=self._config.readiness_timeout_s
        ) as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT 1")
                row = await cur.fetchone()
                return row is not None and row[0] == 1
