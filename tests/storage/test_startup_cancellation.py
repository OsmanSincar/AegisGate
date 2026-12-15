import asyncio
from unittest.mock import AsyncMock

import pytest
from psycopg_pool import AsyncConnectionPool, pool_async
from redis.asyncio import Redis

from app.storage import StorageConfig, StorageManager, run_async
from storage.test_storage_integration import (
    isolated_storage_config as isolated_storage_config,
)


@pytest.mark.parametrize("stage", ["postgres", "redis", "migrations"])
def test_startup_cancellation_closes_provisional_and_started_handles(
    monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    async def scenario() -> None:
        entered = asyncio.Event()

        async def block_at(current: str) -> None:
            if current == stage:
                entered.set()
                await asyncio.Future()

        class FakePool:
            closed = True

            async def open(self, **kwargs) -> None:
                self.closed = False
                await block_at("postgres")

            async def close(self) -> None:
                self.closed = True

        pool = FakePool()
        close_pool = AsyncMock(wraps=pool.close)
        monkeypatch.setattr(pool, "close", close_pool)
        monkeypatch.setattr(
            "app.storage.postgres.AsyncConnectionPool", lambda **kw: pool
        )

        client = AsyncMock()

        async def ping() -> None:
            await block_at("redis")

        client.ping.side_effect = ping
        monkeypatch.setattr(
            "app.storage.redis.Redis.from_url", lambda *args, **kwargs: client
        )

        async def migrate(*args, **kwargs) -> None:
            await block_at("migrations")

        monkeypatch.setattr("app.storage.lifecycle.apply_migrations", migrate)
        manager = StorageManager(StorageConfig())
        startup = asyncio.create_task(manager.startup(run_migrations=True))

        await asyncio.wait_for(entered.wait(), timeout=2)
        startup.cancel()
        with pytest.raises(asyncio.CancelledError):
            await startup

        assert not manager.postgres.is_open
        assert not manager.redis.is_open
        await manager.shutdown()
        close_pool.assert_awaited_once()
        assert client.aclose.await_count == (0 if stage == "postgres" else 1)

    run_async(scenario())


def test_postgres_startup_repeated_cancellation_closes_real_connection(
    isolated_storage_config: StorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        opened = asyncio.Event()
        closing = asyncio.Event()
        release_close = asyncio.Event()
        connections = []
        worker_join = pool_async.agather

        class PausedStartupPool(AsyncConnectionPool):
            async def open(self, *args, **kwargs) -> None:
                await super().open(*args, **kwargs)
                async with self.connection() as connection:
                    cursor = await connection.execute("SELECT 1")
                    assert await cursor.fetchone() == (1,)
                    connections.append(connection)
                opened.set()
                await asyncio.Future()

        async def paused_worker_join(*workers, **kwargs) -> None:
            # Psycopg has already marked the pool closed and removed idle
            # connections from its queue, but has yet to close the sockets.
            closing.set()
            await release_close.wait()
            await worker_join(*workers, **kwargs)

        monkeypatch.setattr(
            "app.storage.postgres.AsyncConnectionPool", PausedStartupPool
        )
        monkeypatch.setattr(pool_async, "agather", paused_worker_join)
        manager = StorageManager(isolated_storage_config)
        startup = asyncio.create_task(manager.startup())
        try:
            await asyncio.wait_for(opened.wait(), timeout=3)
            startup.cancel()
            await asyncio.wait_for(closing.wait(), timeout=3)
            (connection,) = connections
            assert not connection.closed
            startup.cancel()
            await asyncio.sleep(0)
            startup.cancel()
            await asyncio.sleep(0)
            assert not startup.done()
            assert manager.postgres._pool is not None
            release_close.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(startup, timeout=3)
            await asyncio.wait_for(manager.shutdown(), timeout=3)
            await manager.shutdown()
            assert connection.closed
        finally:
            release_close.set()
            if not startup.done():
                startup.cancel()
            await asyncio.gather(startup, return_exceptions=True)
            for connection in connections:
                await connection.close()

    run_async(scenario())


@pytest.mark.parametrize("during_startup", [True, False], ids=["startup", "shutdown"])
def test_redis_repeated_cancellation_closes_real_connection(
    isolated_storage_config: StorageConfig,
    monkeypatch: pytest.MonkeyPatch,
    during_startup: bool,
) -> None:
    async def scenario() -> None:
        pinged = asyncio.Event()
        closing = asyncio.Event()
        release_close = asyncio.Event()
        connections = []
        clients = []

        class PausedRedis(Redis):
            async def ping(self, *args, **kwargs):
                pong = await super().ping(*args, **kwargs)
                connection = await self.connection_pool.get_connection()
                connections.append(connection)
                await self.connection_pool.release(connection)
                clients.append(self)
                pinged.set()
                if during_startup:
                    await asyncio.Future()
                return pong

            async def aclose(self, close_connection_pool=None) -> None:
                closing.set()
                await release_close.wait()
                await super().aclose(close_connection_pool)

        monkeypatch.setattr("app.storage.redis.Redis", PausedRedis)
        manager = StorageManager(isolated_storage_config)
        operation = asyncio.create_task(manager.startup())
        concurrent_shutdown = None
        try:
            await asyncio.wait_for(pinged.wait(), timeout=3)
            if during_startup:
                operation.cancel()
            else:
                await asyncio.wait_for(operation, timeout=3)
                operation = asyncio.create_task(manager.shutdown())
            await asyncio.wait_for(closing.wait(), timeout=3)
            (connection,) = connections
            assert connection.is_connected
            operation.cancel()
            await asyncio.sleep(0)
            operation.cancel()
            await asyncio.sleep(0)
            assert not operation.done()
            assert manager.redis._client is not None
            if not during_startup:
                concurrent_shutdown = asyncio.create_task(manager.shutdown())
                await asyncio.sleep(0)
                assert not concurrent_shutdown.done()
            release_close.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(operation, timeout=3)
            if concurrent_shutdown is not None:
                await asyncio.wait_for(concurrent_shutdown, timeout=3)
            await asyncio.wait_for(manager.shutdown(), timeout=3)
            await manager.shutdown()
            assert not connection.is_connected
            assert not manager.redis.is_open
            assert not manager.postgres.is_open
        finally:
            release_close.set()
            if not operation.done():
                operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)
            if concurrent_shutdown is not None:
                await asyncio.gather(concurrent_shutdown, return_exceptions=True)
            for client in clients:
                await client.aclose()
            await manager.shutdown()

    run_async(scenario())


class _LifecycleGate:
    """Pause real driver work at a deterministic lifecycle boundary."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.interrupted = asyncio.Event()
        self.release = asyncio.Event()

    async def wait(self) -> None:
        self.entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            # Model a driver completing acquisition just as shutdown interrupts
            # it. The resulting real connection still needs to be closed.
            self.interrupted.set()
            await self.release.wait()


class _RealStorageProbe:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.before_postgres = AsyncMock()
        self.before_redis = AsyncMock()
        self.after_redis = AsyncMock()
        self.before_redis_close = AsyncMock()
        self.postgres_connections = []
        self.redis_connections = []
        probe = self

        class Postgres(AsyncConnectionPool):
            async def open(self, *args, **kwargs) -> None:
                await probe.before_postgres()
                await super().open(*args, **kwargs)
                async with self.connection() as connection:
                    probe.postgres_connections.append(connection)

        class RedisClient(Redis):
            async def ping(self, *args, **kwargs):
                await probe.before_redis()
                pong = await super().ping(*args, **kwargs)
                connection = await self.connection_pool.get_connection()
                probe.redis_connections.append(connection)
                await self.connection_pool.release(connection)
                await probe.after_redis()
                return pong

            async def aclose(self, close_connection_pool=None) -> None:
                await probe.before_redis_close()
                await super().aclose(close_connection_pool)

        monkeypatch.setattr("app.storage.postgres.AsyncConnectionPool", Postgres)
        monkeypatch.setattr("app.storage.redis.Redis", RedisClient)

    def assert_closed(self) -> None:
        assert all(connection.closed for connection in self.postgres_connections)
        assert all(not connection.is_connected for connection in self.redis_connections)


@pytest.mark.parametrize("stage", ["postgres", "redis"])
@pytest.mark.parametrize("managed", [True, False], ids=["manager", "direct-store"])
def test_shutdown_owns_connection_that_finishes_opening_during_startup(
    isolated_storage_config: StorageConfig,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    managed: bool,
) -> None:
    async def scenario() -> None:
        probe = _RealStorageProbe(monkeypatch)
        gate = _LifecycleGate()
        hook = probe.before_postgres if stage == "postgres" else probe.before_redis
        hook.side_effect = gate.wait
        manager = StorageManager(isolated_storage_config)
        store = manager.postgres if stage == "postgres" else manager.redis
        start = manager.startup if managed else store.open
        stop = manager.shutdown if managed else store.close
        opening = asyncio.create_task(start())
        queued = closing = None
        try:
            await asyncio.wait_for(gate.entered.wait(), timeout=4)
            queued = asyncio.create_task(start())
            await asyncio.sleep(0)
            closing = asyncio.create_task(stop())
            await asyncio.wait_for(gate.interrupted.wait(), timeout=4)
            assert not closing.done()
            gate.release.set()
            expected = asyncio.CancelledError if managed else RuntimeError
            with pytest.raises(expected):
                await asyncio.wait_for(opening, timeout=4)
            await asyncio.wait_for(closing, timeout=4)
            with pytest.raises(RuntimeError, match="shutdown"):
                await asyncio.wait_for(queued, timeout=4)
            if stage == "postgres":
                assert len(probe.postgres_connections) == 1
                probe.before_redis.assert_not_awaited()
            else:
                assert len(probe.redis_connections) == 1
            probe.assert_closed()
            assert not manager.postgres.is_open
            assert not manager.redis.is_open
        finally:
            gate.release.set()
            await asyncio.gather(opening, return_exceptions=True)
            if queued is not None:
                await asyncio.gather(queued, return_exceptions=True)
            if closing is not None:
                await asyncio.gather(closing, return_exceptions=True)
            await manager.shutdown()

    run_async(scenario())


def test_startup_is_rejected_during_shutdown_and_can_restart_afterwards(
    isolated_storage_config: StorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        probe = _RealStorageProbe(monkeypatch)
        gate = _LifecycleGate()
        probe.before_redis_close.side_effect = gate.wait
        manager = StorageManager(isolated_storage_config)
        await manager.startup()
        closing = asyncio.create_task(manager.shutdown())
        joining = None
        try:
            await asyncio.wait_for(gate.entered.wait(), timeout=4)
            joining = asyncio.create_task(manager.shutdown())
            with pytest.raises(RuntimeError, match="shutdown"):
                await asyncio.wait_for(manager.startup(), timeout=1)
            assert not closing.done()
            assert not joining.done()
            probe.before_postgres.assert_awaited_once()
            probe.before_redis.assert_awaited_once()
            gate.release.set()
            await asyncio.wait_for(asyncio.gather(closing, joining), timeout=4)
            probe.before_redis_close.assert_awaited_once()
            probe.assert_closed()

            await manager.startup()
            assert manager.postgres.is_open and manager.redis.is_open
            assert len(probe.postgres_connections) == len(probe.redis_connections) == 2
        finally:
            gate.release.set()
            await asyncio.gather(closing, return_exceptions=True)
            if joining is not None:
                await asyncio.gather(joining, return_exceptions=True)
            await manager.shutdown()
        probe.assert_closed()

    run_async(scenario())


def test_concurrent_startup_reuses_open_stores(
    isolated_storage_config: StorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        probe = _RealStorageProbe(monkeypatch)
        gate = _LifecycleGate()
        probe.before_postgres.side_effect = gate.wait
        manager = StorageManager(isolated_storage_config)
        first = asyncio.create_task(manager.startup())
        second = None
        try:
            await asyncio.wait_for(gate.entered.wait(), timeout=4)
            second = asyncio.create_task(manager.startup())
            await asyncio.sleep(0)
            assert not second.done()
            probe.before_postgres.assert_awaited_once()
            gate.release.set()
            assert await asyncio.wait_for(asyncio.gather(first, second), timeout=4) == [
                None,
                None,
            ]
            probe.before_postgres.assert_awaited_once()
            probe.before_redis.assert_awaited_once()
            assert manager.postgres.is_open and manager.redis.is_open
        finally:
            gate.release.set()
            await asyncio.gather(first, return_exceptions=True)
            if second is not None:
                await asyncio.gather(second, return_exceptions=True)
            await manager.shutdown()
        assert len(probe.postgres_connections) == len(probe.redis_connections) == 1
        probe.assert_closed()

    run_async(scenario())


def test_partial_startup_failure_closes_both_real_stores_and_allows_retry(
    isolated_storage_config: StorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        probe = _RealStorageProbe(monkeypatch)
        probe.after_redis.side_effect = RuntimeError("fixture startup failure")
        manager = StorageManager(isolated_storage_config)
        try:
            with pytest.raises(RuntimeError, match="fixture startup failure"):
                await manager.startup()
            assert len(probe.postgres_connections) == len(probe.redis_connections) == 1
            probe.assert_closed()
            assert not manager.postgres.is_open and not manager.redis.is_open

            probe.after_redis.side_effect = None
            await manager.startup()
            assert manager.postgres.is_open and manager.redis.is_open
        finally:
            await manager.shutdown()
            await manager.shutdown()
        assert len(probe.postgres_connections) == len(probe.redis_connections) == 2
        probe.assert_closed()

    run_async(scenario())


def test_shutdown_interrupts_startup_waiting_on_migrations(
    isolated_storage_config: StorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        probe = _RealStorageProbe(monkeypatch)
        migrating = asyncio.Event()

        async def migrate(*args, **kwargs) -> None:
            migrating.set()
            await asyncio.Future()

        monkeypatch.setattr("app.storage.lifecycle.apply_migrations", migrate)
        manager = StorageManager(isolated_storage_config)
        opening = asyncio.create_task(manager.startup(run_migrations=True))
        try:
            await asyncio.wait_for(migrating.wait(), timeout=4)
            await asyncio.wait_for(manager.shutdown(), timeout=4)
            with pytest.raises(asyncio.CancelledError):
                await opening
            assert len(probe.postgres_connections) == len(probe.redis_connections) == 1
            probe.assert_closed()
        finally:
            if not opening.done():
                opening.cancel()
            await asyncio.gather(opening, return_exceptions=True)
            await manager.shutdown()

    run_async(scenario())


@pytest.mark.parametrize("restart", [False, True], ids=["shutdown", "restart"])
def test_shutdown_failure_retains_handle_until_next_operation(
    isolated_storage_config: StorageConfig,
    monkeypatch: pytest.MonkeyPatch,
    restart: bool,
) -> None:
    async def scenario() -> None:
        probe = _RealStorageProbe(monkeypatch)
        probe.before_redis_close.side_effect = RuntimeError("fixture cleanup failure")
        manager = StorageManager(isolated_storage_config)
        await manager.startup()
        original_redis = probe.redis_connections[0]
        try:
            with pytest.raises(RuntimeError, match="fixture cleanup failure"):
                await manager.shutdown()
            assert manager.redis._client is not None
            assert original_redis.is_connected
            assert probe.postgres_connections[0].closed
            if restart:
                probe.before_redis_close.side_effect = None
                await manager.startup()
                assert not original_redis.is_connected
                assert manager.redis.is_open and manager.postgres.is_open
        finally:
            probe.before_redis_close.side_effect = None
            await manager.shutdown()
        probe.assert_closed()

    run_async(scenario())
