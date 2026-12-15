import asyncio
from collections.abc import Callable, Coroutine
from typing import TypeVar

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from app.storage.config import StorageConfig

_T = TypeVar("_T")


async def _join_storage_task(
    task: asyncio.Task[_T], *, on_cancel: Callable[[], None] | None = None
) -> _T:
    """Join owned work across repeated cancellation of the waiting caller."""
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            # Cancelling this wait leaves the owned task running.
            await asyncio.wait((task,))
        except asyncio.CancelledError as error:
            if cancelled is None:
                cancelled = error
                if on_cancel is not None:
                    on_cancel()
    if cancelled is not None:
        if not task.cancelled() and (error := task.exception()) is not None:
            cancelled.add_note(f"Storage operation failed ({type(error).__name__})")
        raise cancelled
    return task.result()


class _StorageCleanup:
    """Own one bounded cleanup shared by all callers until it finishes."""

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None

    @property
    def in_progress(self) -> bool:
        return self._task is not None and not self._task.done()

    async def run(self, close: Callable[[], Coroutine[object, object, None]]) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(close())
        task = self._task
        try:
            await _join_storage_task(task)
        finally:
            if self._task is task:
                self._task = None


class _StorageLifecycle:
    """Serialize acquisition and release while giving shutdown priority."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._startup: asyncio.Task | None = None
        self._shutdown = _StorageCleanup()
        self._generation = 0

    @property
    def closing(self) -> bool:
        return self._shutdown.in_progress

    def _interrupt_startup(self) -> None:
        task = self._startup
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()

    def _check_start_allowed(self, generation: int) -> None:
        if self.closing or generation != self._generation:
            raise RuntimeError("Storage startup interrupted by shutdown")

    async def start(
        self,
        acquire: Callable[[], Coroutine[object, object, _T]],
        release: Callable[[], Coroutine[object, object, None]],
        *,
        ready: Callable[[], bool],
    ) -> _T | None:
        generation = self._generation
        self._check_start_allowed(generation)
        async with self._lock:
            self._check_start_allowed(generation)
            if ready():
                return None
            task = asyncio.create_task(acquire())
            self._startup = task
            try:
                result = await _join_storage_task(
                    task, on_cancel=self._interrupt_startup
                )
                self._check_start_allowed(generation)
                return result
            except (Exception, asyncio.CancelledError) as error:
                # Acquisition has finished. Roll back under the same lock,
                # with a distinct task that shutdown and callers cannot cancel.
                try:
                    await _StorageCleanup().run(release)
                except Exception as cleanup_error:
                    error.add_note(
                        f"Startup cleanup failed ({type(cleanup_error).__name__})"
                    )
                raise
            finally:
                self._startup = None

    async def stop(
        self, release: Callable[[], Coroutine[object, object, None]]
    ) -> None:
        if not self.closing:
            self._generation += 1
            self._interrupt_startup()

        async def close_locked() -> None:
            async with self._lock:
                await release()

        await self._shutdown.run(close_locked)


class PostgresPool:
    """Manages an async PostgreSQL connection pool lifecycle."""

    def __init__(self, config: StorageConfig) -> None:
        if config.pg_max_pool_size < config.pg_min_pool_size:
            raise ValueError("pg_max_pool_size must be >= pg_min_pool_size")
        self._config = config
        self._ready = False
        self._lifecycle = _StorageLifecycle()
        self._pool: AsyncConnectionPool[AsyncConnection[tuple[object, ...]]] | None = (
            None
        )

    @property
    def is_open(self) -> bool:
        return (
            self._ready
            and not self._lifecycle.closing
            and self._pool is not None
            and not self._pool.closed
        )

    @property
    def pool(self) -> AsyncConnectionPool[AsyncConnection[tuple[object, ...]]]:
        if not self.is_open or self._pool is None:
            raise RuntimeError("PostgreSQL pool is not open")
        return self._pool

    async def open(self) -> None:
        await self._lifecycle.start(
            self._open_pool, self._close_pool, ready=lambda: self.is_open
        )

    async def _open_pool(self) -> None:
        if self._pool is not None:
            await _StorageCleanup().run(self._close_pool)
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
        await pool.open(wait=True, timeout=self._config.connect_timeout_s)
        self._ready = True

    async def close(self) -> None:
        await self._lifecycle.stop(self._close_pool)

    async def _close_pool(self) -> None:
        self._ready = False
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
