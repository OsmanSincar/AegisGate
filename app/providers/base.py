from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal, Protocol


@dataclass(frozen=True, slots=True)
class ProviderMessage:
    role: Literal["system", "user", "assistant"]
    content: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ProviderRequest:
    model: str
    messages: tuple[ProviderMessage, ...] = field(repr=False)
    temperature: float
    max_tokens: int
    request_id: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "messages", tuple(self.messages))


@dataclass(frozen=True, slots=True)
class ProviderUsage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    billable_output_tokens: int | None = None
    billable_output_known: bool = True


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    text: str = field(repr=False)
    actual_model: str
    provider: str
    finish_reason: str
    usage: ProviderUsage | None = None


class ProviderErrorKind(StrEnum):
    INVALID_REQUEST = "invalid_request"
    AUTHENTICATION = "authentication"
    RATE_LIMIT = "rate_limit"
    UPSTREAM_5XX = "upstream_5xx"
    NETWORK = "network"
    TIMEOUT = "timeout"
    INVALID_RESPONSE = "invalid_response"


class ProviderError(Exception):
    """A normalized upstream failure with no raw response body."""

    def __init__(
        self,
        kind: ProviderErrorKind,
        *,
        retryable: bool,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(kind.value)
        self.kind = kind
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds


class BaseProvider(Protocol):
    name: str

    async def generate(
        self, request: ProviderRequest, *, timeout_s: float
    ) -> ProviderResponse: ...


def validate_message_sequence(messages: Sequence[ProviderMessage]) -> None:
    """Enforce a leading-only system block with at least one non-system message."""
    if not messages:
        raise ProviderError(ProviderErrorKind.INVALID_REQUEST, retryable=False)
    seen_non_system = False
    for message in messages:
        if message.role == "system":
            if seen_non_system:
                raise ProviderError(ProviderErrorKind.INVALID_REQUEST, retryable=False)
        else:
            seen_non_system = True
    if not seen_non_system:
        raise ProviderError(ProviderErrorKind.INVALID_REQUEST, retryable=False)
