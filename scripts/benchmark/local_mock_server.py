import asyncio
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import uuid4

from app.providers import (
    MockOutcome,
    MockProvider,
    MockStep,
    ProviderMessage,
    ProviderRequest,
    ProviderUsage,
)
from app.resilience import Router, RoutingError

# Curated FAQ mapping used ONLY by the local mock smoke harness (NOT real ONNX/pgvector L2).
_HARNESS_FAQ_CANONICAL: dict[str, str] = {
    "what are your customer support hours?": "faq.support_hours",
    "when is customer support open?": "faq.support_hours",
    "could you tell me the support operating hours?": "faq.support_hours",
    "how do i reset my account password?": "faq.password_reset",
    "what steps reset a forgotten password?": "faq.password_reset",
    "what is the refund window for annual plans?": "faq.refund_window",
    "how many days do i have to request an annual refund?": "faq.refund_window",
}


class LocalMockGatewayServer:
    """Loopback-only deterministic Mock/Chaos HTTP target for smoke-testing the benchmark harness.

    Uses real app.providers.MockProvider and app.resilience.Router. Explicitly NOT a substitute
    for full TASK-008/TASK-010 gateway integration measurements (scoped to TASK-013).
    """

    def __init__(
        self,
        *,
        provider_mode: str = "mock",
        primary_delay_ms: float = 2.0,
        fallback_delay_ms: float = 4.0,
        rate_limit_quota: int | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._exact_cache: dict[str, dict[str, Any]] = {}
        self._semantic_cache: dict[str, dict[str, Any]] = {}
        self._rate_counts: dict[str, int] = {}
        self._rate_limit_quota = rate_limit_quota
        self._router = self._build_router(
            provider_mode=provider_mode,
            primary_delay_ms=primary_delay_ms,
            fallback_delay_ms=fallback_delay_ms,
        )
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(
            target=self._loop.run_forever,
            name="aegis-bench-mock-loop",
            daemon=True,
        )
        self._server: ThreadingHTTPServer | None = None
        self._http_thread: threading.Thread | None = None
        self.url: str = ""

    @staticmethod
    def _build_router(
        *,
        provider_mode: str,
        primary_delay_ms: float,
        fallback_delay_ms: float,
    ) -> Router:
        primary_delay_s = primary_delay_ms / 1000.0
        fallback_delay_s = fallback_delay_ms / 1000.0

        if provider_mode == "chaos":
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
        else:
            primary_pattern = [
                MockStep(
                    outcome=MockOutcome.SUCCESS,
                    text="mock primary answer",
                    actual_model="mock-chat-primary",
                    delay_s=primary_delay_s,
                    usage=ProviderUsage(
                        prompt_tokens=16, completion_tokens=8, total_tokens=24
                    ),
                )
            ]

        primary = MockProvider(
            steps=primary_pattern * 2000,
            name="mock-primary",
        )
        fallback = MockProvider(
            steps=[
                MockStep(
                    outcome=MockOutcome.SUCCESS,
                    text="mock fallback answer",
                    actual_model="mock-chat-fallback",
                    delay_s=fallback_delay_s,
                    usage=ProviderUsage(
                        prompt_tokens=16, completion_tokens=8, total_tokens=24
                    ),
                )
            ]
            * 2000,
            name="mock-fallback",
        )
        return Router(
            primary=primary,
            fallback=fallback,
            total_timeout_s=5.0,
            attempt_timeout_s=2.0,
            failure_threshold=3,
            cooldown_s=0.1,
        )

    def start(self) -> str:
        self._loop_thread.start()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:
                if self.path == "/health/live":
                    self._send_json(200, {"status": "ok"}, {})
                    return
                self._send_json(404, {"error": {"code": "not_found"}}, {})

            def do_POST(self) -> None:
                if self.path != "/v1/chat/completions":
                    self._send_json(404, {"error": {"code": "not_found"}}, {})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length)
                try:
                    body = json.loads(raw_body.decode("utf-8"))
                except Exception:
                    self._send_json(422, {"error": {"code": "invalid_input"}}, {})
                    return

                auth = self.headers.get("Authorization", "")
                if not auth.startswith("Bearer ") or not auth[7:].strip():
                    self._send_json(401, {"error": {"code": "invalid_key"}}, {})
                    return
                tenant_key = auth[7:].strip()
                cache_mode = self.headers.get("X-Cache-Mode", "off").strip().lower()
                request_id = f"bench_{uuid4().hex[:12]}"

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
        self.url = f"http://127.0.0.1:{port}"
        return self.url

    def stop(self) -> None:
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
