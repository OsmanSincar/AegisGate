from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.providers.base import ProviderResponse


class CacheMode(StrEnum):
    OFF = "off"
    EXACT = "exact"
    SEMANTIC = "semantic"


class CacheOutcome(StrEnum):
    HIT_L1 = "HIT-L1"
    HIT_L2 = "HIT-L2"
    MISS = "MISS"
    BYPASS = "BYPASS"


@dataclass(frozen=True, slots=True)
class CacheContext:
    tenant_id: UUID
    user_scope: str
    logical_model: str
    routing_policy_version: str
    system_prompt_hash: str
    generation_params_hash: str
    policy_version: str


@dataclass(frozen=True, slots=True)
class CacheEntry:
    answer: ProviderResponse
    expires_at: datetime
    approved_intent: str | None = None

    def __post_init__(self) -> None:
        if self.expires_at.utcoffset() is None:
            raise ValueError("Cache expiry must include a timezone")


@dataclass(frozen=True, slots=True)
class ExactCacheResult:
    response: ProviderResponse
    outcome: CacheOutcome
