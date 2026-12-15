from asyncio import CancelledError

from redis.asyncio import Redis

from app.storage.config import StorageConfig


class RedisStore:
    """Manages an async Redis client and connection pool lifecycle."""

    def __init__(self, config: StorageConfig) -> None:
        self._config = config
        self._client: Redis | None = None

    @property
    def is_open(self) -> bool:
        return self._client is not None

    @property
    def client(self) -> Redis:
        if self._client is None:
            raise RuntimeError("Redis store is not open")
        return self._client

    async def open(self) -> None:
        if self._client is not None:
            return
        client: Redis = Redis.from_url(
            self._config.redis_url,
            socket_connect_timeout=self._config.connect_timeout_s,
            socket_timeout=self._config.connect_timeout_s,
            decode_responses=False,
        )
        try:
            await client.ping()  # type: ignore[misc]
        except (Exception, CancelledError) as error:
            try:
                await client.aclose()
            except Exception as cleanup_error:
                error.add_note(
                    f"Startup cleanup failed ({type(cleanup_error).__name__})"
                )
            raise
        self._client = client

    async def close(self) -> None:
        if self._client is not None:
            client = self._client
            self._client = None
            await client.aclose()

    async def check_ready(self) -> bool:
        if self._client is None:
            return False
        pong = await self._client.ping()  # type: ignore[misc]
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
