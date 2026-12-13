from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

import httpx

from app.providers.base import (
    ProviderError,
    ProviderErrorKind,
    ProviderRequest,
    ProviderResponse,
)
from app.providers.groq import _post_json, _read_usage

_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
_FINISH_REASONS = {"STOP": "stop", "MAX_TOKENS": "length", "CONTINUATION": "length"}
_FILTERED_REASONS = {
    "SAFETY",
    "RECITATION",
    "BLOCKLIST",
    "PROHIBITED_CONTENT",
    "SPII",
    "IMAGE_SAFETY",
    "IMAGE_PROHIBITED_CONTENT",
    "IMAGE_RECITATION",
    "ESCALATION",
    "PUP_LIMITED_DISABLED",
}


class GeminiProvider:
    """Gemini text generation adapter. The caller owns the injected HTTP client."""

    name = "gemini"

    def __init__(
        self, client: httpx.AsyncClient, *, api_key: str, models: Mapping[str, str]
    ) -> None:
        if not api_key.strip():
            raise ValueError("Gemini API key is required")
        self._client = client
        self._api_key = api_key
        self._models = {
            alias: model.removeprefix("models/") for alias, model in models.items()
        }

    async def generate(
        self, request: ProviderRequest, *, timeout_s: float
    ) -> ProviderResponse:
        model = self._models.get(request.model)
        if not model:
            raise ProviderError(ProviderErrorKind.INVALID_REQUEST, retryable=False)

        system_parts = []
        contents = []
        for message in request.messages:
            part = {"text": message.content}
            if message.role == "system":
                system_parts.append(part)
            else:
                role = "model" if message.role == "assistant" else "user"
                contents.append({"role": role, "parts": [part]})

        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": request.temperature,
                "maxOutputTokens": request.max_tokens,
            },
        }
        if system_parts:
            body["systemInstruction"] = {"parts": system_parts}

        payload = await _post_json(
            self._client,
            f"{_MODELS_URL}/{quote(model, safe='')}:generateContent",
            headers={"x-goog-api-key": self._api_key},
            body=body,
            timeout_s=timeout_s,
        )

        feedback = payload.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason") not in (
            None,
            "",
            "BLOCK_REASON_UNSPECIFIED",
        ):
            raise ProviderError(ProviderErrorKind.INVALID_REQUEST, retryable=False)

        try:
            candidate = payload["candidates"][0]
            finish = candidate["finishReason"]
            if isinstance(finish, str) and finish in _FILTERED_REASONS:
                raise ProviderError(ProviderErrorKind.INVALID_REQUEST, retryable=False)
            parts = candidate["content"]["parts"]
        except (KeyError, IndexError, TypeError):
            raise ProviderError(
                ProviderErrorKind.INVALID_RESPONSE, retryable=True
            ) from None

        if not isinstance(parts, list):
            raise ProviderError(ProviderErrorKind.INVALID_RESPONSE, retryable=True)
        text_parts = [
            part["text"]
            for part in parts
            if isinstance(part, dict)
            and isinstance(part.get("text"), str)
            and part.get("thought") is not True
        ]
        actual_model = payload.get("modelVersion", model)
        if not text_parts or not isinstance(actual_model, str) or not actual_model:
            raise ProviderError(ProviderErrorKind.INVALID_RESPONSE, retryable=True)
        if not isinstance(finish, str) or finish not in _FINISH_REASONS:
            raise ProviderError(ProviderErrorKind.INVALID_RESPONSE, retryable=True)
        return ProviderResponse(
            text="".join(text_parts),
            actual_model=actual_model,
            provider=self.name,
            finish_reason=_FINISH_REASONS[finish],
            usage=_read_usage(
                payload.get("usageMetadata"),
                "promptTokenCount",
                "candidatesTokenCount",
                "totalTokenCount",
            ),
        )
