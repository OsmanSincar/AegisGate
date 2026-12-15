from redis.asyncio import Redis

from app.storage.config import StorageConfig
from app.storage.postgres import _StorageCleanup, _StorageLifecycle


class RedisStore:
    """Manages an async Redis client and connection pool lifecycle."""

    def __init__(self, config: StorageConfig) -> None:
        self._config = config
        self._client: Redis | None = None
        self._ready = False
        self._lifecycle = _StorageLifecycle()

    @property
    def is_open(self) -> bool:
        return self._ready and not self._lifecycle.closing

    @property
    def client(self) -> Redis:
        if not self.is_open or self._client is None:
            raise RuntimeError("Redis store is not open")
        return self._client

    async def open(self) -> None:
        await self._lifecycle.start(
            self._open_client, self._close_client, ready=lambda: self.is_open
        )

    async def _open_client(self) -> None:
        if self._client is not None:
            await _StorageCleanup().run(self._close_client)
        client: Redis = Redis.from_url(
            self._config.redis_url,
            socket_connect_timeout=self._config.connect_timeout_s,
            socket_timeout=self._config.connect_timeout_s,
            decode_responses=False,
        )
        self._client = client
        await client.ping()  # type: ignore[misc]
        self._ready = True

    async def close(self) -> None:
        await self._lifecycle.stop(self._close_client)

    async def _close_client(self) -> None:
        self._ready = False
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
