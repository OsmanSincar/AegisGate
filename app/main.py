from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Literal

import httpx
from fastapi import FastAPI

from app.api.routes import GatewayServices, router
from app.api.settings import GatewaySettings
from app.api.telemetry import ObservedProvider
from app.cache import ExactCache
from app.cache.semantic import SemanticCache
from app.config import Settings
from app.observability.metrics import MetricsService, _is_simulated_provider
from app.providers.base import BaseProvider
from app.providers.gemini import GeminiProvider
from app.providers.groq import GroqProvider
from app.resilience.router import Router
from app.security import AuthService, RateLimiter
from app.storage import StorageConfig, StorageManager


def create_app(
    *,
    gateway_settings: GatewaySettings | None = None,
    storage_config: StorageConfig | None = None,
    providers: tuple[BaseProvider, BaseProvider] | None = None,
) -> FastAPI:
    settings = Settings.from_env()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        config = (
            gateway_settings
            if gateway_settings is not None
            else GatewaySettings.from_env()
        )
        async with AsyncExitStack() as resources:
            storage = StorageManager(storage_config)
            resources.push_async_callback(storage.shutdown)
            await storage.startup(run_migrations=True)
            auth = None
            if config.hmac_secret is not None:
                auth = AuthService(
                    storage.postgres,
                    hmac_secret=config.hmac_secret.get_secret_value().encode(),
                    allowed_models=config.tenant_models,
                )
            available_providers = providers
            if (
                available_providers is None
                and config.gemini_api_key
                and config.groq_api_key
            ):
                if (
                    not config.gemini_models
                    or config.gemini_models.keys() != config.groq_models.keys()
                ):
                    raise ValueError(
                        "Configure the same logical aliases for both providers"
                    )
                client = await resources.enter_async_context(
                    httpx.AsyncClient(trust_env=False)
                )
                available_providers = (
                    GeminiProvider(
                        client,
                        api_key=config.gemini_api_key.get_secret_value(),
                        models=config.gemini_models,
                    ),
                    GroqProvider(
                        client,
                        api_key=config.groq_api_key.get_secret_value(),
                        models=config.groq_models,
                    ),
                )
            upstream = None
            if available_providers is not None:
                primary, fallback = available_providers
                upstream = Router(
                    ObservedProvider(primary),
                    ObservedProvider(fallback),
                    total_timeout_s=config.total_timeout_s,
                    attempt_timeout_s=config.attempt_timeout_s,
                    failure_threshold=config.failure_threshold,
                    cooldown_s=config.cooldown_s,
                )
            provider_names = tuple(
                provider.name for provider in (available_providers or ())
            )
            simulated = (
                True
                if provider_names and all(map(_is_simulated_provider, provider_names))
                else None
            )
            ttl_s = storage.config.default_cache_ttl_s
            services = GatewayServices(
                settings=config,
                storage=storage,
                auth=auth,
                rate_limit=RateLimiter(
                    storage.redis,
                    quota=config.requests_per_window,
                    window_s=config.rate_window_s,
                ),
                exact=ExactCache(storage.redis, ttl_s=ttl_s),
                semantic=await SemanticCache.start(
                    storage.postgres, model_dir=config.model_dir, ttl_s=ttl_s
                ),
                cache_policy=config.cache_policy(),
                route_policy_version=config.route_policy_version(provider_names),
                simulated=simulated,
                upstream=upstream,
                metrics=MetricsService(
                    storage.postgres,
                    pricing_catalog=config.pricing.catalog()
                    if config.pricing
                    else None,
                ),
            )
            resources.push_async_callback(services.drain_request_cleanup)
            application.state.gateway = services
            try:
                yield
            finally:
                del application.state.gateway

    application = FastAPI(title=settings.app_name, lifespan=lifespan)

    @application.get("/health/live")
    async def liveness() -> dict[str, Literal["ok"]]:
        return {"status": "ok"}

    application.include_router(router)
    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    from app.storage import run_async

    run_async(uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8000)).serve())
