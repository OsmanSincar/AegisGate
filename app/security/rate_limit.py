import asyncio
from dataclasses import dataclass
from math import isfinite

from redis.exceptions import RedisError

from app.security.auth import SecurityStoreUnavailable, TenantContext
from app.storage.config import build_rate_limit_key
from app.storage.redis import RedisStore

_FIXED_WINDOW = """
local key = KEYS[1]
local limit = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local ttl = redis.call('PTTL', key)

if ttl == -1 then
    return redis.error_reply('Rate limit counter has no expiry')
end
if ttl >= 0 then
    local current = tonumber(redis.call('GET', key))
    if not current or current < 1 or current % 1 ~= 0 then
        return redis.error_reply('Invalid rate limit counter')
    end
    if current >= limit then
        return {0, 0, ttl}
    end
end

local count = redis.call('INCR', key)
if ttl == -2 then
    redis.call('PEXPIRE', key, window_ms)
end
return {1, limit - count, 0}
"""
_MAX_EXACT_LUA_INT = 2**53 - 1


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after_seconds: int | None


class RateLimiter:
    """Tenant-wide fixed windows anchored at the first request after expiry.

    Redis owns the TTL. Requests near a boundary can consume one quota on
    either side, so a short burst across that boundary can reach two quotas.
    """

    def __init__(
        self,
        redis: RedisStore,
        *,
        quota: int,
        window_s: int = 60,
        timeout_s: float = 2,
    ) -> None:
        if type(quota) is not int or not 1 <= quota <= _MAX_EXACT_LUA_INT:
            raise ValueError("quota must be a positive integer representable in Lua")
        if type(window_s) is not int or not 1 <= window_s <= _MAX_EXACT_LUA_INT // 1000:
            raise ValueError(
                "window_s must be a positive integer representable in milliseconds"
            )
        if not isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be finite and positive")
        self._redis = redis
        self._quota = quota
        self._window_s = window_s
        self._timeout_s = timeout_s

    async def allow(self, context: TenantContext) -> RateLimitResult:
        if not self._redis.is_open:
            raise SecurityStoreUnavailable()
        key = build_rate_limit_key(str(context.tenant_id), self._window_s)
        try:
            async with asyncio.timeout(self._timeout_s):
                result = await self._redis.client.eval(
                    _FIXED_WINDOW, 1, key, self._quota, self._window_s * 1000
                )
        except (RedisError, TimeoutError):
            raise SecurityStoreUnavailable() from None

        if (
            not isinstance(result, list)
            or len(result) != 3
            or any(type(value) is not int for value in result)
        ):
            raise SecurityStoreUnavailable()
        decision, remaining, ttl_ms = result
        if decision == 1 and 0 <= remaining < self._quota and ttl_ms == 0:
            return RateLimitResult(True, remaining, None)
        if decision == 0 and remaining == 0 and 0 <= ttl_ms <= self._window_s * 1000:
            return RateLimitResult(False, 0, max(1, (ttl_ms + 999) // 1000))
        raise SecurityStoreUnavailable()
