import json
from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from app.cache.types import CacheMode
from app.providers.base import ProviderRequest, ProviderResponse
from app.security.auth import TenantContext

_MAX_PARAPHRASES_PER_INTENT = 32


def _hash_json(value: object) -> str:
    canonical = json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return sha256(canonical.encode("ascii")).hexdigest()


def _generation_params(request: ProviderRequest) -> dict[str, int | float]:
    return {
        "temperature": float(request.temperature or 0),
        "max_tokens": request.max_tokens,
    }


def canonical_request_hash(request: ProviderRequest) -> str:
    """Hash ordered message roles and text with the effective model and parameters."""
    return _hash_json(
        {
            "model": request.model,
            "messages": [
                (message.role, message.content) for message in request.messages
            ],
            "generation": _generation_params(request),
        }
    )


def is_cacheable_response(response: ProviderResponse) -> bool:
    """Require a complete, nonblank answer in addition to request eligibility."""
    return response.finish_reason == "stop" and bool(response.text.strip())


@dataclass(frozen=True, slots=True)
class CacheDecision:
    exact_allowed: bool = False
    approved_intent: str | None = None


class CachePolicy:
    """Only server-approved request fingerprints are eligible for caching."""

    def __init__(
        self,
        *,
        version: str,
        exact_allowlist: Mapping[UUID, Collection[str]] | None = None,
        faq_allowlist: Mapping[UUID, Mapping[str, str]] | None = None,
    ) -> None:
        if not version.strip():
            raise ValueError("Cache policy version is required")
        self._version = version
        self._exact = {
            tenant: frozenset(requests)
            for tenant, requests in (exact_allowlist or {}).items()
        }
        self._faq = {
            tenant: dict(requests) for tenant, requests in (faq_allowlist or {}).items()
        }
        for requests in self._faq.values():
            for intent, count in Counter(requests.values()).items():
                if not intent.strip() or count > _MAX_PARAPHRASES_PER_INTENT:
                    raise ValueError(
                        "Invalid curated FAQ intent or too many approved paraphrases"
                    )

    @property
    def version(self) -> str:
        return self._version

    def evaluate(
        self,
        tenant: TenantContext,
        request: ProviderRequest,
        *,
        mode: CacheMode = CacheMode.OFF,
    ) -> CacheDecision:
        if (
            mode is CacheMode.OFF
            or request.temperature != 0
            or request.max_tokens <= 0
            or request.model not in tenant.allowed_models
            or not request.messages
        ):
            return CacheDecision()

        fingerprint = canonical_request_hash(request)
        if mode is CacheMode.EXACT:
            return CacheDecision(fingerprint in self._exact.get(tenant.tenant_id, ()))
        if mode is CacheMode.SEMANTIC and _is_single_turn(request):
            intent = self._faq.get(tenant.tenant_id, {}).get(fingerprint)
            if intent is not None:
                return CacheDecision(exact_allowed=True, approved_intent=intent)
        return CacheDecision()


def _is_single_turn(request: ProviderRequest) -> bool:
    return request.messages[-1].role == "user" and all(
        message.role == "system" for message in request.messages[:-1]
    )
