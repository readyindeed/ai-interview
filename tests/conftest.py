# ruff: noqa: E402  # the offline environment must be set before the other imports
# M00 D10: LiteLLM reads its offline switches at import time, and a test module
# may import it while pytest collects. So the offline environment (and the
# verified tiktoken cache, REA-109) is configured here, before any test module
# is imported. tests/unit/test_llm_import_order.py checks this in a fresh process.
from app.llm.offline import configure_offline_env

configure_offline_env()

import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings, get_settings
from tests.outbound_guard import OutboundGuard, guarded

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


# --- Network isolation (M00 Technical Decisions, D13) -----------------------


@pytest.fixture
def outbound_allowlist() -> list[tuple[str, int]]:
    """Non-loopback ``(host, port)`` pairs ``no_outbound`` lets through.

    Empty for unit tests; ``tests/integration`` adds the test database.
    """
    return []


@pytest.fixture
def no_outbound(outbound_allowlist: list[tuple[str, int]]) -> Iterator[OutboundGuard]:
    """Fail on any connection to a destination other than loopback, a Unix
    socket or ``outbound_allowlist``. See ``tests/outbound_guard.py`` for what
    the guard does and does not see."""
    with guarded(outbound_allowlist) as guard:
        yield guard
