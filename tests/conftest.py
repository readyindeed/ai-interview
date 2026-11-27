import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings, get_settings

# A recognisable fake secret: it must never appear in reprs, logs or responses.
SENTINEL_SECRET = "SENTINEL-db-secret-7f3a"  # noqa: S105  # not a real credential
SENTINEL_DATABASE_URL = f"postgresql+asyncpg://user:{SENTINEL_SECRET}@db:5432/app"


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's shell (APP_* variables) out of every test."""
    for name in list(os.environ):
        if name.startswith("APP_"):
            monkeypatch.delenv(name)
    get_settings.cache_clear()


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url=SENTINEL_DATABASE_URL)  # type: ignore[arg-type]


@asynccontextmanager
async def serve(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Run the app's lifespan and yield a client for it.

    ``ASGITransport`` does not run the lifespan itself, so it is entered here.
    ``raise_app_exceptions=False`` lets tests see the 500 response that a real
    server would send, instead of the re-raised exception.
    """
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            yield c
