import asyncio
from unittest.mock import AsyncMock

import pytest

from app.storage import StorageConfig, StorageManager, run_async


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
