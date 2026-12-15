import asyncio

import pytest

from app.providers import (
    MockOutcome,
    MockProvider,
    MockStep,
    ProviderError,
    ProviderErrorKind,
    ProviderMessage,
    ProviderRequest,
    ProviderResponse,
)
from app.resilience import BreakerState, Router, RoutingError, RoutingErrorKind

REQUEST = ProviderRequest("model", (ProviderMessage("user", "hello"),), 0, 32, "r1")
FAILURE = MockStep(MockOutcome.HTTP_500)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


class RecordingMock(MockProvider):
    def __init__(self, *steps: MockStep, **kwargs) -> None:
        super().__init__(steps, **kwargs)
        self.budgets: list[float] = []

    async def generate(
        self, request: ProviderRequest, *, timeout_s: float
    ) -> ProviderResponse:
        self.budgets.append(timeout_s)
        return await super().generate(request, timeout_s=timeout_s)


def test_healthy_primary_uses_one_attempt() -> None:
    clock = Clock()
    primary = RecordingMock(MockStep(text="answer"), name="primary")
    fallback = RecordingMock(name="fallback")
    router = Router(primary, fallback, clock=clock)

    result = asyncio.run(router.generate_with_attempts(REQUEST))

    assert result.response == ProviderResponse("answer", "model", "primary", "stop")
    assert result.attempts == 1
    assert primary.budgets == [4]
    assert fallback.budgets == []
    assert router.primary_breaker.state is BreakerState.CLOSED


def test_500_retries_primary_once_then_falls_back_once() -> None:
    clock = Clock()
    primary = RecordingMock(FAILURE, FAILURE, name="primary")
    fallback = RecordingMock(MockStep(), name="fallback")
    router = Router(primary, fallback, clock=clock)

    result = asyncio.run(router.generate_with_attempts(REQUEST))

    assert result.response.provider == "fallback"
    assert result.attempts == 3
    assert primary.budgets == [4, 4]
    assert fallback.budgets == [4]


@pytest.mark.parametrize(("retry_after", "cooldown"), [(7.0, 7.0), (None, 15.0)])
def test_429_skips_same_provider_retry_and_honors_cooldown(
    retry_after: float | None, cooldown: float
) -> None:
    async def run() -> None:
        clock = Clock()
        primary = RecordingMock(
            MockStep(MockOutcome.HTTP_429, retry_after_seconds=retry_after),
            MockStep(),
            name="primary",
        )
        fallback = RecordingMock(MockStep(), MockStep(), name="fallback")
        router = Router(primary, fallback, clock=clock)

        assert (await router.generate(REQUEST)).provider == "fallback"
        clock.now = cooldown - 0.25
        skipped = await router.generate_with_attempts(REQUEST)
        assert skipped.attempts == 1
        assert skipped.response.provider == "fallback"
        clock.now = cooldown
        assert (await router.generate(REQUEST)).provider == "primary"
        assert primary.budgets == [4, 4]
        assert fallback.budgets == [4, 4]

    asyncio.run(run())


def test_attempt_timeout_allows_fallback_with_remaining_budget() -> None:
    clock = Clock()
    primary = RecordingMock(
        MockStep(delay_s=9),
        MockStep(MockOutcome.TIMEOUT, delay_s=0.5),
        name="primary",
        sleep=clock.sleep,
    )
    fallback = RecordingMock(MockStep(delay_s=0.25), name="fallback", sleep=clock.sleep)
    router = Router(primary, fallback, total_timeout_s=5, clock=clock)

    result = asyncio.run(router.generate_with_attempts(REQUEST))

    assert result.response.provider == "fallback"
    assert result.attempts == 3
    assert primary.budgets == [4, 1]
    assert fallback.budgets == [0.5]
    assert clock.now == 4.75


def test_router_enforces_attempt_timeout_if_provider_ignores_it() -> None:
    class BlockingProvider:
        name = "primary"

        async def generate(
            self, request: ProviderRequest, *, timeout_s: float
        ) -> ProviderResponse:
            await asyncio.Event().wait()
            raise AssertionError("blocking provider was released")

    async def run() -> None:
        fallback = RecordingMock(MockStep(), name="fallback")
        router = Router(BlockingProvider(), fallback, attempt_timeout_s=0.01)

        result = await asyncio.wait_for(
            router.generate_with_attempts(REQUEST), timeout=2
        )

        assert result.response.provider == "fallback"
        assert result.attempts == 3

    asyncio.run(run())


def test_consecutive_failures_open_and_success_resets_streak() -> None:
    async def run() -> None:
        clock = Clock()
        primary = RecordingMock(
            FAILURE, MockStep(), FAILURE, FAILURE, FAILURE, name="primary"
        )
        fallback = RecordingMock(MockStep(), MockStep(), MockStep(), name="fallback")
        router = Router(primary, fallback, clock=clock)

        assert (await router.generate(REQUEST)).provider == "primary"
        assert router.primary_breaker.state is BreakerState.CLOSED
        assert (await router.generate(REQUEST)).provider == "fallback"
        assert router.primary_breaker.state is BreakerState.CLOSED
        assert (await router.generate(REQUEST)).provider == "fallback"
        assert router.primary_breaker.state is BreakerState.OPEN
        assert (await router.generate_with_attempts(REQUEST)).attempts == 1
        assert len(primary.budgets) == 5

    asyncio.run(run())


@pytest.mark.parametrize("probe_outcome", [MockOutcome.SUCCESS, MockOutcome.HTTP_500])
def test_one_half_open_probe_runs_and_result_sets_state(
    probe_outcome: MockOutcome,
) -> None:
    async def run() -> None:
        clock = Clock()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def pause_probe(seconds: float) -> None:
            entered.set()
            await release.wait()

        primary = RecordingMock(
            FAILURE,
            MockStep(probe_outcome, delay_s=1),
            MockStep(),
            name="primary",
            sleep=pause_probe,
        )
        fallback = RecordingMock(*(MockStep() for _ in range(6)), name="fallback")
        router = Router(primary, fallback, failure_threshold=1, clock=clock)

        assert (await router.generate(REQUEST)).provider == "fallback"
        assert router.primary_breaker.state is BreakerState.OPEN
        clock.now = 15
        probe = asyncio.create_task(router.generate(REQUEST))
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert router.primary_breaker.state is BreakerState.HALF_OPEN

        contenders = await asyncio.wait_for(
            asyncio.gather(*(router.generate(REQUEST) for _ in range(4))), timeout=2
        )
        assert [response.provider for response in contenders] == ["fallback"] * 4
        assert len(primary.budgets) == 2

        release.set()
        response = await asyncio.wait_for(probe, timeout=2)
        if probe_outcome is MockOutcome.SUCCESS:
            assert response.provider == "primary"
            assert router.primary_breaker.state is BreakerState.CLOSED
        else:
            assert response.provider == "fallback"
            assert router.primary_breaker.state is BreakerState.OPEN
            clock.now = 30
        assert (await router.generate(REQUEST)).provider == "primary"
        assert router.primary_breaker.state is BreakerState.CLOSED

    asyncio.run(run())


def test_late_closed_attempt_cannot_close_newly_open_breaker() -> None:
    async def run() -> None:
        clock = Clock()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def pause(seconds: float) -> None:
            entered.set()
            await release.wait()

        primary = RecordingMock(
            MockStep(delay_s=1), FAILURE, name="primary", sleep=pause
        )
        fallback = RecordingMock(MockStep(), MockStep(), name="fallback")
        router = Router(primary, fallback, failure_threshold=1, clock=clock)

        slow_success = asyncio.create_task(router.generate(REQUEST))
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert (await router.generate(REQUEST)).provider == "fallback"
        assert router.primary_breaker.state is BreakerState.OPEN

        release.set()
        assert (await asyncio.wait_for(slow_success, timeout=2)).provider == "primary"
        assert router.primary_breaker.state is BreakerState.OPEN
        assert (await router.generate(REQUEST)).provider == "fallback"
        assert len(primary.budgets) == 2

    asyncio.run(run())


def test_cancelled_probe_propagates_and_releases_reservation() -> None:
    async def run() -> None:
        clock = Clock()
        entered = asyncio.Event()

        async def pause_probe(seconds: float) -> None:
            entered.set()
            await asyncio.Event().wait()

        primary = RecordingMock(
            FAILURE,
            MockStep(delay_s=1),
            MockStep(),
            name="primary",
            sleep=pause_probe,
        )
        fallback = RecordingMock(MockStep(), name="fallback")
        router = Router(primary, fallback, failure_threshold=1, clock=clock)

        assert (await router.generate(REQUEST)).provider == "fallback"
        clock.now = 15
        probe = asyncio.create_task(router.generate(REQUEST))
        await asyncio.wait_for(entered.wait(), timeout=2)
        probe.cancel()
        with pytest.raises(asyncio.CancelledError):
            await probe

        assert router.primary_breaker.state is BreakerState.HALF_OPEN
        assert (await router.generate(REQUEST)).provider == "primary"
        assert router.primary_breaker.state is BreakerState.CLOSED
        assert len(fallback.budgets) == 1

    asyncio.run(run())


def test_non_retryable_error_neither_falls_back_nor_opens_breaker() -> None:
    async def run() -> None:
        clock = Clock()

        async def fail(seconds: float) -> None:
            raise ProviderError(ProviderErrorKind.INVALID_REQUEST, retryable=False)

        primary = RecordingMock(
            MockStep(delay_s=1), MockStep(), name="primary", sleep=fail
        )
        fallback = RecordingMock(name="fallback")
        router = Router(primary, fallback, failure_threshold=1, clock=clock)

        with pytest.raises(ProviderError) as raised:
            await router.generate(REQUEST)

        assert raised.value.kind is ProviderErrorKind.INVALID_REQUEST
        assert router.primary_breaker.state is BreakerState.CLOSED
        assert (await router.generate(REQUEST)).provider == "primary"
        assert fallback.budgets == []

    asyncio.run(run())


def test_both_providers_unavailable_returns_controlled_503() -> None:
    async def run() -> None:
        clock = Clock()
        primary = RecordingMock(FAILURE, name="primary")
        fallback = RecordingMock(FAILURE, name="fallback")
        router = Router(primary, fallback, failure_threshold=1, clock=clock)

        with pytest.raises(RoutingError) as raised:
            await router.generate(REQUEST)

        assert raised.value.kind is RoutingErrorKind.UPSTREAM_UNAVAILABLE
        assert raised.value.status_code == 503
        assert raised.value.attempts == 2
        assert primary.budgets == fallback.budgets == [4]

        with pytest.raises(RoutingError) as skipped:
            await router.generate(REQUEST)

        assert skipped.value.status_code == 503
        assert skipped.value.attempts == 0

    asyncio.run(run())


def test_total_deadline_caps_fallback_and_returns_controlled_504() -> None:
    clock = Clock()
    primary = RecordingMock(
        MockStep(MockOutcome.TIMEOUT, delay_s=0.75),
        name="primary",
        sleep=clock.sleep,
    )
    fallback = RecordingMock(MockStep(delay_s=10), name="fallback", sleep=clock.sleep)
    router = Router(
        primary,
        fallback,
        total_timeout_s=1,
        failure_threshold=1,
        clock=clock,
    )

    with pytest.raises(RoutingError) as raised:
        asyncio.run(router.generate(REQUEST))

    assert raised.value.kind is RoutingErrorKind.DEADLINE_EXCEEDED
    assert raised.value.status_code == 504
    assert raised.value.attempts == 2
    assert primary.budgets == [1]
    assert fallback.budgets == [0.25]
    assert clock.now == 1


def test_late_provider_error_is_treated_as_attempt_timeout() -> None:
    clock = Clock()

    async def return_late_error(seconds: float) -> None:
        clock.now += 4
        raise ProviderError(ProviderErrorKind.INVALID_REQUEST, retryable=False)

    primary = RecordingMock(
        MockStep(delay_s=1),
        MockStep(delay_s=1),
        name="primary",
        sleep=return_late_error,
    )
    fallback = RecordingMock(MockStep(), name="fallback")
    router = Router(primary, fallback, clock=clock)

    result = asyncio.run(router.generate_with_attempts(REQUEST))

    assert result.response.provider == "fallback"
    assert result.attempts == 3
    assert primary.budgets == [4, 4]
    assert fallback.budgets == [4]


def test_failing_fallback_is_never_retried() -> None:
    clock = Clock()
    primary = RecordingMock(FAILURE, FAILURE, name="primary")
    fallback = RecordingMock(FAILURE, name="fallback")
    router = Router(primary, fallback, clock=clock)

    with pytest.raises(RoutingError) as raised:
        asyncio.run(router.generate(REQUEST))

    assert raised.value.status_code == 503
    assert raised.value.attempts == 3
    assert primary.budgets == [4, 4]
    assert fallback.budgets == [4]


def test_deadline_capped_timeout_with_early_clock_wake_stops_with_504() -> None:
    clock = Clock()

    async def early_sleep(seconds: float) -> None:
        clock.now += max(0.0, seconds - 0.0005)

    primary = RecordingMock(
        MockStep(delay_s=1.0),
        MockStep(text="should not retry"),
        name="primary",
        sleep=early_sleep,
    )
    fallback = RecordingMock(
        MockStep(text="should not fallback"),
        name="fallback",
        sleep=early_sleep,
    )
    router = Router(
        primary,
        fallback,
        total_timeout_s=0.05,
        attempt_timeout_s=4.0,
        failure_threshold=2,
        clock=clock,
    )

    with pytest.raises(RoutingError) as raised:
        asyncio.run(router.generate_with_attempts(REQUEST))

    assert raised.value.kind is RoutingErrorKind.DEADLINE_EXCEEDED
    assert raised.value.status_code == 504
    assert raised.value.attempts == 1
    assert primary.budgets == [0.05]
    assert fallback.budgets == []
    assert router.primary_breaker.state is BreakerState.CLOSED


def test_router_timeout_on_deadline_capped_attempt_stops_without_retry_or_fallback() -> (
    None
):
    class BlockingProvider:
        name = "primary"

        def __init__(self) -> None:
            self.calls = 0

        async def generate(
            self, request: ProviderRequest, *, timeout_s: float
        ) -> ProviderResponse:
            self.calls += 1
            await asyncio.Event().wait()
            raise AssertionError("blocking provider was released")

    clock = Clock()
    primary = BlockingProvider()
    fallback = RecordingMock(MockStep(text="should not fallback"), name="fallback")
    router = Router(
        primary,
        fallback,
        total_timeout_s=0.02,
        attempt_timeout_s=4.0,
        failure_threshold=2,
        clock=clock,
    )

    with pytest.raises(RoutingError) as raised:
        asyncio.run(router.generate_with_attempts(REQUEST))

    assert raised.value.kind is RoutingErrorKind.DEADLINE_EXCEEDED
    assert raised.value.status_code == 504
    assert raised.value.attempts == 1
    assert primary.calls == 1
    assert fallback.budgets == []
    assert router.primary_breaker.state is BreakerState.CLOSED


def test_early_provider_timeout_within_deadline_capped_attempt_still_retries_and_falls_back() -> (
    None
):
    clock = Clock()
    primary = RecordingMock(
        MockStep(MockOutcome.TIMEOUT, delay_s=0.1),
        MockStep(MockOutcome.TIMEOUT, delay_s=0.1),
        name="primary",
        sleep=clock.sleep,
    )
    fallback = RecordingMock(
        MockStep(text="fallback ok", delay_s=0.1),
        name="fallback",
        sleep=clock.sleep,
    )
    router = Router(
        primary,
        fallback,
        total_timeout_s=1.0,
        attempt_timeout_s=4.0,
        clock=clock,
    )

    result = asyncio.run(router.generate_with_attempts(REQUEST))

    assert result.response.provider == "fallback"
    assert result.attempts == 3
    assert primary.budgets == pytest.approx([1.0, 0.9])
    assert fallback.budgets == pytest.approx([0.8])
    assert clock.now == pytest.approx(0.3)


def test_ingress_budget_shrinks_across_retry_and_fallback() -> None:
    clock = Clock()
    primary = RecordingMock(
        MockStep(MockOutcome.HTTP_500, delay_s=0.25),
        MockStep(MockOutcome.HTTP_500, delay_s=0.25),
        sleep=clock.sleep,
        name="primary",
    )
    fallback = RecordingMock(
        MockStep(delay_s=0.125), sleep=clock.sleep, name="fallback"
    )
    router = Router(primary, fallback, total_timeout_s=10, clock=clock)

    result = asyncio.run(router.generate_with_attempts(REQUEST, remaining_s=0.75))

    assert result.response.provider == "fallback"
    assert result.attempts == 3
    assert primary.budgets == [0.75, 0.50]
    assert fallback.budgets == [0.25]
