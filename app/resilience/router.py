import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from math import isfinite
from time import monotonic

from app.providers import (
    BaseProvider,
    ProviderError,
    ProviderErrorKind,
    ProviderRequest,
    ProviderResponse,
)
from app.resilience.breaker import CircuitBreaker

_PRIMARY_RETRY_KINDS = {
    ProviderErrorKind.UPSTREAM_5XX,
    ProviderErrorKind.NETWORK,
    ProviderErrorKind.TIMEOUT,
}
_DEADLINE_JITTER_S = 0.005


class RoutingErrorKind(StrEnum):
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"
    DEADLINE_EXCEEDED = "deadline_exceeded"


class RoutingError(Exception):
    """A controlled gateway failure with a count of dispatched attempts."""

    def __init__(self, kind: RoutingErrorKind, *, attempts: int) -> None:
        super().__init__(kind.value)
        self.kind = kind
        self.attempts = attempts
        self.status_code = 504 if kind is RoutingErrorKind.DEADLINE_EXCEEDED else 503


@dataclass(frozen=True, slots=True)
class RoutingResult:
    response: ProviderResponse
    attempts: int


class Router:
    def __init__(
        self,
        primary: BaseProvider,
        fallback: BaseProvider,
        *,
        total_timeout_s: float = 12,
        attempt_timeout_s: float = 4,
        failure_threshold: int = 3,
        cooldown_s: float = 15,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if not isfinite(total_timeout_s) or total_timeout_s <= 0:
            raise ValueError("total_timeout_s must be finite and positive")
        if not isfinite(attempt_timeout_s) or attempt_timeout_s <= 0:
            raise ValueError("attempt_timeout_s must be finite and positive")

        self.primary_breaker = CircuitBreaker(
            failure_threshold=failure_threshold, cooldown_s=cooldown_s, clock=clock
        )
        self.fallback_breaker = CircuitBreaker(
            failure_threshold=failure_threshold, cooldown_s=cooldown_s, clock=clock
        )
        self._routes = (
            (primary, self.primary_breaker, 2),
            (fallback, self.fallback_breaker, 1),
        )
        self._total_timeout_s = total_timeout_s
        self._attempt_timeout_s = attempt_timeout_s
        self._clock = clock

    async def generate(
        self, request: ProviderRequest, *, remaining_s: float | None = None
    ) -> ProviderResponse:
        return (
            await self.generate_with_attempts(request, remaining_s=remaining_s)
        ).response

    async def generate_with_attempts(
        self, request: ProviderRequest, *, remaining_s: float | None = None
    ) -> RoutingResult:
        budget = self._total_timeout_s
        if remaining_s is not None:
            budget = min(budget, remaining_s)
        deadline = self._clock() + budget
        attempts = 0

        for provider, breaker, attempt_limit in self._routes:
            for _ in range(attempt_limit):
                if self._clock() >= deadline:
                    raise RoutingError(
                        RoutingErrorKind.DEADLINE_EXCEEDED, attempts=attempts
                    )

                permit = await breaker.try_acquire()
                if permit is None:
                    break

                outcome: ProviderResponse | ProviderError | None = None
                router_timed_out = False
                deadline_capped = False
                remaining = 0.0
                try:
                    start = self._clock()
                    remaining = deadline - start
                    if remaining <= 0:
                        raise RoutingError(
                            RoutingErrorKind.DEADLINE_EXCEEDED, attempts=attempts
                        )
                    deadline_capped = remaining <= self._attempt_timeout_s
                    timeout_s = min(self._attempt_timeout_s, remaining)
                    attempts += 1
                    outcome, router_timed_out = await self._attempt(
                        provider, request, timeout_s, start
                    )
                finally:
                    await breaker.complete(
                        permit,
                        success=isinstance(outcome, ProviderResponse),
                        error=outcome if isinstance(outcome, ProviderError) else None,
                    )

                deadline_remaining = deadline - self._clock()
                deadline_jitter = min(_DEADLINE_JITTER_S, remaining * 0.1)
                deadline_exhausted = deadline_remaining <= 0 or (
                    deadline_capped
                    and (
                        router_timed_out
                        or (
                            isinstance(outcome, ProviderError)
                            and outcome.kind is ProviderErrorKind.TIMEOUT
                            and deadline_remaining <= deadline_jitter
                        )
                    )
                )
                if deadline_exhausted:
                    raise RoutingError(
                        RoutingErrorKind.DEADLINE_EXCEEDED, attempts=attempts
                    )
                if isinstance(outcome, ProviderResponse):
                    return RoutingResult(outcome, attempts)
                assert isinstance(outcome, ProviderError)
                if not outcome.retryable:
                    raise outcome from None
                if permit.probe or outcome.kind not in _PRIMARY_RETRY_KINDS:
                    break

        if self._clock() >= deadline:
            raise RoutingError(RoutingErrorKind.DEADLINE_EXCEEDED, attempts=attempts)
        raise RoutingError(RoutingErrorKind.UPSTREAM_UNAVAILABLE, attempts=attempts)

    async def _attempt(
        self,
        provider: BaseProvider,
        request: ProviderRequest,
        timeout_s: float,
        start: float,
    ) -> tuple[ProviderResponse | ProviderError, bool]:
        try:
            async with asyncio.timeout(timeout_s):
                outcome: ProviderResponse | ProviderError = await provider.generate(
                    request, timeout_s=timeout_s
                )
        except TimeoutError:
            return ProviderError(ProviderErrorKind.TIMEOUT, retryable=True), True
        except ProviderError as error:
            outcome = error

        if self._clock() - start >= timeout_s:
            return ProviderError(ProviderErrorKind.TIMEOUT, retryable=True), False
        return outcome, False
