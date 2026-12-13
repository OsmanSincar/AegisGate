import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from math import isfinite
from time import monotonic

from app.providers import ProviderError, ProviderErrorKind


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True, slots=True)
class AttemptPermit:
    generation: int
    probe: bool


class CircuitBreaker:
    """Single-worker state for one upstream, with no I/O inside the lock."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        cooldown_s: float = 15,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be positive")
        if not isfinite(cooldown_s) or cooldown_s < 0:
            raise ValueError("cooldown_s must be finite and nonnegative")

        self._failure_threshold = failure_threshold
        self._cooldown_s = cooldown_s
        self._clock = clock
        self._lock = asyncio.Lock()
        self._state = BreakerState.CLOSED
        self._generation = 0
        self._failures = 0
        self._open_until = 0.0
        self._rate_limited_until = float("-inf")
        self._probe_in_flight = False

    @property
    def state(self) -> BreakerState:
        return self._state

    async def try_acquire(self) -> AttemptPermit | None:
        async with self._lock:
            now = self._clock()
            if now < self._rate_limited_until:
                return None
            if self._state is BreakerState.OPEN:
                if now < self._open_until:
                    return None
                self._state = BreakerState.HALF_OPEN
            if self._state is BreakerState.HALF_OPEN:
                if self._probe_in_flight:
                    return None
                self._probe_in_flight = True
                self._generation += 1
                return AttemptPermit(self._generation, probe=True)
            return AttemptPermit(self._generation, probe=False)

    async def complete(
        self,
        permit: AttemptPermit,
        *,
        success: bool,
        error: ProviderError | None,
    ) -> None:
        async with self._lock:
            now = self._clock()
            if error is not None and error.kind is ProviderErrorKind.RATE_LIMIT:
                retry_after = error.retry_after_seconds
                if retry_after is None or not isfinite(retry_after) or retry_after < 0:
                    retry_after = self._cooldown_s
                self._rate_limited_until = max(
                    self._rate_limited_until, now + retry_after
                )

            # Completions from before the breaker opened cannot alter its new state.
            if permit.generation != self._generation:
                return

            if permit.probe:
                self._probe_in_flight = False

            if success:
                self._failures = 0
                self._state = BreakerState.CLOSED
            elif error is not None and error.retryable:
                self._failures += 1
                if permit.probe or self._failures >= self._failure_threshold:
                    self._state = BreakerState.OPEN
                    self._open_until = now + self._cooldown_s
                    self._generation += 1
