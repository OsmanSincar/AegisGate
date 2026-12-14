import json
from os import environ
from pathlib import Path
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.cache.embedding import DEFAULT_MODEL_DIR
from app.cache.policy import CachePolicy, _hash_json
from app.observability.pricing import ModelPrice, PricingCatalog


class PricingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    source: str
    effective_date: str
    prices: tuple[ModelPrice, ...] = ()

    def catalog(self) -> PricingCatalog:
        return PricingCatalog(
            version=self.version,
            source=self.source,
            effective_date=self.effective_date,
            prices=self.prices,
        )


class GatewaySettings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    hmac_secret: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    gemini_models: dict[str, str] = Field(default_factory=dict)
    groq_models: dict[str, str] = Field(default_factory=dict)
    tenant_models: dict[UUID, frozenset[str]] = Field(default_factory=dict)
    key_scopes: dict[UUID, frozenset[str]] = Field(default_factory=dict)
    exact_allowlist: dict[UUID, frozenset[str]] = Field(default_factory=dict)
    faq_allowlist: dict[UUID, dict[str, str]] = Field(default_factory=dict)
    model_dir: Path = DEFAULT_MODEL_DIR
    pricing: PricingSettings | None = None
    requests_per_window: int = Field(default=60, gt=0)
    rate_window_s: int = Field(default=60, gt=0)
    total_timeout_s: float = Field(default=12, gt=0)
    attempt_timeout_s: float = Field(default=4, gt=0)
    failure_threshold: int = Field(default=3, gt=0)
    cooldown_s: float = Field(default=15, ge=0)
    route_version: str = Field(default="v1", min_length=1)
    cache_version: str = Field(default="v1", min_length=1)

    @classmethod
    def from_env(cls) -> Self:
        try:
            values = json.loads(environ.get("AEGISGATE_GATEWAY_CONFIG", "{}"))
            if not isinstance(values, dict):
                raise ValueError
            values.update(
                hmac_secret=environ.get("AEGISGATE_API_KEY_HMAC_SECRET") or None,
                gemini_api_key=environ.get("GEMINI_API_KEY") or None,
                groq_api_key=environ.get("GROQ_API_KEY") or None,
            )
            return cls.model_validate(values)
        except ValueError:
            raise ValueError("Invalid gateway configuration") from None

    def cache_policy(self) -> CachePolicy:
        version = _hash_json(
            {
                "version": self.cache_version,
                "exact": {
                    str(tenant): sorted(values)
                    for tenant, values in self.exact_allowlist.items()
                },
                "faq": {
                    str(tenant): values for tenant, values in self.faq_allowlist.items()
                },
            }
        )
        return CachePolicy(
            version=version,
            exact_allowlist=self.exact_allowlist,
            faq_allowlist=self.faq_allowlist,
        )

    def route_policy_version(self, provider_names: tuple[str, ...]) -> str:
        route = self.model_dump(
            mode="json",
            include={
                "route_version",
                "gemini_models",
                "groq_models",
                "total_timeout_s",
                "attempt_timeout_s",
                "failure_threshold",
                "cooldown_s",
            },
        )
        route["providers"] = provider_names
        return _hash_json(route)
