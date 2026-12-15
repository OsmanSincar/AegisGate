"""Isolated deterministic mock upstream server for built-container Compose smoke tests."""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_GEMINI_KEY = os.environ.get("MOCK_GEMINI_KEY", "")
_GROQ_KEY = os.environ.get("MOCK_GROQ_KEY", "")


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _send(self, status: int, payload: dict[str, object]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send(200, {"status": "ok"})
            return
        self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)

        if self.path.startswith("/v1beta/models/") and self.path.endswith(
            ":generateContent"
        ):
            if self.headers.get("x-goog-api-key") != _GEMINI_KEY:
                self._send(401, {"error": "invalid_key"})
                return
            self._send(
                200,
                {
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {
                                "parts": [
                                    {"text": "hidden thought", "thought": True},
                                    {"text": "deterministic-container-smoke-reply"},
                                ]
                            },
                        }
                    ],
                    "modelVersion": "gemini-2.5-fixture",
                    "usageMetadata": {
                        "promptTokenCount": 10,
                        "candidatesTokenCount": 5,
                        "thoughtsTokenCount": 20,
                        "totalTokenCount": 35,
                    },
                },
            )
            return

        if self.path == "/openai/v1/chat/completions":
            if self.headers.get("Authorization") != f"Bearer {_GROQ_KEY}":
                self._send(401, {"error": "invalid_key"})
                return
            self._send(
                200,
                {
                    "model": "groq-fixture",
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "deterministic-groq-fallback-reply",
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 25,
                        "total_tokens": 35,
                    },
                },
            )
            return

        self._send(404, {"error": "not_found"})


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 9090), _Handler)
    server.serve_forever()
