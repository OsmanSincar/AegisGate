import asyncio
import json
import socket
import threading
import time
from collections.abc import Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from app.providers import (
    MockOutcome,
    MockProvider,
    MockStep,
    ProviderMessage,
    ProviderRequest,
    ProviderResponse,
    ProviderUsage,
)
from app.resilience import Router, RoutingError
from scripts.benchmark.instrumentation import CountingMockProvider, DispatchTracker
from scripts.benchmark.safety import (
    ATTESTATION_PATH,
    HarnessSession,
    compute_attestation_mac,
    register_harness_session,
    unregister_harness_session,
)
from scripts.benchmark.workloads import EXACT_ANSWERS, FAQ_ANSWERS

# Curated FAQ mapping used ONLY by the local mock smoke harness (NOT real ONNX/pgvector L2).
_HARNESS_FAQ_CANONICAL: dict[str, str] = {
    "what are your customer support hours?": "faq.support_hours",
    "what are the customer support hours?": "faq.support_hours",
    "could you tell me your customer support hours?": "faq.support_hours",
    "how do i reset my account password?": "faq.password_reset",
    "how can i reset my account password?": "faq.password_reset",
    "what is the refund window for annual plans?": "faq.refund_window",
    "what is the refund policy window for annual plans?": "faq.refund_window",
}


class DeterministicAnswerMockProvider(MockProvider):
    """MockProvider returning deterministic prompt-mapped answers for cache correctness verification."""

    def __init__(
        self,
        steps: Iterable[MockStep],
        *,
        name: str = "mock",
    ) -> None:
        super().__init__(steps, name=name)

    async def generate(
        self, request: ProviderRequest, *, timeout_s: float
    ) -> ProviderResponse:
        resp = await super().generate(request, timeout_s=timeout_s)
        user_text = ""
        for msg in reversed(request.messages):
            if msg.role == "user":
                user_text = msg.content
                break
        if user_text in EXACT_ANSWERS:
            return ProviderResponse(
                text=EXACT_ANSWERS[user_text],
                actual_model=resp.actual_model,
                provider=resp.provider,
                finish_reason=resp.finish_reason,
                usage=resp.usage,
            )
        intent = _HARNESS_FAQ_CANONICAL.get(user_text.strip().lower())
        if intent is not None and intent in FAQ_ANSWERS:
            return ProviderResponse(
                text=FAQ_ANSWERS[intent],
                actual_model=resp.actual_model,
                provider=resp.provider,
                finish_reason=resp.finish_reason,
                usage=resp.usage,
            )
        return resp


class LocalMockGatewayServer:
    """Loopback-only deterministic Mock/Chaos HTTP target for smoke-testing the benchmark harness.

    Uses real app.providers.MockProvider wrapped in CountingMockProvider and app.resilience.Router.
    Explicitly labeled target_type='local_mock_harness' (distinct from IntegratedMockGatewayServer).
    """

    def __init__(
        self,
        *,
        provider_mode: str = "mock",
        primary_delay_ms: float = 2.0,
        fallback_delay_ms: float = 4.0,
        rate_limit_quota: int | None = None,
        valid_api_keys: set[str] | None = None,
        primary_steps: tuple[MockStep, ...] | None = None,
        fallback_steps: tuple[MockStep, ...] | None = None,
        failure_threshold: int = 3,
        cooldown_s: float = 0.1,
        inject_false_semantic_hit_for_negative: bool = False,
    ) -> None:
        self._lock = threading.Lock()
        self._exact_cache: dict[str, dict[str, Any]] = {}
        self._semantic_cache: dict[str, dict[str, Any]] = {}
        self._rate_counts: dict[str, int] = {}
        self._rate_limit_quota = rate_limit_quota
        self._valid_api_keys = valid_api_keys
        self._inject_false_semantic_hit = inject_false_semantic_hit_for_negative
        self._provider_mode = provider_mode.strip().lower()
        self._dispatch_tracker = DispatchTracker()
        self._session: HarnessSession | None = None
        self._router, self._providers = self._build_router(
            provider_mode=provider_mode,
            primary_delay_ms=primary_delay_ms,
            fallback_delay_ms=fallback_delay_ms,
            primary_steps=primary_steps,
            fallback_steps=fallback_steps,
            failure_threshold=failure_threshold,
            cooldown_s=cooldown_s,
        )
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(
            target=self._loop.run_forever,
            name="aegis-bench-mock-loop",
            daemon=True,
        )
        self._server: ThreadingHTTPServer | None = None
        self._http_thread: threading.Thread | None = None
        self._url: str = ""

    @property
    def url(self) -> str:
        return self._url

    @property
    def target_type(
        self,
    ) -> Literal["local_mock_harness", "integrated_mock_gateway"]:
        return "local_mock_harness"

    @property
    def provider_mode(self) -> str:
        return self._provider_mode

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

    def _build_router(
        self,
        *,
        provider_mode: str,
        primary_delay_ms: float,
        fallback_delay_ms: float,
        primary_steps: tuple[MockStep, ...] | None,
        fallback_steps: tuple[MockStep, ...] | None,
        failure_threshold: int,
        cooldown_s: float,
    ) -> tuple[Router, tuple[CountingMockProvider, CountingMockProvider]]:
        primary_delay_s = primary_delay_ms / 1000.0
        fallback_delay_s = fallback_delay_ms / 1000.0

        if primary_steps is not None:
            p_steps = list(primary_steps)
        elif provider_mode == "chaos":
            primary_pattern = [
                MockStep(
                    outcome=MockOutcome.HTTP_500,
                    delay_s=primary_delay_s,
                ),
                MockStep(
                    outcome=MockOutcome.SUCCESS,
                    text="mock primary recovered",
                    actual_model="mock-chat-primary",
                    delay_s=primary_delay_s,
                    usage=ProviderUsage(
                        prompt_tokens=16, completion_tokens=8, total_tokens=24
                    ),
                ),
                MockStep(
                    outcome=MockOutcome.HTTP_429,
                    retry_after_seconds=0.05,
                    delay_s=primary_delay_s,
                ),
            ]
            p_steps = primary_pattern * 2000
        else:
            p_steps = [
                MockStep(
                    outcome=MockOutcome.SUCCESS,
                    text="mock primary answer",
                    actual_model="mock-chat-primary",
                    delay_s=primary_delay_s,
                    usage=ProviderUsage(
                        prompt_tokens=16, completion_tokens=8, total_tokens=24
                    ),
                )
            ] * 2000

        if fallback_steps is not None:
            f_steps = list(fallback_steps)
        else:
            f_steps = [
                MockStep(
                    outcome=MockOutcome.SUCCESS,
                    text="mock fallback answer",
                    actual_model="mock-chat-fallback",
                    delay_s=fallback_delay_s,
                    usage=ProviderUsage(
                        prompt_tokens=16, completion_tokens=8, total_tokens=24
                    ),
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
        router = Router(
            primary=primary,
            fallback=fallback,
            total_timeout_s=5.0,
            attempt_timeout_s=2.0,
            failure_threshold=failure_threshold,
            cooldown_s=cooldown_s,
        )
        return router, (primary, fallback)

    def start(self) -> str:
        self._loop_thread.start()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:
                parsed = urlsplit(self.path)
                if parsed.path == "/health/live":
                    self._send_json(200, {"status": "ok"}, {})
                    return
                if parsed.path == ATTESTATION_PATH:
                    session = outer._session
                    nonce = parse_qs(parsed.query).get("nonce", [""])[0]
                    if session is None or len(nonce) < 16:
                        self._send_json(503, {"error": "attestation_unavailable"}, {})
                        return
                    mac = compute_attestation_mac(
                        session_secret=session.session_secret,
                        session_id=session.session_id,
                        nonce=nonce,
                        target_type=session.target_type,
                        provider_mode=session.provider_mode,
                    )
                    self._send_json(
                        200,
                        {
                            "session_id": session.session_id,
                            "target_type": session.target_type,
                            "provider_mode": session.provider_mode,
                            "mock_only": True,
                            "mac": mac,
                        },
                        {},
                    )
                    return
                self._send_json(404, {"error": {"code": "not_found"}}, {})

            def do_POST(self) -> None:
                if self.path != "/v1/chat/completions":
                    self._send_json(404, {"error": {"code": "not_found"}}, {})
                    return
                request_id = f"bench_{uuid4().hex[:12]}"
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length)
                try:
                    body = json.loads(raw_body.decode("utf-8"))
                except Exception:
                    self._send_json(
                        422,
                        {"error": {"code": "invalid_input", "request_id": request_id}},
                        {"X-Request-ID": request_id},
                    )
                    return

                auth = self.headers.get("Authorization", "")
                if not auth.startswith("Bearer ") or not auth[7:].strip():
                    self._send_json(
                        401,
                        {"error": {"code": "invalid_key", "request_id": request_id}},
                        {"X-Request-ID": request_id, "X-Cache": "BYPASS"},
                    )
                    return
                tenant_key = auth[7:].strip()
                if (
                    outer._valid_api_keys is not None
                    and tenant_key not in outer._valid_api_keys
                ):
                    self._send_json(
                        401,
                        {"error": {"code": "invalid_key", "request_id": request_id}},
                        {"X-Request-ID": request_id, "X-Cache": "BYPASS"},
                    )
                    return

                cache_mode = self.headers.get("X-Cache-Mode", "off").strip().lower()
                status, resp_body, extra_headers = outer._handle_completion(
                    tenant_key=tenant_key,
                    cache_mode=cache_mode,
                    body=body,
                    request_id=request_id,
                )
                extra_headers["X-Request-ID"] = request_id
                self._send_json(status, resp_body, extra_headers)

            def _send_json(
                self,
                status_code: int,
                payload: dict[str, Any],
                headers: dict[str, str],
            ) -> None:
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(encoded)

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
        sock.close()

        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._http_thread = threading.Thread(
            target=self._server.serve_forever,
            name="aegis-bench-mock-http",
            daemon=True,
        )
        self._http_thread.start()
        self._url = f"http://127.0.0.1:{port}"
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
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._http_thread is not None:
            self._http_thread.join(timeout=3.0)
            self._http_thread = None
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._loop_thread.is_alive():
            self._loop_thread.join(timeout=3.0)
        if not self._loop.is_closed():
            self._loop.close()
        self._url = ""

    def __enter__(self) -> "LocalMockGatewayServer":
        self.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.stop()

    def _handle_completion(
        self,
        *,
        tenant_key: str,
        cache_mode: str,
        body: dict[str, Any],
        request_id: str,
    ) -> tuple[int, dict[str, Any], dict[str, str]]:
        with self._lock:
            if self._rate_limit_quota is not None:
                current = self._rate_counts.get(tenant_key, 0) + 1
                self._rate_counts[tenant_key] = current
                if current > self._rate_limit_quota:
                    return (
                        429,
                        {
                            "error": {
                                "code": "rate_limited",
                                "message": "Tenant quota exceeded",
                                "request_id": request_id,
                            }
                        },
                        {"X-Cache": "BYPASS", "Retry-After": "1"},
                    )

        messages = body.get("messages") or []
        user_text = ""
        for msg in reversed(messages):
            if isinstance(msg, dict) and msg.get("role") == "user":
                user_text = str(msg.get("content", ""))
                break

        exact_key = (
            f"{tenant_key}:{body.get('model')}:{json.dumps(messages, sort_keys=True)}"
        )
        if cache_mode in ("exact", "semantic"):
            with self._lock:
                cached = self._exact_cache.get(exact_key)
            if cached is not None:
                return 200, cached, {"X-Cache": "HIT-L1"}

        intent = _HARNESS_FAQ_CANONICAL.get(user_text.strip().lower())
        if (
            intent is None
            and cache_mode == "semantic"
            and self._inject_false_semantic_hit
        ):
            # Controlled fault-injection mode ONLY for testing L2 false-hit & L1 promotion attribution.
            intent = "faq.support_hours"

        if cache_mode == "semantic" and intent is not None:
            sem_key = f"{tenant_key}:{intent}"
            with self._lock:
                sem_cached = self._semantic_cache.get(sem_key)
            if sem_cached is not None:
                with self._lock:
                    self._exact_cache[exact_key] = sem_cached
                return 200, sem_cached, {"X-Cache": "HIT-L2"}

        provider_req = ProviderRequest(
            model=str(body.get("model", "chat")),
            messages=tuple(
                ProviderMessage(role=m["role"], content=m["content"])
                for m in messages
                if isinstance(m, dict) and "role" in m and "content" in m
            ),
            temperature=float(body.get("temperature", 0.0)),
            max_tokens=int(body.get("max_tokens", 64)),
            request_id=request_id,
        )

        future = asyncio.run_coroutine_threadsafe(
            self._router.generate_with_attempts(provider_req),
            self._loop,
        )
        try:
            result = future.result(timeout=6.0)
        except RoutingError as exc:
            return (
                exc.status_code,
                {
                    "error": {
                        "code": exc.kind.value,
                        "message": "Upstream routing failed",
                        "request_id": request_id,
                    }
                },
                {"X-Cache": "MISS" if cache_mode != "off" else "BYPASS"},
            )

        resp = result.response
        payload: dict[str, Any] = {
            "id": request_id,
            "object": "chat.completion",
            "created": int(time.time()),
            "model": provider_req.model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": resp.text},
                    "finish_reason": resp.finish_reason,
                }
            ],
            "usage": (
                {
                    "prompt_tokens": resp.usage.prompt_tokens,
                    "completion_tokens": resp.usage.completion_tokens,
                    "total_tokens": resp.usage.total_tokens,
                }
                if resp.usage is not None
                else None
            ),
        }

        if cache_mode == "exact":
            with self._lock:
                self._exact_cache[exact_key] = payload
            cache_header = "MISS"
        elif cache_mode == "semantic":
            if intent is not None:
                with self._lock:
                    self._exact_cache[exact_key] = payload
                    self._semantic_cache[f"{tenant_key}:{intent}"] = payload
                cache_header = "MISS"
            else:
                cache_header = "BYPASS"
        else:
            cache_header = "BYPASS"

        return (
            200,
            payload,
            {"X-Cache": cache_header, "X-Provider": resp.provider},
        )
