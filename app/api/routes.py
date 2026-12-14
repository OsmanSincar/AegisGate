import logging
from dataclasses import dataclass, field, replace
from time import monotonic, time
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from app.api.settings import GatewaySettings
from app.api.telemetry import attempt_trace
from app.cache import CacheMode, CacheOutcome, CachePolicy, ExactCache
from app.cache.semantic import SemanticCache
from app.observability.metrics import MetricsService, MetricsStoreUnavailable
from app.observability.models import CacheOutcome as MetricCacheOutcome
from app.providers.base import (
    ProviderError,
    ProviderErrorKind,
    ProviderMessage,
    ProviderRequest,
    ProviderResponse,
)
from app.resilience.router import Router, RoutingError
from app.security import (
    AuthService,
    InvalidAPIKey,
    RateLimiter,
    SecurityStoreUnavailable,
    TenantContext,
)
from app.storage import StorageManager

router = APIRouter()
_LOGGER = logging.getLogger(__name__)
_MAX_BODY_BYTES = 65_536


class GatewayError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.headers = headers or {}

    def response(self, request_id: str) -> JSONResponse:
        return JSONResponse(
            status_code=self.status,
            headers={**self.headers, "X-Request-ID": request_id},
            content={
                "error": {
                    "code": self.code,
                    "message": str(self),
                    "request_id": request_id,
                }
            },
        )


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=16_384)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    model: str = Field(min_length=1, max_length=128)
    messages: list[ChatMessage] = Field(min_length=1, max_length=64)
    temperature: float = Field(default=0, ge=0, le=2)
    max_tokens: int = Field(default=512, ge=1, le=32_768)
    stream: StrictBool = False


@dataclass(frozen=True, slots=True)
class GatewayServices:
    settings: GatewaySettings
    storage: StorageManager
    auth: AuthService | None
    rate_limit: RateLimiter
    exact: ExactCache
    semantic: SemanticCache
    cache_policy: CachePolicy
    route_policy_version: str
    upstream: Router | None
    metrics: MetricsService
    simulated: bool | None = None
    metrics_drops: dict[UUID, int] = field(default_factory=dict)


def _invalid_request() -> GatewayError:
    return GatewayError(422, "invalid_request", "Invalid request")


def _unavailable() -> GatewayError:
    return GatewayError(503, "upstream_unavailable", "No healthy provider")


def _security_unavailable() -> GatewayError:
    return GatewayError(503, "security_store_unavailable", "Security store unavailable")


async def _parse_chat(request: Request) -> ChatRequest:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_BODY_BYTES:
            raise _invalid_request()
        body.extend(chunk)
    try:
        chat = ChatRequest.model_validate_json(body)
    except ValidationError:
        raise _invalid_request() from None
    if (
        chat.stream
        or not chat.model.strip()
        or any(not message.content.strip() for message in chat.messages)
    ):
        raise _invalid_request()
    return chat


def _cache_mode(request: Request) -> CacheMode:
    values = request.headers.getlist("x-cache-mode")
    if len(values) > 1:
        raise _invalid_request()
    try:
        return CacheMode(values[0]) if values else CacheMode.OFF
    except ValueError:
        raise _invalid_request() from None


async def _authenticate(request: Request, services: GatewayServices) -> TenantContext:
    auth_headers = request.headers.getlist("authorization")
    parts = auth_headers[0].split() if len(auth_headers) == 1 else []
    try:
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise InvalidAPIKey()
        if services.auth is None:
            raise SecurityStoreUnavailable()
        return await services.auth.authenticate(parts[1])
    except InvalidAPIKey:
        raise GatewayError(
            401,
            "invalid_api_key",
            "Invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except SecurityStoreUnavailable:
        raise _security_unavailable() from None


def _cache_scope(
    request: Request, settings: GatewaySettings, tenant: TenantContext
) -> TenantContext:
    scopes = request.headers.getlist("x-cache-scope")
    if not scopes:
        return tenant
    if len(scopes) != 1 or scopes[0] not in settings.key_scopes.get(tenant.key_id, ()):
        raise _invalid_request()
    return replace(tenant, user_scope=f"{tenant.key_id}:{scopes[0]}")


async def _enforce_rate_limit(services: GatewayServices, tenant: TenantContext) -> None:
    try:
        limit = await services.rate_limit.allow(tenant)
    except SecurityStoreUnavailable:
        raise _security_unavailable() from None
    if not limit.allowed:
        raise GatewayError(
            429,
            "rate_limit_exceeded",
            "Rate limit exceeded",
            headers={"Retry-After": str(limit.retry_after_seconds or 1)},
        )


async def _generate(
    services: GatewayServices, request: ProviderRequest
) -> ProviderResponse:
    if services.upstream is None:
        raise _unavailable()
    try:
        return await services.upstream.generate(request)
    except RoutingError as error:
        if error.status_code == 504:
            raise GatewayError(
                504, "deadline_exceeded", "Request deadline exceeded"
            ) from None
        raise _unavailable() from None
    except ProviderError as error:
        if error.kind is ProviderErrorKind.INVALID_REQUEST:
            raise _invalid_request() from None
        raise _unavailable() from None


def _completion(
    request: ProviderRequest, answer: ProviderResponse, outcome: CacheOutcome
) -> JSONResponse:
    usage = answer.usage
    return JSONResponse(
        headers={
            "X-Request-ID": request.request_id,
            "X-Cache": outcome.value,
            "X-Provider": answer.provider,
        },
        content={
            "id": f"chatcmpl-{request.request_id}",
            "object": "chat.completion",
            "created": int(time()),
            "model": request.model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": answer.text},
                    "finish_reason": answer.finish_reason,
                }
            ],
            "usage": (
                None
                if usage is None
                else {
                    "prompt_tokens": usage.prompt_tokens,
                    "completion_tokens": usage.completion_tokens,
                    "total_tokens": usage.total_tokens,
                }
            ),
        },
    )


@router.post("/v1/chat/completions")
async def chat_completions(request: Request) -> JSONResponse:
    request_id = uuid4().hex
    started = monotonic()
    services: GatewayServices = request.app.state.gateway
    tenant: TenantContext | None = None
    outcome = CacheOutcome.BYPASS
    response: ProviderResponse | None = None
    attempts = []
    trace_token = attempt_trace.set(attempts)
    try:
        chat = await _parse_chat(request)
        mode = _cache_mode(request)
        tenant = await _authenticate(request, services)
        await _enforce_rate_limit(services, tenant)
        if chat.model not in tenant.allowed_models:
            raise _invalid_request()
        scoped_tenant = _cache_scope(request, services.settings, tenant)
        upstream_request = ProviderRequest(
            model=chat.model,
            messages=tuple(
                ProviderMessage(message.role, message.content)
                for message in chat.messages
            ),
            temperature=chat.temperature,
            max_tokens=chat.max_tokens,
            request_id=request_id,
        )

        async def generate() -> ProviderResponse:
            return await _generate(services, upstream_request)

        result = await services.semantic.resolve(
            services.exact,
            scoped_tenant,
            upstream_request,
            generate=generate,
            policy=services.cache_policy,
            routing_policy_version=services.route_policy_version,
            mode=mode,
        )
        outcome = result.outcome
        response = result.response
        http_response = _completion(upstream_request, response, outcome)
    except GatewayError as error:
        http_response = error.response(request_id)
    except Exception:
        _LOGGER.error("gateway request failed")
        http_response = _unavailable().response(request_id)
    finally:
        attempt_trace.reset(trace_token)

    # Unknown credentials have no verified tenant under which to persist telemetry.
    if tenant is not None:
        try:
            metric = services.metrics.build_record(
                request_id=request_id,
                tenant=tenant,
                cache_outcome=MetricCacheOutcome(outcome.value),
                latency_ms=(monotonic() - started) * 1000,
                status=http_response.status_code,
                provider_attempts=attempts,
                simulated=services.simulated,
                response=response,
            )
            written = await services.metrics.record(metric)
        except Exception as error:
            services.metrics._record_drop(type(error).__name__)
            written = False
        if not written:
            services.metrics_drops[tenant.tenant_id] = (
                services.metrics_drops.get(tenant.tenant_id, 0) + 1
            )
    return http_response


@router.get("/health/ready")
async def readiness(request: Request) -> JSONResponse:
    services: GatewayServices = request.app.state.gateway
    health = await services.storage.readiness()
    return JSONResponse(
        status_code=health.http_status_code, content=health.model_dump(mode="json")
    )


@router.get("/metrics")
async def metrics(request: Request) -> JSONResponse:
    request_id = uuid4().hex
    services: GatewayServices = request.app.state.gateway
    try:
        tenant = await _authenticate(request, services)
        summary = await services.metrics.query_tenant_summary(tenant)
    except GatewayError as error:
        return error.response(request_id)
    except MetricsStoreUnavailable:
        return GatewayError(
            503, "metrics_store_unavailable", "Metrics store unavailable"
        ).response(request_id)
    content = summary.model_dump(mode="json")
    content["dropped_metrics_count"] = services.metrics_drops.get(tenant.tenant_id, 0)
    return JSONResponse(headers={"X-Request-ID": request_id}, content=content)
