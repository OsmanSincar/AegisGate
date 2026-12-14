import asyncio
import os
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
import uvicorn
from storage.test_storage_integration import (
    isolated_storage_config as isolated_storage_config,
)

from app.api.settings import GatewaySettings
from app.cache.embedding import DEFAULT_MODEL_DIR
from app.cache.policy import canonical_request_hash
from app.main import create_app
from app.providers import (
    MockOutcome,
    MockProvider,
    MockStep,
    ProviderMessage,
    ProviderRequest,
    ProviderUsage,
)
from app.storage import StorageConfig, run_async, storage_lifespan
from scripts.provision_key import provision_key

_SYSTEM = "You are a concise support assistant for AegisGate."
_USAGE = ProviderUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30)

_FAQ_PARAPHRASES: tuple[tuple[str, str], ...] = (
    ("faq.support_hours", "What are your customer support hours?"),
    ("faq.support_hours", "What are the customer support hours?"),
    ("faq.support_hours", "Could you tell me your customer support hours?"),
    ("faq.password_reset", "How do I reset my account password?"),
    ("faq.password_reset", "How can I reset my account password?"),
)

_NEGATIVE_AND_AMBIGUOUS: tuple[tuple[str, str], ...] = (
    ("negation", "When is customer support NOT open?"),
    ("number_change", "What are the support hours for 24-hour enterprise tier?"),
    ("different_intent", "Delete my account and revoke all keys immediately."),
    ("ambiguous", "How do I change the limit for order #48291?"),
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _fingerprint(prompt: str, *, model: str = "chat") -> str:
    req = ProviderRequest(
        model=model,
        messages=(
            ProviderMessage("system", _SYSTEM),
            ProviderMessage("user", prompt),
        ),
        temperature=0.0,
        max_tokens=64,
        request_id="fp",
    )
    return canonical_request_hash(req)


def _chat_body(prompt: str, *, model: str = "chat") -> dict[str, object]:
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.0,
        "max_tokens": 64,
        "stream": False,
    }


@contextmanager
def _running_gateway(
    storage_config: StorageConfig,
    *,
    primary_steps: tuple[MockStep, ...],
    fallback_steps: tuple[MockStep, ...] = (),
    requests_per_window: int = 100,
    rate_window_s: int = 60,
    total_timeout_s: float = 12.0,
    attempt_timeout_s: float = 4.0,
    failure_threshold: int = 3,
    cooldown_s: float = 15.0,
    extra_exact_prompts: tuple[str, ...] = (),
) -> Iterator[tuple[str, tuple[str, str], tuple[UUID, UUID]]]:
    hmac_secret_str = secrets.token_hex(32)
    hmac_secret = hmac_secret_str.encode()
    tenant_a, tenant_b = uuid4(), uuid4()

    async def _seed_tenants() -> tuple[str, str]:
        async with storage_lifespan(storage_config, run_migrations=True) as storage:
            async with storage.postgres.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO tenants (id, name) VALUES (%s, %s), (%s, %s)",
                    (tenant_a, "e2e-tenant-a", tenant_b, "e2e-tenant-b"),
                )
            key_a = await provision_key(
                storage.postgres, tenant_id=tenant_a, hmac_secret=hmac_secret
            )
            key_b = await provision_key(
                storage.postgres, tenant_id=tenant_b, hmac_secret=hmac_secret
            )
            return key_a, key_b

    key_a, key_b = run_async(_seed_tenants())
    model_dir = Path(os.environ.get("AEGISGATE_TEST_MODEL_DIR", str(DEFAULT_MODEL_DIR)))

    exact_fps = frozenset(
        _fingerprint(p)
        for p in (*(p for _, p in _FAQ_PARAPHRASES), *extra_exact_prompts)
    )
    faq_map = {_fingerprint(p): intent for intent, p in _FAQ_PARAPHRASES}

    gw_settings = GatewaySettings(
        hmac_secret=hmac_secret_str,  # type: ignore[arg-type]
        tenant_models={
            tenant_a: frozenset({"chat"}),
            tenant_b: frozenset({"chat"}),
        },
        exact_allowlist={tenant_a: exact_fps, tenant_b: exact_fps},
        faq_allowlist={tenant_a: faq_map, tenant_b: faq_map},
        model_dir=model_dir,
        requests_per_window=requests_per_window,
        rate_window_s=rate_window_s,
        total_timeout_s=total_timeout_s,
        attempt_timeout_s=attempt_timeout_s,
        failure_threshold=failure_threshold,
        cooldown_s=cooldown_s,
    )

    primary = MockProvider(primary_steps, name="mock-primary")
    fallback = MockProvider(fallback_steps, name="mock-fallback")
    app = create_app(
        gateway_settings=gw_settings,
        storage_config=storage_config,
        providers=(primary, fallback),
    )

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(
        target=lambda: run_async(server.serve()),
        name="aegis-e2e-uvicorn",
        daemon=True,
    )
    thread.start()
    base_url = f"http://127.0.0.1:{port}"

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        try:
            res = httpx.get(f"{base_url}/health/ready", timeout=1.0)
            if res.status_code == 200:
                break
        except Exception:
            pass
        time.sleep(0.1)
    else:
        server.should_exit = True
        thread.join(timeout=5.0)
        pytest.fail("Real FastAPI E2E gateway did not become ready in time")

    try:
        yield base_url, (key_a, key_b), (tenant_a, tenant_b)
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)


def test_e2e_health_cache_isolation_and_rate_limit_over_http(
    isolated_storage_config: StorageConfig,
) -> None:
    exact_prompt = "What is the default request timeout?"
    steps = tuple(MockStep(text=f"answer-{i}", usage=_USAGE) for i in range(1, 20))

    with _running_gateway(
        isolated_storage_config,
        primary_steps=steps,
        requests_per_window=20,
        extra_exact_prompts=(exact_prompt,),
    ) as (base_url, (key_a, key_b), (tenant_a, tenant_b)):
        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            assert client.get("/health/live").json() == {"status": "ok"}
            ready = client.get("/health/ready")
            assert ready.status_code == 200
            assert ready.json() == {
                "status": "ready",
                "dependencies": {"postgres": "ok", "redis": "ok"},
            }

            headers_a = {"Authorization": f"Bearer {key_a}", "X-Cache-Mode": "off"}
            # Scenario 1: Healthy primary
            r1 = client.post(
                "/v1/chat/completions", headers=headers_a, json=_chat_body("Hello")
            )
            assert r1.status_code == 200
            assert r1.headers["X-Cache"] == "BYPASS"
            assert r1.headers["X-Provider"] == "mock-primary"

            # Scenario 8: L1 Exact Cache hit returns usage=None
            exact_headers_a = {
                "Authorization": f"Bearer {key_a}",
                "X-Cache-Mode": "exact",
            }
            e1 = client.post(
                "/v1/chat/completions",
                headers=exact_headers_a,
                json=_chat_body(exact_prompt),
            )
            e2 = client.post(
                "/v1/chat/completions",
                headers=exact_headers_a,
                json=_chat_body(exact_prompt),
            )
            assert e1.status_code == 200 and e1.headers["X-Cache"] == "MISS"
            assert e2.status_code == 200 and e2.headers["X-Cache"] == "HIT-L1"
            assert e2.json()["usage"] is None
            assert (
                e2.json()["choices"][0]["message"]["content"]
                == e1.json()["choices"][0]["message"]["content"]
            )

            # Scenario 9: Approved FAQ paraphrase -> HIT-L2 via real CPU ONNX + pgvector
            sem_headers_a = {
                "Authorization": f"Bearer {key_a}",
                "X-Cache-Mode": "semantic",
            }
            s1 = client.post(
                "/v1/chat/completions",
                headers=sem_headers_a,
                json=_chat_body("What are your customer support hours?"),
            )
            s2 = client.post(
                "/v1/chat/completions",
                headers=sem_headers_a,
                json=_chat_body("What are the customer support hours?"),
            )
            assert s1.status_code == 200 and s1.headers["X-Cache"] == "MISS"
            assert s2.status_code == 200 and s2.headers["X-Cache"] == "HIT-L2"
            assert s2.json()["usage"] is None
            assert (
                s2.json()["choices"][0]["message"]["content"]
                == s1.json()["choices"][0]["message"]["content"]
            )

            # Promoted L2 entry hits L1 on repeat
            s3 = client.post(
                "/v1/chat/completions",
                headers=sem_headers_a,
                json=_chat_body("What are the customer support hours?"),
            )
            assert s3.status_code == 200 and s3.headers["X-Cache"] == "HIT-L1"

            # Scenario 10: Negative & ambiguous queries bypass semantic cache (0 false hits)
            for _label, neg_prompt in _NEGATIVE_AND_AMBIGUOUS:
                neg = client.post(
                    "/v1/chat/completions",
                    headers=sem_headers_a,
                    json=_chat_body(neg_prompt),
                )
                assert neg.status_code == 200
                assert neg.headers["X-Cache"] == "BYPASS"

            # Scenario 11: Tenant B cannot access Tenant A's L1 or L2 cache or metrics
            sem_headers_b = {
                "Authorization": f"Bearer {key_b}",
                "X-Cache-Mode": "semantic",
            }
            b_miss = client.post(
                "/v1/chat/completions",
                headers=sem_headers_b,
                json=_chat_body("What are the customer support hours?"),
            )
            assert b_miss.status_code == 200
            assert b_miss.headers["X-Cache"] == "MISS"
            assert (
                b_miss.json()["choices"][0]["message"]["content"]
                != s1.json()["choices"][0]["message"]["content"]
            )

            metrics_a = client.get(
                "/metrics", headers={"Authorization": f"Bearer {key_a}"}
            )
            metrics_b = client.get(
                "/metrics", headers={"Authorization": f"Bearer {key_b}"}
            )
            assert metrics_a.status_code == 200 and metrics_b.status_code == 200
            assert metrics_a.json()["tenant_id"] == str(tenant_a)
            assert metrics_b.json()["tenant_id"] == str(tenant_b)
            assert metrics_b.json()["total_requests"] == 1
            assert metrics_a.json()["total_requests"] > 1

            # Invalid API key denied
            assert (
                client.post(
                    "/v1/chat/completions",
                    headers={
                        "Authorization": "Bearer ag_invalid_key_0000000000000000000000000000000000"
                    },
                    json=_chat_body("Hello"),
                ).status_code
                == 401
            )

    # Scenario 12: Concurrent Redis fixed-window quota never exceeds limit
    with _running_gateway(
        isolated_storage_config,
        primary_steps=tuple(MockStep(text="ok", usage=_USAGE) for _ in range(12)),
        requests_per_window=4,
        rate_window_s=60,
    ) as (base_url, (key_a, _key_b), _tenants):

        async def _burst() -> list[int]:
            async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as aclient:
                resps = await asyncio.gather(
                    *(
                        aclient.post(
                            "/v1/chat/completions",
                            headers={
                                "Authorization": f"Bearer {key_a}",
                                "X-Cache-Mode": "off",
                            },
                            json=_chat_body(f"burst-{i}"),
                        )
                        for i in range(8)
                    )
                )
                return [r.status_code for r in resps]

        statuses = run_async(_burst())
        assert statuses.count(200) == 4
        assert statuses.count(429) == 4


def test_e2e_resilience_matrix_over_http(
    isolated_storage_config: StorageConfig,
) -> None:
    # Scenarios 2, 3, 5, 6, 7 over real HTTP
    primary_steps = (
        # Scenario 2: 500 retry + fallback (2 primary failures)
        MockStep(MockOutcome.HTTP_500),
        MockStep(MockOutcome.HTTP_500),
        # Scenario 3: 429 cooldown skips same-provider retry (3rd failure opens breaker)
        MockStep(MockOutcome.HTTP_429, retry_after_seconds=0.05),
        # Scenario 6: HALF_OPEN probe recovers after cooldown
        MockStep(text="recovered-primary", usage=_USAGE),
    )
    fallback_steps = (
        MockStep(text="fallback-after-500", usage=_USAGE),
        MockStep(text="fallback-after-429", usage=_USAGE),
        MockStep(text="fallback-while-open", usage=_USAGE),
        MockStep(MockOutcome.HTTP_500),
    )

    with _running_gateway(
        isolated_storage_config,
        primary_steps=primary_steps,
        fallback_steps=fallback_steps,
        failure_threshold=3,
        cooldown_s=0.1,
    ) as (base_url, (key_a, _key_b), _tenants):
        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            hdrs = {"Authorization": f"Bearer {key_a}", "X-Cache-Mode": "off"}
            r_500 = client.post(
                "/v1/chat/completions", headers=hdrs, json=_chat_body("s2")
            )
            assert r_500.status_code == 200
            assert r_500.headers["X-Provider"] == "mock-fallback"

            r_429 = client.post(
                "/v1/chat/completions", headers=hdrs, json=_chat_body("s3")
            )
            assert r_429.status_code == 200
            assert r_429.headers["X-Provider"] == "mock-fallback"

            # Scenario 5: Breaker OPEN skips primary immediately
            r_open = client.post(
                "/v1/chat/completions", headers=hdrs, json=_chat_body("s5")
            )
            assert r_open.status_code == 200
            assert r_open.headers["X-Provider"] == "mock-fallback"

            # Scenario 6: After cooldown, HALF_OPEN probe succeeds on primary
            time.sleep(0.15)
            r_rec = client.post(
                "/v1/chat/completions", headers=hdrs, json=_chat_body("s6")
            )
            assert r_rec.status_code == 200
            assert r_rec.headers["X-Provider"] == "mock-primary"

    # Scenario 4 (504 total deadline) and Scenario 7 (both fail -> 503)
    with _running_gateway(
        isolated_storage_config,
        primary_steps=(MockStep(delay_s=1.0),),
        fallback_steps=(),
        total_timeout_s=0.05,
    ) as (base_url, (key_a, _key_b), _tenants):
        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            r_504 = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {key_a}", "X-Cache-Mode": "off"},
                json=_chat_body("timeout-504"),
            )
            assert r_504.status_code == 504

    with _running_gateway(
        isolated_storage_config,
        primary_steps=(MockStep(MockOutcome.HTTP_500), MockStep(MockOutcome.HTTP_500)),
        fallback_steps=(MockStep(MockOutcome.HTTP_500),),
    ) as (base_url, (key_a, _key_b), _tenants):
        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            r_503 = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {key_a}", "X-Cache-Mode": "off"},
                json=_chat_body("both-fail-503"),
            )
            assert r_503.status_code == 503
