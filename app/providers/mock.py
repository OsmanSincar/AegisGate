import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from math import isfinite

from app.providers.base import (
    ProviderError,
    ProviderErrorKind,
    ProviderRequest,
    ProviderResponse,
    ProviderUsage,
)


class MockOutcome(StrEnum):
    SUCCESS = "success"
    HTTP_500 = "http_500"
    HTTP_429 = "http_429"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


_ERROR_KINDS = {
    MockOutcome.HTTP_500: ProviderErrorKind.UPSTREAM_5XX,
    MockOutcome.HTTP_429: ProviderErrorKind.RATE_LIMIT,
    MockOutcome.TIMEOUT: ProviderErrorKind.TIMEOUT,
}


@dataclass(frozen=True, slots=True)
class MockStep:
    outcome: MockOutcome = MockOutcome.SUCCESS
    delay_s: float = 0.0
    text: str = field(default="mock response", repr=False)
    actual_model: str | None = None
    finish_reason: str = "stop"
    usage: ProviderUsage | None = None
    retry_after_seconds: float | None = None

    def __post_init__(self) -> None:
        if not isfinite(self.delay_s) or self.delay_s < 0:
            raise ValueError("delay_s must be finite and nonnegative")

        retry_after = self.retry_after_seconds
        if retry_after is not None and (
            self.outcome is not MockOutcome.HTTP_429
            or not isfinite(retry_after)
            or retry_after < 0
        ):
            raise ValueError(
                "retry_after_seconds must be finite and nonnegative on 429"
            )


class MockProvider:
    """Consume one scripted step per attempt in arrival order, including cancellation."""

    def __init__(
        self,
        steps: Iterable[MockStep],
        *,
        name: str = "mock",
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.name = name
        self._steps = deque(steps)
        self._sleep = sleep

    async def generate(
        self, request: ProviderRequest, *, timeout_s: float
    ) -> ProviderResponse:
        if not isfinite(timeout_s):
            raise ValueError("timeout_s must be finite")
        if timeout_s <= 0:
            raise ProviderError(ProviderErrorKind.TIMEOUT, retryable=True)
        if not self._steps:
            raise RuntimeError("Mock provider script exhausted")

        step = self._steps.popleft()
        try:
            if step.delay_s:
                async with asyncio.timeout(timeout_s):
                    await self._sleep(min(step.delay_s, timeout_s))
        except TimeoutError:
            raise ProviderError(ProviderErrorKind.TIMEOUT, retryable=True) from None

        if step.delay_s >= timeout_s:
            raise ProviderError(ProviderErrorKind.TIMEOUT, retryable=True)
        if step.outcome is MockOutcome.CANCELLED:
            raise asyncio.CancelledError

        error_kind = _ERROR_KINDS.get(step.outcome)
        if error_kind is not None:
            # A rate limit can permit fallback. The router owns retry and cooldown policy.
            raise ProviderError(
                error_kind,
                retryable=True,
                retry_after_seconds=step.retry_after_seconds,
            )

        return ProviderResponse(
            text=step.text,
            actual_model=(
                request.model if step.actual_model is None else step.actual_model
            ),
            provider=self.name,
            finish_reason=step.finish_reason,
            usage=step.usage,
        )
