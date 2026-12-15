from asyncio import CancelledError

from redis.asyncio import Redis

from app.storage.config import StorageConfig
from app.storage.postgres import _StorageCleanup


class RedisStore:
    """Manages an async Redis client and connection pool lifecycle."""

    def __init__(self, config: StorageConfig) -> None:
        self._config = config
        self._client: Redis | None = None
        self._ready = False
        self._cleanup = _StorageCleanup()

    @property
    def is_open(self) -> bool:
        return self._ready

    @property
    def client(self) -> Redis:
        if not self._ready or self._client is None:
            raise RuntimeError("Redis store is not open")
        return self._client

    async def open(self) -> None:
        if self.is_open:
            return
        if self._client is not None:
            raise RuntimeError("Redis client already owned during startup or cleanup")
        client: Redis = Redis.from_url(
            self._config.redis_url,
            socket_connect_timeout=self._config.connect_timeout_s,
            socket_timeout=self._config.connect_timeout_s,
            decode_responses=False,
        )
        self._client = client
        try:
            await client.ping()  # type: ignore[misc]
        except (Exception, CancelledError) as error:
            try:
                if self._client is client:
                    await self.close()
            except Exception as cleanup_error:
                error.add_note(
                    f"Startup cleanup failed ({type(cleanup_error).__name__})"
                )
            raise
        if self._client is not client or self._cleanup.in_progress:
            raise RuntimeError("Redis client closed during startup")
        self._ready = True

    async def close(self) -> None:
        self._ready = False
        if self._client is not None:
            await self._cleanup.run(self._close_client)

    async def _close_client(self) -> None:
        client = self._client
        if client is not None:
            # Redis bounds each connection's disconnect using the configured
            # socket connect timeout and joins the disconnects in its pool.
            await client.aclose()
            self._client = None

    async def check_ready(self) -> bool:
        if not self.is_open:
            return False
        pong = await self.client.ping()  # type: ignore[misc]
        return bool(pong)

    async def set_with_ttl(
        self,
        key: str,
        value: bytes | str,
        *,
        ttl_s: int | None = None,
    ) -> None:
        effective_ttl = self._config.default_cache_ttl_s if ttl_s is None else ttl_s
        if effective_ttl <= 0:
            raise ValueError(
                "TTL must be positive; Redis entries require mandatory TTL"
            )
        await self.client.set(name=key, value=value, ex=effective_ttl)
