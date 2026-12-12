from os import environ
from typing import Self

from pydantic import BaseModel, Field


class Settings(BaseModel):
    app_name: str = Field(default="AegisGate", min_length=1)

    @classmethod
    def from_env(cls) -> Self:
        if "AEGISGATE_APP_NAME" in environ:
            return cls(app_name=environ["AEGISGATE_APP_NAME"])
        return cls()
