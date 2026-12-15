from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from app.storage.config import DEFAULT_MIGRATIONS_DIR, StorageConfig
from app.storage.migrations import MigrationReport, apply_migrations
from app.storage.postgres import PostgresPool, _StorageLifecycle
from app.storage.readiness import ReadinessStatus, check_readiness
from app.storage.redis import RedisStore


class StorageManager:
    """Coordinates PostgreSQL and Redis lifecycle and safe readiness checks."""

    def __init__(self, config: StorageConfig | None = None) -> None:
        self.config = StorageConfig.from_env() if config is None else config
        self.postgres = PostgresPool(self.config)
        self.redis = RedisStore(self.config)
        self._lifecycle = _StorageLifecycle()

    async def startup(
        self,
        *,
        run_migrations: bool = False,
        migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
    ) -> MigrationReport | None:
        async def startup_stores() -> MigrationReport | None:
            await self.postgres.open()
            await self.redis.open()
            if run_migrations:
                return await apply_migrations(
                    self.postgres,
                    migrations_dir=migrations_dir,
                )
            return None

        return await self._lifecycle.start(
            startup_stores,
            self._shutdown_stores,
            ready=lambda: (
                not run_migrations and self.postgres.is_open and self.redis.is_open
            ),
        )

    async def shutdown(self) -> None:
        await self._lifecycle.stop(self._shutdown_stores)

    async def _shutdown_stores(self) -> None:
        try:
            await self.redis.close()
        finally:
            await self.postgres.close()

    async def readiness(self) -> ReadinessStatus:
        return await check_readiness(
            postgres_probe=self.postgres.check_ready,
            redis_probe=self.redis.check_ready,
            timeout_s=self.config.readiness_timeout_s,
        )


@asynccontextmanager
async def storage_lifespan(
    config: StorageConfig | None = None,
    *,
    run_migrations: bool = False,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
) -> AsyncIterator[StorageManager]:
    manager = StorageManager(config=config)
    await manager.startup(
        run_migrations=run_migrations,
        migrations_dir=migrations_dir,
    )
    try:
        yield manager
    finally:
        await manager.shutdown()
