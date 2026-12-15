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
