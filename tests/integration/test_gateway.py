import asyncio
import os
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr

from app.api.routes import GatewayServices
from app.api.settings import GatewaySettings
from app.cache import canonical_request_hash, exact_cache_key
from app.cache.embedding import DEFAULT_MODEL_DIR, EmbeddingUnavailable
from app.main import create_app
from app.providers import (
    MockOutcome,
    MockProvider,
    MockStep,
    ProviderError,
    ProviderErrorKind,
    ProviderMessage,
    ProviderRequest,
    ProviderUsage,
)
from app.security import TenantContext
from app.storage import StorageConfig, run_async
from scripts.provision_key import provision_key
from tests.storage.test_storage_integration import (
    isolated_storage_config as isolated_storage_config,
)

OPEN = "What time does the store open?"
PARAPHRASE = "At what time does the store open?"
CLOSE = "What time does the store close?"
SYSTEM = "Use public store information."
USAGE = ProviderUsage(3, 2, 5)


def _request(text: str = OPEN) -> ProviderRequest:
    return ProviderRequest(
        "faq",
        (ProviderMessage("system", SYSTEM), ProviderMessage("user", text)),
        0,
        32,
        "fingerprint",
    )


@dataclass
class Gateway:
    client: AsyncClient
    services: GatewayServices
    keys: tuple[str, str, str]
    tenants: tuple[UUID, UUID]
    primary: AsyncMock
    fallback: AsyncMock

    def headers(self, key: int = 0, **headers: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.keys[key]}", **headers}

    async def chat(
        self, text: str = OPEN, *, mode: str = "off", key: int = 0
    ) -> Response:
        return await self.client.post(
            "/v1/chat/completions",
            headers=self.headers(key, **{"X-Cache-Mode": mode}),
            json=self.payload(text),
        )

    @staticmethod
    def payload(text: str = OPEN) -> dict:
        return {
            "model": "faq",
            "max_tokens": 32,
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": text},
            ],
        }


@asynccontextmanager
async def _gateway(
    storage: StorageConfig,
    *,
    primary_steps: tuple[MockStep, ...] = (
        MockStep(text="primary answer", usage=USAGE),
    ),
    fallback_steps: tuple[MockStep, ...] = (),
    model_dir: Path = Path("models/nonexistent-gateway-test-model"),
    quota: int = 60,
    total_timeout_s: float = 12,
    attempt_timeout_s: float = 4,
    cooldown_s: float = 15,
    failure_threshold: int = 3,
    primary_provider: MockProvider | None = None,
) -> AsyncIterator[Gateway]:
    tenants = uuid4(), uuid4()
    secret = secrets.token_urlsafe(32)
    approvals = {
        canonical_request_hash(_request(text)): intent
        for text, intent in (
            (OPEN, "opening"),
            (PARAPHRASE, "opening"),
            (CLOSE, "closing"),
        )
    }
    settings = GatewaySettings(
        hmac_secret=SecretStr(secret),
        tenant_models={tenant: {"faq"} for tenant in tenants},
        exact_allowlist={tenant: set(approvals) for tenant in tenants},
        faq_allowlist={tenant: approvals for tenant in tenants},
        model_dir=model_dir,
        requests_per_window=quota,
        total_timeout_s=total_timeout_s,
        attempt_timeout_s=attempt_timeout_s,
        cooldown_s=cooldown_s,
        failure_threshold=failure_threshold,
    )
    primary = primary_provider or MockProvider(primary_steps, name="mock-primary")
    fallback = MockProvider(fallback_steps, name="chaos-fallback")
    with (
        patch.object(primary, "generate", wraps=primary.generate) as primary_spy,
        patch.object(fallback, "generate", wraps=fallback.generate) as fallback_spy,
    ):
        app = create_app(
            gateway_settings=settings,
            storage_config=storage,
            providers=(primary, fallback),
        )
        async with app.router.lifespan_context(app):
            services = app.state.gateway
            async with services.storage.postgres.pool.connection() as conn:
                for tenant in tenants:
                    await conn.execute(
                        "INSERT INTO tenants (id, name) VALUES (%s, %s)",
                        (tenant, "test"),
                    )
            a = await provision_key(
                services.storage.postgres,
                tenant_id=tenants[0],
                hmac_secret=secret.encode(),
            )
            a_second = await provision_key(
                services.storage.postgres,
                tenant_id=tenants[0],
                hmac_secret=secret.encode(),
            )
            b = await provision_key(
                services.storage.postgres,
                tenant_id=tenants[1],
                hmac_secret=secret.encode(),
            )
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://gateway.test"
            ) as client:
                yield Gateway(
                    client,
                    services,
                    (a, a_second, b),
                    tenants,
                    primary_spy,
                    fallback_spy,
                )

        assert not services.storage.postgres.is_open
        assert not services.storage.redis.is_open
        assert not hasattr(app.state, "gateway")


def _error(response: Response, status: int, code: str) -> None:
    assert response.status_code == status
    problem = response.json()["error"]
    assert problem["code"] == code
    assert problem["request_id"] == response.headers["X-Request-ID"]
    assert set(problem) == {"code", "message", "request_id"}


def test_missing_model_starts_and_exact_hit_uses_no_provider(
    isolated_storage_config: StorageConfig,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def run() -> None:
        async with _gateway(
            isolated_storage_config, model_dir=tmp_path / "missing"
        ) as gateway:
            assert (await gateway.client.get("/health/live")).json() == {"status": "ok"}
            readiness = await gateway.client.get("/health/ready")
            assert readiness.status_code == 200
            assert readiness.json() == {
                "status": "ready",
                "dependencies": {"postgres": "ok", "redis": "ok"},
            }

            first = await gateway.chat(mode="semantic")
            hit = await gateway.chat(mode="semantic")
            assert first.status_code == hit.status_code == 200
            assert first.headers["X-Cache"] == "MISS"
            assert hit.headers["X-Cache"] == "HIT-L1"
            assert first.headers["X-Request-ID"] != hit.headers["X-Request-ID"]
            assert (
                first.headers["X-Provider"]
                == hit.headers["X-Provider"]
                == "mock-primary"
            )
            assert first.json()["id"] == "chatcmpl-" + first.headers["X-Request-ID"]
            assert first.json()["model"] == "faq"
            assert first.json()["object"] == "chat.completion"
            assert first.json()["choices"] == [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "primary answer"},
                    "finish_reason": "stop",
                }
            ]
            assert first.json()["usage"] == {
                "prompt_tokens": 3,
                "completion_tokens": 2,
                "total_tokens": 5,
            }
            assert hit.json()["usage"] is None
            gateway.primary.assert_awaited_once()
            gateway.fallback.assert_not_awaited()

            metrics = (
                await gateway.client.get("/metrics", headers=gateway.headers())
            ).json()
            assert metrics["tenant_id"] == str(gateway.tenants[0])
            assert metrics["cache_outcomes"]["HIT-L1"] == 1
            assert metrics["simulated_usage"]["total_tokens"] == 5
            assert metrics["upstream_usage"]["total_tokens"] == 0
            assert metrics["estimated_cost_usd"] is None
            records = await gateway.services.metrics.list_tenant_records(
                gateway.tenants[0]
            )
            by_id = {row.request_id: row for row in records}
            assert not by_id[hit.headers["X-Request-ID"]].provider_attempts
            assert (
                by_id[first.headers["X-Request-ID"]].provider_attempts[0].outcome
                == "ok"
            )

    run_async(run())
    assert "Semantic cache disabled: local embedding model unavailable" in caplog.text


def test_validation_and_failed_auth_do_not_invoke_cache_or_provider(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        async with _gateway(isolated_storage_config, primary_steps=()) as gateway:
            previous_keys = set(
                await gateway.services.storage.redis.client.keys("aegis:v1:exact:*")
            )
            with patch.object(
                gateway.services.semantic, "resolve", new_callable=AsyncMock
            ) as cache:
                missing = await gateway.client.post(
                    "/v1/chat/completions", json=gateway.payload()
                )
                _error(missing, 401, "invalid_api_key")
                assert missing.headers["www-authenticate"] == "Bearer"
                invalid = await gateway.client.post(
                    "/v1/chat/completions",
                    json=gateway.payload(),
                    headers={"Authorization": f"Bearer ag_{secrets.token_urlsafe(32)}"},
                )
                _error(invalid, 401, "invalid_api_key")
                auth = gateway.services.auth
                assert auth is not None
                tenant = await auth.authenticate(gateway.keys[0])
                async with gateway.services.storage.postgres.pool.connection() as conn:
                    await conn.execute(
                        "UPDATE api_keys SET revoked_at = CURRENT_TIMESTAMP WHERE id = %s",
                        (tenant.key_id,),
                    )
                revoked = await gateway.chat(mode="exact")
                _error(revoked, 401, "invalid_api_key")
                _error(
                    await gateway.client.get("/metrics", headers=gateway.headers()),
                    401,
                    "invalid_api_key",
                )
                for payload in (
                    {"messages": []},
                    gateway.payload() | {"stream": True},
                    gateway.payload() | {"unsupported": "private diagnostic"},
                    gateway.payload() | {"max_tokens": "32"},
                    gateway.payload()
                    | {"messages": [{"role": "user", "content": " "}]},
                    gateway.payload("x" * 66_000),
                ):
                    response = await gateway.client.post(
                        "/v1/chat/completions", json=payload, headers=gateway.headers(1)
                    )
                    _error(response, 422, "invalid_request")
                    assert "private diagnostic" not in response.text
                malformed = await gateway.client.post(
                    "/v1/chat/completions",
                    content=b"{invalid",
                    headers=gateway.headers(1),
                )
                _error(malformed, 422, "invalid_request")
                denied_model = await gateway.client.post(
                    "/v1/chat/completions",
                    json=gateway.payload() | {"model": "unlisted"},
                    headers=gateway.headers(1),
                )
                _error(denied_model, 422, "invalid_request")
                cache.assert_not_awaited()
                gateway.primary.assert_not_awaited()
                gateway.fallback.assert_not_awaited()
                assert (
                    set(
                        await gateway.services.storage.redis.client.keys(
                            "aegis:v1:exact:*"
                        )
                    )
                    == previous_keys
                )
            assert (
                await gateway.client.get("/metrics", headers=gateway.headers(1))
            ).json()["total_requests"] == 1

    run_async(run())


def test_api_isolates_tenants_and_keys_and_ignores_client_tenant_identifiers(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        steps = tuple(MockStep(text=text, usage=USAGE) for text in ("A1", "A2", "B"))
        async with _gateway(isolated_storage_config, primary_steps=steps) as gateway:
            for key, answer in enumerate(("A1", "A2", "B")):
                result = await gateway.client.post(
                    "/v1/chat/completions",
                    json=gateway.payload(),
                    headers=gateway.headers(
                        key,
                        **{
                            "X-Cache-Mode": "exact",
                            "X-Tenant-ID": str(gateway.tenants[0]),
                        },
                    ),
                )
                assert result.headers["X-Cache"] == "MISS"
                assert result.json()["choices"][0]["message"]["content"] == answer
            for key, answer in enumerate(("A1", "A2", "B")):
                hit = await gateway.chat(mode="exact", key=key)
                assert hit.headers["X-Cache"] == "HIT-L1"
                assert hit.json()["choices"][0]["message"]["content"] == answer
            assert gateway.primary.await_count == 3
            other = await gateway.client.get(
                f"/metrics?tenant_id={gateway.tenants[0]}",
                headers=gateway.headers(2, **{"X-Tenant-ID": str(gateway.tenants[0])}),
            )
            assert other.json()["tenant_id"] == str(gateway.tenants[1])
            assert other.json()["total_requests"] == 2
            assert other.json()["simulated_usage"]["total_tokens"] == 5
            assert (
                await gateway.client.get("/metrics", headers=gateway.headers())
            ).json()["total_requests"] == 4

    run_async(run())


def test_api_rejects_unverified_user_scope(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        async with _gateway(isolated_storage_config, primary_steps=()) as gateway:
            response = await gateway.client.post(
                "/v1/chat/completions",
                json=gateway.payload(),
                headers=gateway.headers(
                    **{"X-Cache-Mode": "exact", "X-Cache-Scope": "forged"}
                ),
            )
            _error(response, 422, "invalid_request")
            gateway.primary.assert_not_awaited()

    run_async(run())


def test_real_onnx_l2_hit_promotes_to_l1_and_runtime_embedding_error_bypasses(
    isolated_storage_config: StorageConfig,
) -> None:
    model_dir = Path(os.environ.get("AEGISGATE_TEST_MODEL_DIR", str(DEFAULT_MODEL_DIR)))
    assert (model_dir / "model.onnx").is_file(), (
        "Install the pinned model from TASK-008"
    )

    async def run() -> None:
        steps = (
            MockStep(text="9 a.m.", usage=USAGE),
            MockStep(text="6 p.m.", usage=USAGE),
        )
        async with _gateway(
            isolated_storage_config, primary_steps=steps, model_dir=model_dir
        ) as gateway:
            embedding = gateway.services.semantic._embedding
            assert embedding is not None
            with patch.object(embedding, "embed", wraps=embedding.embed) as embed:
                assert (await gateway.chat(mode="semantic")).headers[
                    "X-Cache"
                ] == "MISS"
                l2 = await gateway.chat(PARAPHRASE, mode="semantic")
                assert l2.headers["X-Cache"] == "HIT-L2"
                assert l2.json()["choices"][0]["message"]["content"] == "9 a.m."
                assert l2.json()["usage"] is None
                assert (await gateway.chat(PARAPHRASE, mode="semantic")).headers[
                    "X-Cache"
                ] == "HIT-L1"
                assert embed.await_count == 2
                gateway.primary.assert_awaited_once()

                auth = gateway.services.auth
                assert auth is not None
                tenant = await auth.authenticate(gateway.keys[0])
                promoted_key = exact_cache_key(
                    tenant,
                    _request(PARAPHRASE),
                    routing_policy_version=gateway.services.route_policy_version,
                    policy_version=gateway.services.cache_policy.version,
                )
                promoted = await gateway.services.exact.get(promoted_key)
                async with gateway.services.storage.postgres.pool.connection() as conn:
                    row = await (
                        await conn.execute(
                            "SELECT expires_at FROM semantic_entries WHERE tenant_id = %s",
                            (tenant.tenant_id,),
                        )
                    ).fetchone()
                assert (
                    row is not None
                    and promoted is not None
                    and promoted.expires_at == row[0]
                )

            with patch.object(embedding, "embed", side_effect=EmbeddingUnavailable):
                bypass = await gateway.chat(CLOSE, mode="semantic")
            assert bypass.headers["X-Cache"] == "BYPASS"
            assert bypass.json()["choices"][0]["message"]["content"] == "6 p.m."
            assert gateway.primary.await_count == 2

    run_async(run())


def test_redis_cache_failure_bypasses_but_security_store_failure_denies(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        async with _gateway(isolated_storage_config) as gateway:
            auth = gateway.services.auth
            assert auth is not None
            tenant: TenantContext = await auth.authenticate(gateway.keys[0])
            key = exact_cache_key(
                tenant,
                _request(),
                routing_policy_version=gateway.services.route_policy_version,
                policy_version=gateway.services.cache_policy.version,
            )
            redis = gateway.services.storage.redis.client
            await redis.lpush(key, "wrong Redis data type")
            await redis.expire(key, 30)
            assert (await gateway.chat(mode="exact")).headers["X-Cache"] == "BYPASS"
            gateway.primary.assert_awaited_once()
            await redis.execute_command("CLIENT", "PAUSE", 600, "ALL")
            with patch.object(gateway.services.rate_limit, "_timeout_s", 0.03):
                _error(
                    await gateway.chat(mode="exact"), 503, "security_store_unavailable"
                )
            gateway.primary.assert_awaited_once()
            assert await redis.ping()

    run_async(run())


def test_concurrent_tenant_quota_and_retry_after(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        async with _gateway(
            isolated_storage_config,
            quota=2,
            primary_steps=tuple(MockStep() for _ in range(3)),
        ) as gateway:
            results = await asyncio.gather(*(gateway.chat(key=i % 2) for i in range(8)))
            assert sum(response.status_code == 200 for response in results) == 2
            for denied in (
                response for response in results if response.status_code != 200
            ):
                _error(denied, 429, "rate_limit_exceeded")
                assert 0 < int(denied.headers["Retry-After"]) <= 60
            assert (await gateway.chat(key=2)).status_code == 200
            assert gateway.primary.await_count == 3

    run_async(run())


@pytest.mark.parametrize(
    ("primary", "fallback", "statuses", "attempt_counts", "kinds"),
    [
        (
            (MockStep(MockOutcome.HTTP_500),) * 2,
            (MockStep(text="fallback"),),
            (200,),
            (3,),
            ("upstream_5xx", "upstream_5xx", None),
        ),
        (
            (MockStep(MockOutcome.HTTP_429, retry_after_seconds=60),),
            (MockStep(), MockStep()),
            (200, 200),
            (2, 1),
            ("rate_limit", None),
        ),
        (
            (MockStep(MockOutcome.TIMEOUT),) * 2,
            (MockStep(),),
            (200,),
            (3,),
            ("timeout", "timeout", None),
        ),
        (
            (MockStep(MockOutcome.HTTP_500),) * 2,
            (MockStep(MockOutcome.HTTP_500),),
            (503,),
            (3,),
            ("upstream_5xx",) * 3,
        ),
    ],
    ids=["retry-fallback", "429-cooldown", "timeout-fallback", "503"],
)
def test_resilience_records_actual_attempts_and_safe_statuses(
    isolated_storage_config: StorageConfig,
    primary,
    fallback,
    statuses,
    attempt_counts,
    kinds,
) -> None:
    async def run() -> None:
        async with _gateway(
            isolated_storage_config,
            primary_steps=primary,
            fallback_steps=fallback,
        ) as gateway:
            first = None
            for status, attempts in zip(statuses, attempt_counts, strict=True):
                result = await gateway.chat()
                assert result.status_code == status
                if status == 200:
                    assert result.headers["X-Provider"] == "chaos-fallback"
                else:
                    _error(result, status, "upstream_unavailable")
                records = await gateway.services.metrics.list_tenant_records(
                    gateway.tenants[0]
                )
                metric = next(
                    record
                    for record in records
                    if record.request_id == result.headers["X-Request-ID"]
                )
                assert metric.status == status
                assert metric.simulated and metric.estimated_cost is None
                assert len(metric.provider_attempts) == attempts
                if first is None:
                    first = metric
            assert first is not None
            assert (
                tuple(attempt.error_kind for attempt in first.provider_attempts)
                == kinds
            )

    run_async(run())


@pytest.mark.parametrize("stall_metrics", [False, True], ids=["persisted", "dropped"])
def test_deadline_attempt_metrics_use_only_the_remaining_budget(
    isolated_storage_config: StorageConfig, stall_metrics: bool
) -> None:
    async def run() -> None:
        budget_s = 0.05
        async with _gateway(
            isolated_storage_config, total_timeout_s=budget_s
        ) as gateway:
            services = gateway.services
            upstream = services.upstream
            assert upstream is not None
            now = 0.0
            cancelled = asyncio.Event()

            def clock() -> float:
                return now

            async def time_out(*args, timeout_s: float) -> None:
                nonlocal now
                now += timeout_s
                raise ProviderError(ProviderErrorKind.TIMEOUT, retryable=True)

            async def stall_write(metric) -> None:
                nonlocal now
                now = budget_s
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()

            # Advance time at the provider and write boundaries so CI scheduling
            # cannot consume the telemetry budget in the successful-write case.
            with (
                patch("app.api.routes.perf_counter", clock),
                patch.object(upstream, "_clock", clock),
                patch.object(gateway.primary, "side_effect", time_out),
                patch.object(
                    services.metrics,
                    "record",
                    wraps=services.metrics.record,
                    side_effect=stall_write if stall_metrics else None,
                ) as record,
            ):
                response = await asyncio.wait_for(gateway.chat(), timeout=3)
                if stall_metrics:
                    await asyncio.wait_for(cancelled.wait(), timeout=2)

            _error(response, 504, "deadline_exceeded")
            gateway.primary.assert_awaited_once()
            gateway.fallback.assert_not_awaited()
            record.assert_awaited_once()
            (metric,) = record.await_args.args
            assert metric.request_id == response.headers["X-Request-ID"]
            assert metric.status == 504
            assert metric.simulated and metric.estimated_cost is None
            assert tuple(a.error_kind for a in metric.provider_attempts) == ("timeout",)

            tenant = gateway.tenants[0]
            assert services.metrics.dropped_count == int(stall_metrics)
            assert services.metrics_drops.get(tenant, 0) == int(stall_metrics)
            records = await services.metrics.list_tenant_records(tenant)
            assert records == ([] if stall_metrics else [metric])

    run_async(run())


def test_metrics_database_failure_does_not_invalidate_success_or_leak_drops(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        async with _gateway(isolated_storage_config) as gateway:
            services = gateway.services
            with patch.object(services.metrics, "_timeout_s", 0.05):
                async with services.storage.postgres.pool.connection() as blocked:
                    await blocked.execute(
                        "LOCK TABLE request_metrics IN ACCESS EXCLUSIVE MODE"
                    )
                    response = await gateway.chat()
                    assert response.status_code == 200
                    assert (
                        response.json()["choices"][0]["message"]["content"]
                        == "primary answer"
                    )
                    _error(
                        await gateway.client.get("/metrics", headers=gateway.headers()),
                        503,
                        "metrics_store_unavailable",
                    )
            assert services.metrics.dropped_count == 1
            own = await gateway.client.get("/metrics", headers=gateway.headers())
            other = await gateway.client.get("/metrics", headers=gateway.headers(2))
            assert own.json()["dropped_metrics_count"] == 1
            assert other.json()["dropped_metrics_count"] == 0

    run_async(run())


def test_verified_scope_cannot_share_a_cache_entry_between_keys(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        steps = (MockStep(text="first key"), MockStep(text="second key"))
        async with _gateway(isolated_storage_config, primary_steps=steps) as gateway:
            auth = gateway.services.auth
            assert auth is not None
            for key in gateway.keys[:2]:
                tenant = await auth.authenticate(key)
                gateway.services.settings.key_scopes[tenant.key_id] = frozenset(
                    {"shared-view"}
                )
            for key, answer in enumerate(("first key", "second key")):
                headers = gateway.headers(
                    key, **{"X-Cache-Mode": "exact", "X-Cache-Scope": "shared-view"}
                )
                response = await gateway.client.post(
                    "/v1/chat/completions", json=gateway.payload(), headers=headers
                )
                assert response.headers["X-Cache"] == "MISS"
                hit = await gateway.client.post(
                    "/v1/chat/completions", json=gateway.payload(), headers=headers
                )
                assert hit.headers["X-Cache"] == "HIT-L1"
                assert hit.json()["choices"][0]["message"]["content"] == answer
            assert gateway.primary.await_count == 2

    run_async(run())


def test_api_half_open_allows_only_one_probe_and_recovers(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        clock = 0.0
        entered = asyncio.Event()
        release = asyncio.Event()

        async def sleep(seconds: float) -> None:
            entered.set()
            await release.wait()

        primary = MockProvider(
            (MockStep(MockOutcome.HTTP_500), MockStep(delay_s=0.1), MockStep()),
            name="mock-primary",
            sleep=sleep,
        )
        async with _gateway(
            isolated_storage_config,
            primary_provider=primary,
            fallback_steps=(MockStep(), MockStep(), MockStep()),
            failure_threshold=1,
        ) as gateway:
            upstream = gateway.services.upstream
            assert upstream is not None
            with patch.object(
                upstream.primary_breaker, "_clock", side_effect=lambda: clock
            ):
                assert (await gateway.chat()).headers["X-Provider"] == "chaos-fallback"
                assert (await gateway.chat()).headers["X-Provider"] == "chaos-fallback"
                gateway.primary.assert_awaited_once()
                clock = 15
                probe = asyncio.create_task(gateway.chat())
                try:
                    await asyncio.wait_for(entered.wait(), timeout=2)
                    competing = await asyncio.wait_for(gateway.chat(), timeout=2)
                    assert competing.headers["X-Provider"] == "chaos-fallback"
                    assert gateway.primary.await_count == 2
                finally:
                    release.set()

                assert (await asyncio.wait_for(probe, timeout=2)).headers[
                    "X-Provider"
                ] == "mock-primary"
                assert (await gateway.chat()).headers["X-Provider"] == "mock-primary"

    run_async(run())


@pytest.mark.parametrize("mode", ["exact", "semantic"])
@pytest.mark.parametrize(
    ("reason", "text"),
    [
        pytest.param("length", "partial answer", id="length"),
        pytest.param("", "missing finish reason", id="missing-reason"),
        pytest.param("unknown", "uncertain answer", id="unknown-reason"),
        pytest.param("error", "failed completion", id="failed-completion"),
        pytest.param("stop", "  ", id="empty-answer"),
    ],
)
def test_incomplete_provider_response_is_not_cached(
    isolated_storage_config: StorageConfig, mode: str, reason: str, text: str
) -> None:
    model_dir = Path(os.environ.get("AEGISGATE_TEST_MODEL_DIR", str(DEFAULT_MODEL_DIR)))

    async def run() -> None:
        steps = (
            MockStep(text=text, finish_reason=reason, usage=USAGE),
            MockStep(text="complete answer", usage=USAGE),
        )
        async with _gateway(
            isolated_storage_config, primary_steps=steps, model_dir=model_dir
        ) as gateway:
            services = gateway.services
            auth = services.auth
            assert auth is not None
            tenant = await auth.authenticate(gateway.keys[0])
            key = exact_cache_key(
                tenant,
                _request(),
                routing_policy_version=services.route_policy_version,
                policy_version=services.cache_policy.version,
            )

            first = await gateway.chat(mode=mode)
            assert first.status_code == 200
            assert first.headers["X-Cache"] == "MISS"
            assert first.json()["choices"][0]["message"]["content"] == text
            assert first.json()["choices"][0]["finish_reason"] == reason
            assert first.json()["usage"]["total_tokens"] == USAGE.total_tokens
            redis_exists = await services.storage.redis.client.exists(key)
            async with services.storage.postgres.pool.connection() as conn:
                cursor = await conn.execute(
                    "SELECT count(*) FROM semantic_entries WHERE tenant_id = %s",
                    (tenant.tenant_id,),
                )
                assert await cursor.fetchone() == (0,)

            second = await gateway.chat(mode=mode)
            assert second.status_code == 200
            assert second.headers["X-Cache"] == "MISS"
            assert (
                second.json()["choices"][0]["message"]["content"] == "complete answer"
            )
            assert second.json()["choices"][0]["finish_reason"] == "stop"
            assert not redis_exists
            assert gateway.primary.await_count == 2

            warmed = await gateway.chat(mode=mode)
            assert warmed.headers["X-Cache"] == "HIT-L1"
            assert warmed.json()["usage"] is None
            if mode == "semantic":
                paraphrase = await gateway.chat(PARAPHRASE, mode=mode)
                assert paraphrase.headers["X-Cache"] == "HIT-L2"
                assert (
                    paraphrase.json()["choices"][0]["message"]["content"]
                    == "complete answer"
                )
            assert gateway.primary.await_count == 2

            records = await services.metrics.list_tenant_records(tenant)
            by_id = {row.request_id: row for row in records}
            for generated in (first, second):
                row = by_id[generated.headers["X-Request-ID"]]
                assert row.status == 200 and row.usage is not None
                assert row.usage.total_tokens == USAGE.total_tokens
                assert len(row.provider_attempts) == 1
                assert row.simulated and row.estimated_cost is None
            hit = by_id[warmed.headers["X-Request-ID"]]
            assert hit.usage is None and not hit.provider_attempts

    run_async(run())


@pytest.mark.parametrize(
    "stage", ["body", "auth", "cache_read", "cache_write", "metrics"]
)
def test_ingress_deadline_cancels_a_stalled_request_stage(
    isolated_storage_config: StorageConfig, stage: str
) -> None:
    async def run() -> None:
        async with _gateway(
            isolated_storage_config,
            total_timeout_s=0.25,
            primary_steps=(MockStep(text="answer", usage=USAGE),) * 2,
        ) as gateway:
            services = gateway.services
            cancelled = asyncio.Event()
            assert services.auth is not None

            async def block(*args, **kwargs):
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()

            async def slow_body():
                yield b"{"
                await block()

            if stage == "body":
                reply = await asyncio.wait_for(
                    gateway.client.post(
                        "/v1/chat/completions",
                        headers=gateway.headers(),
                        content=slow_body(),
                    ),
                    timeout=2,
                )
            else:
                targets = {
                    "auth": (services.auth, "authenticate"),
                    "cache_read": (services.exact, "get"),
                    "cache_write": (services.exact, "put"),
                    "metrics": (services.metrics, "record"),
                }
                target, method = targets[stage]
                with patch.object(target, method, side_effect=block) as stalled:
                    reply = await asyncio.wait_for(
                        gateway.chat(mode="exact"), timeout=2
                    )
                    stalled.assert_awaited_once()

            await asyncio.wait_for(cancelled.wait(), timeout=2)
            if stage == "metrics":
                assert reply.status_code == 200
                assert services.metrics_drops[gateway.tenants[0]] == 1
            else:
                _error(reply, 504, "deadline_exceeded")

            dispatches = int(stage in ("cache_write", "metrics"))
            assert gateway.primary.await_count == dispatches
            gateway.fallback.assert_not_awaited()
            records = await services.metrics.list_tenant_records(gateway.tenants[0])
            matching = [
                item
                for item in records
                if item.request_id == reply.headers["X-Request-ID"]
            ]
            assert len(matching) <= 1
            if matching:
                assert matching[0].status == reply.status_code
            if stage == "cache_write":
                repeat = await gateway.chat(mode="exact")
                assert repeat.headers["X-Cache"] == "MISS"
                assert gateway.primary.await_count == 2

    run_async(run())


def test_caller_cancellation_does_not_write_cache_or_metrics(
    isolated_storage_config: StorageConfig,
) -> None:
    async def run() -> None:
        async with _gateway(isolated_storage_config) as gateway:
            entered = asyncio.Event()

            async def block(*args, **kwargs):
                entered.set()
                await asyncio.Future()

            with (
                patch.object(gateway.primary, "side_effect", block),
                patch.object(
                    gateway.services.exact, "put", new_callable=AsyncMock
                ) as put,
                patch.object(
                    gateway.services.metrics, "record", new_callable=AsyncMock
                ) as record,
            ):
                request = asyncio.create_task(gateway.chat(mode="exact"))
                await asyncio.wait_for(entered.wait(), timeout=2)
                request.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request

            put.assert_not_awaited()
            record.assert_not_awaited()
            gateway.fallback.assert_not_awaited()

    run_async(run())


@pytest.mark.parametrize("stage", ["auth", "metrics"])
def test_deadline_reply_does_not_wait_for_cancellation_cleanup(
    isolated_storage_config: StorageConfig, stage: str
) -> None:
    async def run() -> None:
        async with _gateway(isolated_storage_config, total_timeout_s=0.25) as gateway:
            services = gateway.services
            assert services.auth is not None
            interrupted = asyncio.Event()
            release = asyncio.Event()

            async def slow_cleanup(*args, **kwargs):
                try:
                    await asyncio.Future()
                finally:
                    interrupted.set()
                    await release.wait()

            target, method = (
                (services.auth, "authenticate")
                if stage == "auth"
                else (services.metrics, "record")
            )
            try:
                with patch.object(target, method, side_effect=slow_cleanup):
                    response = await asyncio.wait_for(gateway.chat(), timeout=2)
                    await asyncio.wait_for(interrupted.wait(), timeout=2)
                    assert response.status_code == (504 if stage == "auth" else 200)
                    assert len(services.request_cleanup) == 1
            finally:
                release.set()
                await services.drain_request_cleanup()
            assert not services.request_cleanup

    run_async(run())
