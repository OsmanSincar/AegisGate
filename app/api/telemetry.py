import asyncio
from contextvars import ContextVar
from time import monotonic

from app.observability.models import ProviderAttemptMetric
from app.providers.base import (
    BaseProvider,
    ProviderError,
    ProviderErrorKind,
    ProviderRequest,
    ProviderResponse,
)

attempt_trace: ContextVar[list[ProviderAttemptMetric] | None] = ContextVar(
    "provider_attempt_trace", default=None
)


class ObservedProvider:
    """Capture each dispatched attempt without changing routing or breaker state."""

    def __init__(self, provider: BaseProvider) -> None:
        self._provider = provider
        self.name = provider.name

    async def generate(
        self, request: ProviderRequest, *, timeout_s: float
    ) -> ProviderResponse:
        started = monotonic()
        response: ProviderResponse | None = None
        failure: ProviderError | None = None
        try:
            response = await self._provider.generate(request, timeout_s=timeout_s)
            return response
        except ProviderError as error:
            failure = error
            raise
        except (TimeoutError, asyncio.CancelledError):
            # A cancelled HTTP request never writes a metric. Router timeouts do.
            failure = ProviderError(ProviderErrorKind.TIMEOUT, retryable=True)
            raise
        finally:
            trace = attempt_trace.get()
            if trace is not None:
                elapsed = monotonic() - started
                if elapsed >= timeout_s:
                    failure = ProviderError(ProviderErrorKind.TIMEOUT, retryable=True)
                ok = response is not None and failure is None
                trace.append(
                    ProviderAttemptMetric(
                        provider=self.name[:64] or "unknown",
                        actual_model=(response.actual_model[:128] or None)
                        if ok
                        else None,
                        outcome="ok" if ok else "error",
                        error_kind=None
                        if ok
                        else (failure.kind.value if failure else "internal_error"),
                        latency_ms=elapsed * 1000,
                        retryable=failure.retryable if failure else None,
                    )
                )
