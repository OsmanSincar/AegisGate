import asyncio

import pytest

from app.providers import ProviderError, ProviderErrorKind
from app.resilience import BreakerState, CircuitBreaker


def test_stale_429_cannot_apply_cooldown_after_successful_probe() -> None:
    async def run() -> None:
        now = 0.0
        breaker = CircuitBreaker(failure_threshold=1, cooldown_s=5, clock=lambda: now)
        old_attempt = await breaker.try_acquire()
        failed_attempt = await breaker.try_acquire()
        assert old_attempt is not None and failed_attempt is not None
        await breaker.complete(
            failed_attempt,
            success=False,
            error=ProviderError(ProviderErrorKind.UPSTREAM_5XX, retryable=True),
        )
        assert breaker.state is BreakerState.OPEN

        now = 5
        probe = await breaker.try_acquire()
        assert probe is not None and probe.probe
        await breaker.complete(probe, success=True, error=None)
        assert breaker.state is BreakerState.CLOSED

        await breaker.complete(
            old_attempt,
            success=False,
            error=ProviderError(
                ProviderErrorKind.RATE_LIMIT, retryable=True, retry_after_seconds=60
            ),
        )

        assert breaker.state is BreakerState.CLOSED
        next_attempt = await breaker.try_acquire()
        assert next_attempt is not None and not next_attempt.probe

    asyncio.run(run())


@pytest.mark.parametrize("old_success", [True, False], ids=["success", "failure"])
def test_stale_completion_does_not_change_new_cycle_failure_streak(
    old_success: bool,
) -> None:
    async def run() -> None:
        now = 0.0
        breaker = CircuitBreaker(failure_threshold=2, cooldown_s=5, clock=lambda: now)
        failure = ProviderError(ProviderErrorKind.UPSTREAM_5XX, retryable=True)
        old_attempt = await breaker.try_acquire()
        assert old_attempt is not None
        for _ in range(2):
            attempt = await breaker.try_acquire()
            assert attempt is not None
            await breaker.complete(attempt, success=False, error=failure)
        assert breaker.state is BreakerState.OPEN

        now = 5
        probe = await breaker.try_acquire()
        assert probe is not None and probe.probe
        await breaker.complete(probe, success=True, error=None)
        attempt = await breaker.try_acquire()
        assert attempt is not None
        await breaker.complete(attempt, success=False, error=failure)

        await breaker.complete(
            old_attempt, success=old_success, error=None if old_success else failure
        )

        assert breaker.state is BreakerState.CLOSED
        next_attempt = await breaker.try_acquire()
        assert next_attempt is not None and not next_attempt.probe
        await breaker.complete(next_attempt, success=False, error=failure)
        assert breaker.state is BreakerState.OPEN

    asyncio.run(run())


def test_current_429_blocks_attempts_until_retry_after_expires() -> None:
    async def run() -> None:
        now = 0.0
        breaker = CircuitBreaker(cooldown_s=5, clock=lambda: now)
        attempt = await breaker.try_acquire()
        assert attempt is not None

        await breaker.complete(
            attempt,
            success=False,
            error=ProviderError(
                ProviderErrorKind.RATE_LIMIT, retryable=True, retry_after_seconds=60
            ),
        )

        assert breaker.state is BreakerState.CLOSED
        now = 59
        assert await breaker.try_acquire() is None
        now = 60
        next_attempt = await breaker.try_acquire()
        assert next_attempt is not None and not next_attempt.probe

    asyncio.run(run())
