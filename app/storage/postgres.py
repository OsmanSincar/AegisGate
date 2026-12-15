import asyncio
from collections.abc import Callable, Coroutine

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from app.storage.config import StorageConfig


class _StorageCleanup:
    """Own one bounded driver cleanup and join it before propagating cancellation."""

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None

    @property
    def in_progress(self) -> bool:
        return self._task is not None and not self._task.done()

    async def run(self, close: Callable[[], Coroutine[object, object, None]]) -> None:
        if self._task is None:
            self._task = asyncio.create_task(close())
        task = self._task
        cancelled: asyncio.CancelledError | None = None
        try:
            while not task.done():
                try:
                    # Cancelling this wait leaves the owned driver task running.
                    await asyncio.wait((task,))
                except asyncio.CancelledError as error:
                    if cancelled is None:
                        cancelled = error
            if cancelled is not None:
                if not task.cancelled() and (error := task.exception()) is not None:
                    cancelled.add_note(
                        f"Storage cleanup failed ({type(error).__name__})"
                    )
                raise cancelled
            task.result()
        finally:
            if self._task is task:
                self._task = None


class PostgresPool:
    """Manages an async PostgreSQL connection pool lifecycle."""

    def __init__(self, config: StorageConfig) -> None:
        if config.pg_max_pool_size < config.pg_min_pool_size:
            raise ValueError("pg_max_pool_size must be >= pg_min_pool_size")
        self._config = config
        self._ready = False
        self._cleanup = _StorageCleanup()
        self._pool: AsyncConnectionPool[AsyncConnection[tuple[object, ...]]] | None = (
            None
        )

    @property
    def is_open(self) -> bool:
        return self._ready and self._pool is not None and not self._pool.closed

    @property
    def pool(self) -> AsyncConnectionPool[AsyncConnection[tuple[object, ...]]]:
        if not self._ready or self._pool is None or self._pool.closed:
            raise RuntimeError("PostgreSQL pool is not open")
        return self._pool

    async def open(self) -> None:
        if self.is_open:
            return
        if self._pool is not None:
            if not self._ready:
                raise RuntimeError(
                    "PostgreSQL pool already owned during startup or cleanup"
                )
            await self.close()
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
        self._pool = pool
        try:
            await pool.open(wait=True, timeout=self._config.connect_timeout_s)
        except (Exception, asyncio.CancelledError) as error:
            try:
                if self._pool is pool:
                    await self.close()
            except Exception as cleanup_error:
                error.add_note(
                    f"Startup cleanup failed ({type(cleanup_error).__name__})"
                )
            raise
        if self._pool is not pool or self._cleanup.in_progress or pool.closed:
            raise RuntimeError("PostgreSQL pool closed during startup")
        self._ready = True

    async def close(self) -> None:
        self._ready = False
        if self._pool is not None:
            await self._cleanup.run(self._close_pool)

    async def _close_pool(self) -> None:
        pool = self._pool
        if pool is not None:
            # The driver's worker join has a finite default timeout. Keep the
            # handle through the subsequent final connection closes.
            await pool.close()
            self._pool = None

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
