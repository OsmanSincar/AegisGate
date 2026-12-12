import asyncio

from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch

from app.main import app, create_app


def test_liveness_is_public() -> None:
    async def get_liveness() -> tuple[int, object]:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.get("/health/live")
        return response.status_code, response.json()

    assert asyncio.run(get_liveness()) == (200, {"status": "ok"})


def test_app_name_can_be_configured(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("AEGISGATE_APP_NAME", "AegisGate Test")

    assert create_app().title == "AegisGate Test"
