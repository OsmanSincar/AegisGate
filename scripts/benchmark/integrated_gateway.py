import os
import secrets
import socket
import threading
import time
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import httpx
import uvicorn
from fastapi.responses import JSONResponse

from app.api.settings import GatewaySettings
from app.cache.embedding import DEFAULT_MODEL_DIR
from app.cache.policy import canonical_request_hash
from app.main import create_app
from app.providers import (
    MockOutcome,
    MockStep,
    ProviderMessage,
    ProviderRequest,
    ProviderUsage,
)
from app.storage import StorageConfig, run_async, storage_lifespan
from scripts.benchmark.instrumentation import CountingMockProvider, DispatchTracker
from scripts.benchmark.local_mock_server import DeterministicAnswerMockProvider
from scripts.benchmark.safety import (
    ATTESTATION_PATH,
    HarnessSession,
    compute_attestation_mac,
    register_harness_session,
    unregister_harness_session,
)
from scripts.benchmark.workloads import (
    _EXACT_PROMPTS,
    _FAQ_PARAPHRASES,
    _SYSTEM_PROMPT,
)
from scripts.provision_key import provision_key

_DEFAULT_USAGE = ProviderUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30)


def _fingerprint(prompt: str, *, model: str = "chat") -> str:
    req = ProviderRequest(
        model=model,
        messages=(
            ProviderMessage("system", _SYSTEM_PROMPT),
            ProviderMessage("user", prompt),
        ),
        temperature=0.0,
        max_tokens=64,
        request_id="fp",
    )
    return canonical_request_hash(req)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class IntegratedMockGatewayServer:
    """Harness-owned real FastAPI gateway (create_app) backed by CountingMockProvider instances.

    Uses the production app.main.create_app(..., providers=...) injection point over loopback
    HTTP with real PostgreSQL/pgvector, Redis, and CPU ONNX, while guaranteeing zero live
    provider calls and exact provider-entry dispatch counting.
    """

    def __init__(
        self,
        storage_config: StorageConfig,
        *,
        provider_mode: str = "mock",
        primary_delay_ms: float = 5.0,
        fallback_delay_ms: float = 10.0,
        requests_per_window: int = 5000,
        rate_window_s: int = 60,
        failure_threshold: int = 3,
        cooldown_s: float = 0.2,
        primary_steps: tuple[MockStep, ...] | None = None,
        fallback_steps: tuple[MockStep, ...] | None = None,
        model_dir: Path | None = None,
    ) -> None:
        self._storage_config = storage_config
        self._provider_mode = provider_mode
        self._primary_delay_ms = primary_delay_ms
        self._fallback_delay_ms = fallback_delay_ms
        self._requests_per_window = requests_per_window
        self._rate_window_s = rate_window_s
        self._failure_threshold = failure_threshold
        self._cooldown_s = cooldown_s
        self._primary_steps = primary_steps
        self._fallback_steps = fallback_steps
        self._model_dir = (
            model_dir
            if model_dir is not None
            else Path(
                os.environ.get("AEGISGATE_TEST_MODEL_DIR", str(DEFAULT_MODEL_DIR))
            )
        )

        self._dispatch_tracker = DispatchTracker()
        self._session: HarnessSession | None = None
        self._providers = self._build_providers()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._url: str = ""
        self._api_key: str = ""
        self._tenant_id: UUID | None = None

    @property
    def url(self) -> str:
        return self._url

    @property
    def api_key(self) -> str:
        return self._api_key

    @property
    def tenant_id(self) -> UUID:
        if self._tenant_id is None:
            raise RuntimeError("IntegratedMockGatewayServer has not been started")
        return self._tenant_id

    @property
    def target_type(
        self,
    ) -> Literal["local_mock_harness", "integrated_mock_gateway"]:
        return "integrated_mock_gateway"

    @property
    def provider_mode(self) -> str:
        return self._provider_mode.strip().lower()

    @property
    def dispatch_tracker(self) -> DispatchTracker:
        return self._dispatch_tracker

    @property
    def providers(self) -> tuple[CountingMockProvider, CountingMockProvider]:
        return self._providers

    @property
    def harness_token(self) -> str:
        return self._session.session_id if self._session is not None else ""

    @property
    def is_running(self) -> bool:
        return (
            self._server is not None and bool(self._url) and self._session is not None
        )

    def _build_providers(
        self,
    ) -> tuple[CountingMockProvider, CountingMockProvider]:
        p_delay = self._primary_delay_ms / 1000.0
        f_delay = self._fallback_delay_ms / 1000.0

        if self._primary_steps is not None:
            p_steps = list(self._primary_steps)
        elif self._provider_mode == "chaos":
            p_steps = [
                MockStep(MockOutcome.HTTP_500, delay_s=p_delay),
                MockStep(
                    text="mock primary recovered",
                    actual_model="mock-chat-primary",
                    delay_s=p_delay,
                    usage=_DEFAULT_USAGE,
                ),
                MockStep(
                    MockOutcome.HTTP_429,
                    retry_after_seconds=0.1,
                    delay_s=p_delay,
                ),
            ] * 2000
        else:
            p_steps = [
                MockStep(
                    text="mock primary answer",
                    actual_model="mock-chat-primary",
                    delay_s=p_delay,
                    usage=_DEFAULT_USAGE,
                )
            ] * 2000

        if self._fallback_steps is not None:
            f_steps = list(self._fallback_steps)
        else:
            f_steps = [
                MockStep(
                    text="mock fallback answer",
                    actual_model="mock-chat-fallback",
                    delay_s=f_delay,
                    usage=_DEFAULT_USAGE,
                )
            ] * 2000

        primary = CountingMockProvider(
            DeterministicAnswerMockProvider(steps=p_steps, name="mock-primary"),
            self._dispatch_tracker,
        )
        fallback = CountingMockProvider(
            DeterministicAnswerMockProvider(steps=f_steps, name="mock-fallback"),
            self._dispatch_tracker,
        )
        return primary, fallback

    def start(self) -> str:
        hmac_secret_str = secrets.token_hex(32)
        tenant_id = uuid4()

        async def _seed() -> str:
            async with storage_lifespan(
                self._storage_config, run_migrations=True
            ) as storage:
                async with storage.postgres.pool.connection() as conn:
                    await conn.execute(
                        "INSERT INTO tenants (id, name) VALUES (%s, %s)",
                        (tenant_id, f"bench-integrated-{self._provider_mode}"),
                    )
                return await provision_key(
                    storage.postgres,
                    tenant_id=tenant_id,
                    hmac_secret=hmac_secret_str.encode(),
                )

        self._api_key = run_async(_seed())
        self._tenant_id = tenant_id

        exact_fps = frozenset(
            _fingerprint(p)
            for p in (*_EXACT_PROMPTS, *(p for _, p in _FAQ_PARAPHRASES))
        )
        faq_map = {_fingerprint(p): intent for intent, p in _FAQ_PARAPHRASES}

        gw_settings = GatewaySettings(
            hmac_secret=hmac_secret_str,  # type: ignore[arg-type]
            tenant_models={tenant_id: frozenset({"chat"})},
            exact_allowlist={tenant_id: exact_fps},
            faq_allowlist={tenant_id: faq_map},
            model_dir=self._model_dir,
            requests_per_window=self._requests_per_window,
            rate_window_s=self._rate_window_s,
            total_timeout_s=12.0,
            attempt_timeout_s=4.0,
            failure_threshold=self._failure_threshold,
            cooldown_s=self._cooldown_s,
        )

        app = create_app(
            gateway_settings=gw_settings,
            storage_config=self._storage_config,
            providers=self._providers,
        )

        @app.get(ATTESTATION_PATH, include_in_schema=False)
        async def _attest(nonce: str = "") -> JSONResponse:
            session = self._session
            if session is None or len(nonce) < 16:
                return JSONResponse(
                    status_code=503, content={"error": "attestation_unavailable"}
                )
            mac = compute_attestation_mac(
                session_secret=session.session_secret,
                session_id=session.session_id,
                nonce=nonce,
                target_type=session.target_type,
                provider_mode=session.provider_mode,
            )
            return JSONResponse(
                status_code=200,
                content={
                    "session_id": session.session_id,
                    "target_type": session.target_type,
                    "provider_mode": session.provider_mode,
                    "mock_only": True,
                    "mac": mac,
                },
            )

        port = _free_port()
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        )
        thread = threading.Thread(
            target=lambda: run_async(server.serve()),
            name="aegis-bench-integrated-uvicorn",
            daemon=True,
        )
        thread.start()
        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"{url}/health/ready", timeout=1.0).status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.1)
        else:
            server.should_exit = True
            thread.join(timeout=5.0)
            raise RuntimeError("IntegratedMockGatewayServer did not become ready")

        self._server = server
        self._thread = thread
        self._url = url
        self._session = register_harness_session(
            self,
            url=self._url,
            target_type=self.target_type,
            provider_mode=self._provider_mode,
            dispatch_tracker=self._dispatch_tracker,
            providers=self._providers,
        )
        return self._url

    def stop(self) -> None:
        if self._session is not None:
            unregister_harness_session(self._session.session_id)
            self._session = None
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=10.0)
            self._thread = None
        self._server = None
        self._url = ""

    def __enter__(self) -> "IntegratedMockGatewayServer":
        self.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.stop()
