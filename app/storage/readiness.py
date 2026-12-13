import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal

from pydantic import BaseModel

DependencyState = Literal["ok", "unavailable"]
OverallReadinessState = Literal["ready", "degraded"]


class ReadinessStatus(BaseModel):
    status: OverallReadinessState
    dependencies: dict[str, DependencyState]

    @property
    def is_ready(self) -> bool:
        return self.status == "ready"

    @property
    def http_status_code(self) -> int:
        return 200 if self.is_ready else 503


async def _probe_safely(
    probe: Callable[[], Awaitable[bool]] | None,
    *,
    timeout_s: float,
) -> DependencyState:
    if probe is None:
        return "unavailable"
    try:
        healthy = await asyncio.wait_for(probe(), timeout=timeout_s)
    except Exception:
        return "unavailable"
    return "ok" if healthy else "unavailable"


async def check_readiness(
    *,
    postgres_probe: Callable[[], Awaitable[bool]] | None,
    redis_probe: Callable[[], Awaitable[bool]] | None,
    timeout_s: float = 2.0,
) -> ReadinessStatus:
    """Probe storage dependencies concurrently and never leak DSNs, secrets, or exceptions."""
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")
    pg_state, redis_state = await asyncio.gather(
        _probe_safely(postgres_probe, timeout_s=timeout_s),
        _probe_safely(redis_probe, timeout_s=timeout_s),
    )
    overall: OverallReadinessState = (
        "ready" if pg_state == "ok" and redis_state == "ok" else "degraded"
    )
    return ReadinessStatus(
        status=overall,
        dependencies={
            "postgres": pg_state,
            "redis": redis_state,
        },
    )
