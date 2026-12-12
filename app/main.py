from typing import Literal

from fastapi import FastAPI

from app.config import Settings


def create_app() -> FastAPI:
    settings = Settings.from_env()
    application = FastAPI(title=settings.app_name)

    @application.get("/health/live")
    async def liveness() -> dict[str, Literal["ok"]]:
        return {"status": "ok"}

    return application


app = create_app()
