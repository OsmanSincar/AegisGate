import asyncio
import json
from collections.abc import Awaitable, Callable

import httpx
import pytest

from app.providers.base import (
    BaseProvider,
    ProviderError,
    ProviderErrorKind,
    ProviderMessage,
    ProviderRequest,
    ProviderResponse,
    ProviderUsage,
)
from app.providers.gemini import GeminiProvider
from app.providers.groq import GroqProvider
from app.resilience import Router

REQUEST = ProviderRequest(
    model="chat",
    messages=(
        ProviderMessage("system", "Instructions"),
        ProviderMessage("user", "First"),
        ProviderMessage("assistant", "Previous answer"),
        ProviderMessage("user", "Second"),
    ),
    temperature=0.25,
    max_tokens=37,
    request_id="req-test",
)
MOCK_CREDENTIAL = "mock-credential"
Adapter = type[GeminiProvider] | type[GroqProvider]
Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


def generate(
    adapter: Adapter,
    handler: Handler,
    *,
    timeout_s: float = 2,
    request: ProviderRequest = REQUEST,
) -> ProviderResponse:
    async def run() -> ProviderResponse:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), follow_redirects=True
        ) as client:
            provider: BaseProvider = adapter(
                client, api_key=MOCK_CREDENTIAL, models={"chat": "test-model"}
            )
            return await provider.generate(request, timeout_s=timeout_s)

    return asyncio.run(run())


def test_gemini_translates_roles_and_normalizes_visible_text_and_usage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "test-model:generateContent"
        )
        assert request.headers["x-goog-api-key"] == MOCK_CREDENTIAL
        assert json.loads(request.content) == {
            "systemInstruction": {"parts": [{"text": "Instructions"}]},
            "contents": [
                {"role": "user", "parts": [{"text": "First"}]},
                {"role": "model", "parts": [{"text": "Previous answer"}]},
                {"role": "user", "parts": [{"text": "Second"}]},
            ],
            "generationConfig": {"temperature": 0.25, "maxOutputTokens": 37},
        }
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "MAX_TOKENS",
                        "content": {
                            "parts": [
                                {"text": "hidden", "thought": True},
                                {"text": "Hello"},
                                {"text": " world"},
                            ]
                        },
                    }
                ],
                "modelVersion": "test-model-version",
                "usageMetadata": {
                    "promptTokenCount": 11,
                    "candidatesTokenCount": 4,
                    "thoughtsTokenCount": 3,
                    "totalTokenCount": 18,
                },
            },
        )

    response = generate(GeminiProvider, handler)

    assert response == ProviderResponse(
        "Hello world",
        "test-model-version",
        "gemini",
        "length",
        ProviderUsage(11, 4, 18, billable_output_tokens=7),
    )


def test_groq_sends_chat_completion_and_normalizes_response_and_usage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == "https://api.groq.com/openai/v1/chat/completions"
        assert request.headers["authorization"] == f"Bearer {MOCK_CREDENTIAL}"
        assert json.loads(request.content) == {
            "model": "test-model",
            "messages": [
                {"role": "system", "content": "Instructions"},
                {"role": "user", "content": "First"},
                {"role": "assistant", "content": "Previous answer"},
                {"role": "user", "content": "Second"},
            ],
            "temperature": 0.25,
            "max_completion_tokens": 37,
            "stream": False,
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Hello"}, "finish_reason": "stop"}],
                "model": "test-model-revision",
                "usage": {
                    "prompt_tokens": 11,
                    "completion_tokens": 4,
                    "total_tokens": 15,
                },
            },
        )

    response = generate(GroqProvider, handler)

    assert response == ProviderResponse(
        "Hello", "test-model-revision", "groq", "stop", ProviderUsage(11, 4, 15)
    )


@pytest.fixture(params=[GeminiProvider, GroqProvider], ids=["gemini", "groq"])
def adapter(request: pytest.FixtureRequest) -> Adapter:
    return request.param


@pytest.mark.parametrize(
    ("status", "kind", "retryable"),
    [
        (302, ProviderErrorKind.INVALID_RESPONSE, True),
        (400, ProviderErrorKind.INVALID_REQUEST, False),
        (401, ProviderErrorKind.AUTHENTICATION, False),
        (403, ProviderErrorKind.AUTHENTICATION, False),
        (404, ProviderErrorKind.INVALID_REQUEST, False),
        (408, ProviderErrorKind.TIMEOUT, True),
        (422, ProviderErrorKind.INVALID_REQUEST, False),
        (500, ProviderErrorKind.UPSTREAM_5XX, True),
        (503, ProviderErrorKind.UPSTREAM_5XX, True),
        (504, ProviderErrorKind.UPSTREAM_5XX, True),
    ],
)
def test_http_errors_are_normalized_without_retries_or_redirects(
    adapter: Adapter, status: int, kind: ProviderErrorKind, retryable: bool
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            status,
            content=b"raw upstream diagnostic",
            headers={"Location": "https://unexpected.invalid/"},
        )

    with pytest.raises(ProviderError) as raised:
        generate(adapter, handler)

    assert len(requests) == 1
    assert raised.value.kind is kind
    assert raised.value.retryable is retryable
    assert raised.value.retry_after_seconds is None
    assert str(raised.value) == kind.value


@pytest.mark.parametrize(
    ("header", "delay"),
    [
        (" 7 ", 7),
        ("0", 0),
        ("Thu, 01 Jan 1970 00:00:12 GMT", 7),
        ("Thu, 01 Jan 1970 00:00:01 GMT", 0),
        ("nonsense", None),
        ("-1", None),
        ("9" * 400, None),
        (None, None),
    ],
)
def test_429_normalizes_retry_after(
    adapter: Adapter,
    monkeypatch: pytest.MonkeyPatch,
    header: str | None,
    delay: float | None,
) -> None:
    monkeypatch.setattr("app.providers.groq.time", lambda: 5.0)

    def handler(request: httpx.Request) -> httpx.Response:
        headers = {} if header is None else {"Retry-After": header}
        return httpx.Response(429, headers=headers)

    with pytest.raises(ProviderError) as raised:
        generate(adapter, handler)

    assert raised.value.kind is ProviderErrorKind.RATE_LIMIT
    assert raised.value.retryable is True
    assert raised.value.retry_after_seconds == delay


@pytest.mark.parametrize(
    ("exception", "kind"),
    [
        (httpx.ReadTimeout, ProviderErrorKind.TIMEOUT),
        (httpx.ConnectError, ProviderErrorKind.NETWORK),
    ],
)
def test_transport_error_normalization(
    adapter: Adapter, exception: type[httpx.TransportError], kind: ProviderErrorKind
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.extensions["timeout"] == {
            "connect": 1.25,
            "read": 1.25,
            "write": 1.25,
            "pool": 1.25,
        }
        raise exception("raw transport diagnostic", request=request)

    with pytest.raises(ProviderError) as raised:
        generate(adapter, handler, timeout_s=1.25)

    assert raised.value.kind is kind
    assert raised.value.retryable is True
    assert str(raised.value) == kind.value


def test_total_attempt_timeout_cancels_blocked_transport(adapter: Adapter) -> None:
    async def run() -> None:
        transport_cancelled = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            try:
                await asyncio.Event().wait()
            finally:
                transport_cancelled.set()
            raise AssertionError("blocked transport returned")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = adapter(
                client, api_key=MOCK_CREDENTIAL, models={"chat": "model"}
            )
            with pytest.raises(ProviderError) as raised:
                await asyncio.wait_for(provider.generate(REQUEST, timeout_s=0.05), 2)

        assert transport_cancelled.is_set()
        assert raised.value.kind is ProviderErrorKind.TIMEOUT
        assert raised.value.retryable is True

    asyncio.run(run())


def test_external_cancellation_propagates(adapter: Adapter) -> None:
    async def run() -> None:
        started = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("blocked transport returned")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = adapter(
                client, api_key=MOCK_CREDENTIAL, models={"chat": "model"}
            )
            task = asyncio.create_task(provider.generate(REQUEST, timeout_s=2))
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())


def test_unconfigured_alias_never_calls_transport(adapter: Adapter) -> None:
    request = ProviderRequest("unconfigured", REQUEST.messages, 0, 32, "unknown")

    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("HTTP attempted for unconfigured alias")

    with pytest.raises(ProviderError) as raised:
        generate(adapter, handler, request=request)

    assert raised.value.kind is ProviderErrorKind.INVALID_REQUEST
    assert raised.value.retryable is False


def test_expired_timeout_never_calls_transport(adapter: Adapter) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("HTTP attempted after deadline")

    with pytest.raises(ProviderError) as raised:
        generate(adapter, handler, timeout_s=0)

    assert raised.value.kind is ProviderErrorKind.TIMEOUT


@pytest.mark.parametrize("body", [b"not json", b"[]", b"{}"])
def test_invalid_success_response_is_normalized(adapter: Adapter, body: bytes) -> None:
    with pytest.raises(ProviderError) as raised:
        generate(adapter, lambda request: httpx.Response(200, content=body))

    assert raised.value.kind is ProviderErrorKind.INVALID_RESPONSE
    assert raised.value.retryable is True


def test_missing_or_malformed_usage_remains_unknown(adapter: Adapter) -> None:
    if adapter is GeminiProvider:
        body = {
            "candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": "OK"}]}}
            ],
            "usageMetadata": {
                "promptTokenCount": True,
                "candidatesTokenCount": 1,
                "totalTokenCount": 2,
            },
        }
    else:
        body = {"choices": [{"finish_reason": "stop", "message": {"content": "OK"}}]}

    assert generate(adapter, lambda request: httpx.Response(200, json=body)) == (
        ProviderResponse("OK", "test-model", adapter.name, "stop")
    )


@pytest.mark.parametrize(
    ("adapter_class", "body"),
    [
        (GeminiProvider, {"promptFeedback": {"blockReason": "SAFETY"}}),
        (GeminiProvider, {"candidates": [{"finishReason": "PROHIBITED_CONTENT"}]}),
        (GroqProvider, {"choices": [{"finish_reason": "content_filter"}]}),
    ],
)
def test_filtered_requests_are_non_retryable(
    adapter_class: Adapter, body: dict[str, object]
) -> None:
    with pytest.raises(ProviderError) as raised:
        generate(adapter_class, lambda request: httpx.Response(200, json=body))

    assert raised.value.kind is ProviderErrorKind.INVALID_REQUEST
    assert raised.value.retryable is False


def test_router_can_retry_gemini_and_fall_back_to_groq() -> None:
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "generativelanguage.googleapis.com":
            return httpx.Response(500)
        assert request.url.host == "api.groq.com"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "fallback"}, "finish_reason": "stop"}
                ]
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            models = {"chat": "model"}
            primary = GeminiProvider(client, api_key=MOCK_CREDENTIAL, models=models)
            fallback = GroqProvider(client, api_key=MOCK_CREDENTIAL, models=models)
            result = await Router(primary, fallback).generate_with_attempts(REQUEST)

        assert result.response.provider == "groq"
        assert result.attempts == 3
        assert hosts == ["generativelanguage.googleapis.com"] * 2 + ["api.groq.com"]

    asyncio.run(run())


def test_gemini_thinking_tokens_present_absent_and_malformed_cost() -> None:
    from decimal import Decimal

    from app.observability.models import CacheOutcome, TokenUsageMetric
    from app.observability.pricing import ModelPrice, PricingCatalog

    catalog = PricingCatalog(
        version="fixture-v1",
        source="https://pricing.example.invalid/gemini",
        effective_date="2026-12-15",
        prices=[
            ModelPrice(
                provider="gemini",
                model="test-model",
                input_per_million_usd=Decimal("1.00"),
                output_per_million_usd=Decimal("2.00"),
                source="https://pricing.example.invalid/gemini",
                effective_date="2026-12-15",
            )
        ],
    )

    def _gemini_resp(usage_metadata: dict[str, object]) -> ProviderResponse:
        body = {
            "candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": "OK"}]}}
            ],
            "modelVersion": "test-model",
            "usageMetadata": usage_metadata,
        }
        return generate(GeminiProvider, lambda _req: httpx.Response(200, json=body))

    # 1. Thinking tokens present: 10 prompt, 5 candidate, 20 thinking, 35 total -> $0.00006000
    present = _gemini_resp(
        {
            "promptTokenCount": 10,
            "candidatesTokenCount": 5,
            "thoughtsTokenCount": 20,
            "totalTokenCount": 35,
        }
    )
    assert present.usage == ProviderUsage(10, 5, 35, billable_output_tokens=25)
    present_cost = catalog.estimate(
        provider=present.provider,
        actual_model=present.actual_model,
        usage=TokenUsageMetric.from_provider_usage(present.usage),
        cache_outcome=CacheOutcome.MISS,
    )
    assert present_cost.estimated_cost == Decimal("0.00006000")

    # 2. Thinking tokens absent: 10 prompt, 5 candidate, 15 total -> $0.00002000
    absent = _gemini_resp(
        {
            "promptTokenCount": 10,
            "candidatesTokenCount": 5,
            "totalTokenCount": 15,
        }
    )
    assert absent.usage == ProviderUsage(10, 5, 15)
    absent_cost = catalog.estimate(
        provider=absent.provider,
        actual_model=absent.actual_model,
        usage=TokenUsageMetric.from_provider_usage(absent.usage),
        cache_outcome=CacheOutcome.MISS,
    )
    assert absent_cost.estimated_cost == Decimal("0.00002000")

    # 3. Thinking tokens malformed: public usage kept, billable_output_known=False, cost=None
    for bad_thoughts in ("20", -1, True, 1.5, None):
        malformed = _gemini_resp(
            {
                "promptTokenCount": 10,
                "candidatesTokenCount": 5,
                "thoughtsTokenCount": bad_thoughts,
                "totalTokenCount": 35,
            }
        )
        assert malformed.usage == ProviderUsage(
            10, 5, 35, billable_output_tokens=None, billable_output_known=False
        )
        malformed_cost = catalog.estimate(
            provider=malformed.provider,
            actual_model=malformed.actual_model,
            usage=TokenUsageMetric.from_provider_usage(malformed.usage),
            cache_outcome=CacheOutcome.MISS,
        )
        assert malformed_cost.estimated_cost is None
        assert malformed_cost.pricing_version is None


def test_groq_parity_does_not_double_count_reasoning_tokens() -> None:
    from decimal import Decimal

    from app.observability.models import CacheOutcome, TokenUsageMetric
    from app.observability.pricing import ModelPrice, PricingCatalog

    catalog = PricingCatalog(
        version="fixture-v1",
        source="https://pricing.example.invalid/groq",
        effective_date="2026-12-15",
        prices=[
            ModelPrice(
                provider="groq",
                model="test-model",
                input_per_million_usd=Decimal("1.00"),
                output_per_million_usd=Decimal("2.00"),
                source="https://pricing.example.invalid/groq",
                effective_date="2026-12-15",
            )
        ],
    )
    body = {
        "model": "test-model",
        "choices": [{"finish_reason": "stop", "message": {"content": "OK"}}],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 25,
            "total_tokens": 35,
            "completion_tokens_details": {"reasoning_tokens": 20},
        },
    }
    resp = generate(GroqProvider, lambda _req: httpx.Response(200, json=body))
    assert resp.usage == ProviderUsage(10, 25, 35)
    cost = catalog.estimate(
        provider=resp.provider,
        actual_model=resp.actual_model,
        usage=TokenUsageMetric.from_provider_usage(resp.usage),
        cache_outcome=CacheOutcome.MISS,
    )
    assert cost.estimated_cost == Decimal("0.00006000")


def test_multiple_leading_system_messages_preserve_order_across_fallback() -> None:
    req = ProviderRequest(
        model="chat",
        messages=(
            ProviderMessage("system", "Rule 1"),
            ProviderMessage("system", "Rule 2"),
            ProviderMessage("user", "Hello"),
            ProviderMessage("assistant", "Hi"),
            ProviderMessage("user", "Follow-up"),
        ),
        temperature=0.0,
        max_tokens=32,
        request_id="req-multi-sys",
    )
    seen_payloads: dict[str, dict[str, object]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_payloads[request.url.host] = json.loads(request.content)
        if request.url.host == "generativelanguage.googleapis.com":
            return httpx.Response(500)
        return httpx.Response(
            200,
            json={
                "model": "groq-model",
                "choices": [{"finish_reason": "stop", "message": {"content": "OK"}}],
            },
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            models = {"chat": "model"}
            primary = GeminiProvider(client, api_key=MOCK_CREDENTIAL, models=models)
            fallback = GroqProvider(client, api_key=MOCK_CREDENTIAL, models=models)
            result = await Router(primary, fallback).generate_with_attempts(req)
            assert result.response.provider == "groq"

    asyncio.run(run())

    assert seen_payloads["generativelanguage.googleapis.com"]["systemInstruction"] == {
        "parts": [{"text": "Rule 1"}, {"text": "Rule 2"}]
    }
    assert seen_payloads["api.groq.com"]["messages"] == [
        {"role": "system", "content": "Rule 1"},
        {"role": "system", "content": "Rule 2"},
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi"},
        {"role": "user", "content": "Follow-up"},
    ]


@pytest.mark.parametrize(
    "bad_messages",
    [
        (ProviderMessage("user", "Hi"), ProviderMessage("system", "Late")),
        (
            ProviderMessage("system", "First"),
            ProviderMessage("user", "Hi"),
            ProviderMessage("system", "Interleaved"),
            ProviderMessage("user", "Again"),
        ),
        (ProviderMessage("system", "System only"),),
    ],
)
def test_interleaved_and_system_only_messages_rejected_before_outbound_dispatch(
    adapter: Adapter, bad_messages: tuple[ProviderMessage, ...]
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={})

    bad_req = ProviderRequest(
        model="chat",
        messages=bad_messages,
        temperature=0.0,
        max_tokens=16,
        request_id="req-bad-msg",
    )
    with pytest.raises(ProviderError) as raised:
        generate(adapter, handler, request=bad_req)

    assert raised.value.kind is ProviderErrorKind.INVALID_REQUEST
    assert raised.value.retryable is False
    assert calls == 0
