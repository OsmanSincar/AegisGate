import asyncio
from dataclasses import FrozenInstanceError

import pytest

from app.providers import (
    BaseProvider,
    MockOutcome,
    MockProvider,
    MockStep,
    ProviderError,
    ProviderErrorKind,
    ProviderMessage,
    ProviderRequest,
    ProviderResponse,
    ProviderUsage,
)

REQUEST = ProviderRequest(
    "logical-model", (ProviderMessage("user", "Hello"),), 0, 32, "r1"
)


def test_request_and_messages_are_immutable() -> None:
    messages = [ProviderMessage("user", "Hello")]
    request = ProviderRequest("model", messages, 0, 32, "r1")
    messages.clear()

    assert request.messages == (ProviderMessage("user", "Hello"),)
    with pytest.raises(FrozenInstanceError):
        request.messages[0].content = "Changed"


def test_scripted_success_preserves_response_fields_and_order() -> None:
    usage = ProviderUsage(prompt_tokens=3, completion_tokens=2, total_tokens=5)
    delays: list[float] = []

    async def record_delay(seconds: float) -> None:
        delays.append(seconds)

    async def run() -> None:
        provider: BaseProvider = MockProvider(
            [
                MockStep(
                    delay_s=0.25,
                    text="First",
                    actual_model="actual-model",
                    finish_reason="length",
                    usage=usage,
                ),
                MockStep(text="Second"),
            ],
            name="test-provider",
            sleep=record_delay,
        )

        assert await provider.generate(REQUEST, timeout_s=1) == ProviderResponse(
            "First", "actual-model", "test-provider", "length", usage
        )
        assert await provider.generate(REQUEST, timeout_s=1) == ProviderResponse(
            "Second", "logical-model", "test-provider", "stop"
        )
        assert delays == [0.25]
        with pytest.raises(RuntimeError, match="script exhausted"):
            await provider.generate(REQUEST, timeout_s=1)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("outcome", "kind", "retry_after"),
    [
        (MockOutcome.HTTP_500, ProviderErrorKind.UPSTREAM_5XX, None),
        (MockOutcome.HTTP_429, ProviderErrorKind.RATE_LIMIT, 3.0),
        (MockOutcome.HTTP_429, ProviderErrorKind.RATE_LIMIT, None),
        (MockOutcome.TIMEOUT, ProviderErrorKind.TIMEOUT, None),
    ],
)
def test_scripted_errors_do_not_retry(
    outcome: MockOutcome, kind: ProviderErrorKind, retry_after: float | None
) -> None:
    async def run() -> None:
        provider = MockProvider(
            [MockStep(outcome, retry_after_seconds=retry_after), MockStep()]
        )

        with pytest.raises(ProviderError) as raised:
            await provider.generate(REQUEST, timeout_s=1)

        assert raised.value.kind is kind
        assert raised.value.retryable is True
        assert raised.value.retry_after_seconds == retry_after
        assert (await provider.generate(REQUEST, timeout_s=1)).text == "mock response"

    asyncio.run(run())


@pytest.mark.parametrize("delay_s", [0.5, 1.0])
def test_delay_at_or_beyond_attempt_budget_times_out(delay_s: float) -> None:
    delays: list[float] = []

    async def record_delay(seconds: float) -> None:
        delays.append(seconds)

    provider = MockProvider([MockStep(delay_s=delay_s)], sleep=record_delay)
    with pytest.raises(ProviderError) as raised:
        asyncio.run(provider.generate(REQUEST, timeout_s=0.5))

    assert raised.value.kind is ProviderErrorKind.TIMEOUT
    assert raised.value.retryable is True
    assert delays == [0.5]


def test_expired_budget_does_not_consume_script_step() -> None:
    async def run() -> None:
        provider = MockProvider([MockStep(text="first")])

        with pytest.raises(ProviderError) as raised:
            await provider.generate(REQUEST, timeout_s=0)

        assert raised.value.kind is ProviderErrorKind.TIMEOUT
        assert (await provider.generate(REQUEST, timeout_s=1)).text == "first"

    asyncio.run(run())


def test_scripted_cancellation_stays_cancellation() -> None:
    provider = MockProvider([MockStep(MockOutcome.CANCELLED)])

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(provider.generate(REQUEST, timeout_s=1))


def test_cancelling_in_flight_attempt_propagates_and_preserves_next_step() -> None:
    async def run() -> None:
        entered_sleep = asyncio.Event()

        async def block(seconds: float) -> None:
            entered_sleep.set()
            await asyncio.Future()

        provider = MockProvider(
            [MockStep(delay_s=1), MockStep(text="next")], sleep=block
        )
        task = asyncio.create_task(provider.generate(REQUEST, timeout_s=10))
        await entered_sleep.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert (await provider.generate(REQUEST, timeout_s=1)).text == "next"

    asyncio.run(run())
