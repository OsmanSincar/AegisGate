import threading
from collections import Counter
from dataclasses import dataclass

from app.providers.base import ProviderRequest, ProviderResponse
from app.providers.mock import MockProvider


class BenchmarkMeasurementError(RuntimeError):
    """Raised when required dispatch or response measurement evidence is missing."""


@dataclass(frozen=True, slots=True)
class DispatchEvent:
    request_id: str
    provider: str


class DispatchTracker:
    """Thread-safe recorder of actual mock provider dispatches keyed by request_id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: list[DispatchEvent] = []

    def record_dispatch(self, *, request_id: str, provider: str) -> None:
        if not request_id or not request_id.strip():
            raise BenchmarkMeasurementError(
                "Provider dispatch recorded without a valid request_id"
            )
        with self._lock:
            self._events.append(DispatchEvent(request_id=request_id, provider=provider))

    def total_dispatches(self) -> int:
        with self._lock:
            return len(self._events)

    def count_for_request_ids(
        self, request_ids: set[str]
    ) -> tuple[int, dict[str, int]]:
        """Return total and per-provider dispatches attributed exclusively to request_ids."""
        if not request_ids:
            return 0, {}
        with self._lock:
            by_provider: Counter[str] = Counter()
            total = 0
            for event in self._events:
                if event.request_id in request_ids:
                    total += 1
                    by_provider[event.provider] += 1
            return total, dict(sorted(by_provider.items()))

    def count_for_request_id(self, request_id: str) -> int:
        if not request_id:
            return 0
        with self._lock:
            return sum(1 for event in self._events if event.request_id == request_id)

    def reset(self) -> None:
        with self._lock:
            self._events.clear()


class CountingMockProvider:
    """Wraps a deterministic MockProvider to count every actual dispatch at provider entry."""

    def __init__(self, inner: MockProvider, tracker: DispatchTracker) -> None:
        if not isinstance(inner, MockProvider):
            raise TypeError(
                "CountingMockProvider may only wrap a deterministic MockProvider"
            )
        self._inner = inner
        self._tracker = tracker
        self.name = inner.name

    @property
    def inner(self) -> MockProvider:
        return self._inner

    @property
    def tracker(self) -> DispatchTracker:
        return self._tracker

    async def generate(
        self, request: ProviderRequest, *, timeout_s: float
    ) -> ProviderResponse:
        # Count at actual provider entry so retries, fallbacks, timeouts, and 5xx/429
        # attempts are all measured accurately, while cache hits, 401, 429 rate limits,
        # and breaker skips contribute zero dispatches.
        self._tracker.record_dispatch(request_id=request.request_id, provider=self.name)
        return await self._inner.generate(request, timeout_s=timeout_s)
