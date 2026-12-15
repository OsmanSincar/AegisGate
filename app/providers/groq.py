import asyncio
from collections.abc import Mapping
from datetime import UTC
from email.utils import parsedate_to_datetime
from math import isfinite
from os import environ
from time import time
from typing import Any

import httpx

from app.providers.base import (
    ProviderError,
    ProviderErrorKind,
    ProviderRequest,
    ProviderResponse,
    ProviderUsage,
    validate_message_sequence,
)

_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"


class GroqProvider:
    """Groq text chat adapter. The caller owns the injected HTTP client."""

    name = "groq"

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        api_key: str,
        models: Mapping[str, str],
        base_url: str | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("Groq API key is required")
        self._client = client
        self._api_key = api_key
        self._models = dict(models)
        resolved_base = (
            base_url or environ.get("AEGISGATE_GROQ_BASE_URL") or _CHAT_URL
        ).strip()
        self._chat_url = resolved_base.rstrip("/")

    async def generate(
        self, request: ProviderRequest, *, timeout_s: float
    ) -> ProviderResponse:
        model = self._models.get(request.model)
        if not model:
            raise ProviderError(ProviderErrorKind.INVALID_REQUEST, retryable=False)
        validate_message_sequence(request.messages)

        payload = await _post_json(
            self._client,
            self._chat_url,
            headers={"Authorization": f"Bearer {self._api_key}"},
            body={
                "model": model,
                "messages": [
                    {"role": message.role, "content": message.content}
                    for message in request.messages
                ],
                "temperature": request.temperature,
                "max_completion_tokens": request.max_tokens,
                "stream": False,
            },
            timeout_s=timeout_s,
        )

        try:
            choice = payload["choices"][0]
            finish = choice["finish_reason"]
            if finish == "content_filter":
                raise ProviderError(ProviderErrorKind.INVALID_REQUEST, retryable=False)
            text = choice["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ProviderError(
                ProviderErrorKind.INVALID_RESPONSE, retryable=True
            ) from None

        actual_model = payload.get("model", model)
        if (
            not isinstance(text, str)
            or not isinstance(actual_model, str)
            or not actual_model
        ):
            raise ProviderError(ProviderErrorKind.INVALID_RESPONSE, retryable=True)
        if finish not in ("stop", "length"):
            raise ProviderError(ProviderErrorKind.INVALID_RESPONSE, retryable=True)
        return ProviderResponse(
            text=text,
            actual_model=actual_model,
            provider=self.name,
            finish_reason=finish,
            usage=_read_usage(
                payload.get("usage"),
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
            ),
        )


async def _post_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: Mapping[str, str],
    body: dict[str, Any],
    timeout_s: float,
) -> dict[str, Any]:
    """Make one bounded HTTP attempt for either adapter and normalize failures."""
    if not isfinite(timeout_s) or timeout_s <= 0:
        raise ProviderError(ProviderErrorKind.TIMEOUT, retryable=True)

    try:
        async with asyncio.timeout(timeout_s):
            response = await client.post(
                url,
                headers=headers,
                json=body,
                timeout=timeout_s,
                follow_redirects=False,
                auth=None,
            )
    except (TimeoutError, httpx.TimeoutException):
        raise ProviderError(ProviderErrorKind.TIMEOUT, retryable=True) from None
    except httpx.DecodingError:
        raise ProviderError(
            ProviderErrorKind.INVALID_RESPONSE, retryable=True
        ) from None
    except httpx.TransportError:
        raise ProviderError(ProviderErrorKind.NETWORK, retryable=True) from None

    status = response.status_code
    if status == 429:
        raise ProviderError(
            ProviderErrorKind.RATE_LIMIT,
            retryable=True,
            retry_after_seconds=_retry_after_seconds(
                response.headers.get("Retry-After")
            ),
        )
    if status == 408:
        raise ProviderError(ProviderErrorKind.TIMEOUT, retryable=True)
    if status in (401, 403):
        raise ProviderError(ProviderErrorKind.AUTHENTICATION, retryable=False)
    if 400 <= status < 500:
        raise ProviderError(ProviderErrorKind.INVALID_REQUEST, retryable=False)
    if 500 <= status < 600:
        raise ProviderError(ProviderErrorKind.UPSTREAM_5XX, retryable=True)
    if not response.is_success:
        raise ProviderError(ProviderErrorKind.INVALID_RESPONSE, retryable=True)

    try:
        payload = response.json()
    except ValueError:
        raise ProviderError(
            ProviderErrorKind.INVALID_RESPONSE, retryable=True
        ) from None

    if not isinstance(payload, dict):
        raise ProviderError(ProviderErrorKind.INVALID_RESPONSE, retryable=True)
    return payload


def _retry_after_seconds(header: str | None) -> float | None:
    if header is None:
        return None
    value = header.strip()
    if value.isascii() and value.isdecimal():
        delay = float(value)
        return delay if isfinite(delay) else None
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=UTC)
        return max(0.0, date.timestamp() - time())
    except (ValueError, OverflowError, OSError):
        return None


def _read_usage(
    data: object, prompt_key: str, completion_key: str, total_key: str
) -> ProviderUsage | None:
    if not isinstance(data, dict):
        return None
    prompt = data.get(prompt_key)
    completion = data.get(completion_key)
    total = data.get(total_key)
    if all(type(count) is int and count >= 0 for count in (prompt, completion, total)):
        return ProviderUsage(prompt, completion, total)
    return None
