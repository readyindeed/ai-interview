"""Persistence wiring that can be checked without a database.

Creating an engine does not open a connection, so none of these tests needs
PostgreSQL. Database behaviour is covered in ``tests/integration``.
"""

import logging
import traceback

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.config import Settings
from app.factory import create_app
from app.persistence.database import (
    DatabaseConfigError,
    build_engine,
    build_sessionmaker,
    safe_url,
)
from app.persistence.readiness import DatabaseReadiness, read_script_head
from tests.conftest import SENTINEL_SECRET, serve


def _settings(url: str) -> Settings:
    return Settings(database_url=url)  # type: ignore[arg-type]


async def test_engine_uses_the_agreed_pool_settings(settings: Settings) -> None:
    engine = build_engine(settings)
    try:
        assert isinstance(engine, AsyncEngine)
        assert engine.url.drivername == "postgresql+asyncpg"
        assert engine.echo is False
        # Bound values (interview text) never appear in DB exception text (REA-111).
        assert engine.sync_engine.hide_parameters is True
        pool = engine.pool
        assert pool.size() == 5  # type: ignore[attr-defined]
        assert pool._max_overflow == 5  # type: ignore[attr-defined]
        assert pool._pre_ping is True
    finally:
        await engine.dispose()


async def test_sessionmaker_keeps_objects_usable_after_commit(settings: Settings) -> None:
    engine = build_engine(settings)
    try:
        sessionmaker = build_sessionmaker(engine)
        assert isinstance(sessionmaker, async_sessionmaker)
        assert sessionmaker.kw["expire_on_commit"] is False
    finally:
        await engine.dispose()


# asyncpg also takes the password from the query string, which
# render_as_string(hide_password=True) does not mask.
QUERY_PASSWORD_URL = f"postgresql+asyncpg://user@db:5432/app?password={SENTINEL_SECRET}"


def test_safe_url_hides_the_password(settings: Settings) -> None:
    text = safe_url(settings.database_url.get_secret_value())
    assert SENTINEL_SECRET not in text
    assert "***" in text
    assert "db:5432/app" in text


@pytest.mark.parametrize(
    "url",
    [
        pytest.param(QUERY_PASSWORD_URL, id="password-query"),
        pytest.param(
            f"postgresql+asyncpg://user@db:5432/app?ssl=prefer&password={SENTINEL_SECRET}",
            id="password-among-other-parameters",
        ),
        pytest.param(
            f"postgresql+asyncpg://user@db:5432/app?PASSWORD={SENTINEL_SECRET}",
            id="password-query-other-case",
        ),
    ],
)
def test_safe_url_drops_query_parameters(url: str) -> None:
    text = safe_url(url)
    assert SENTINEL_SECRET not in text
    assert "?" not in text
    assert "db:5432/app" in text


async def test_startup_log_never_contains_a_query_password(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    async with serve(create_app(_settings(QUERY_PASSWORD_URL))) as client:
        await client.get("/api/health")
    assert "database_engine_created" in caplog.text
    assert SENTINEL_SECRET not in caplog.text


@pytest.mark.parametrize(
    "url",
    [
        pytest.param(f"postgresql://user:{SENTINEL_SECRET}@db/app", id="no-asyncpg-driver"),
        pytest.param(f"sqlite+aiosqlite://user:{SENTINEL_SECRET}@/app", id="other-database"),
        pytest.param(f"postgresql+asyncpg://user:{SENTINEL_SECRET}@db:port/app", id="bad-port"),
        pytest.param(f"not a url {SENTINEL_SECRET}", id="unparseable"),
    ],
)
def test_bad_database_url_fails_without_leaking_the_password(url: str) -> None:
    with pytest.raises(DatabaseConfigError) as excinfo:
        build_engine(_settings(url))
    rendered = "".join(traceback.format_exception(excinfo.value))
    assert SENTINEL_SECRET not in rendered
    assert "APP_DATABASE_URL" in str(excinfo.value)


def test_script_head_is_the_latest_revision() -> None:
    assert read_script_head() == "0008_tool_execution_trace"


async def test_lifespan_creates_and_disposes_the_engine(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    app = create_app(settings)
    async with serve(app) as client:
        await client.get("/api/health")
        engine = app.state.engine
        assert isinstance(engine, AsyncEngine)
        assert isinstance(app.state.sessionmaker, async_sessionmaker)
    assert not hasattr(app.state, "engine")
    assert "database_engine_created" in caplog.text
    assert "database_engine_disposed" in caplog.text
    assert SENTINEL_SECRET not in caplog.text


async def test_default_readiness_check_is_the_database_check(settings: Settings) -> None:
    app = create_app(settings)
    async with serve(app):
        assert isinstance(app.state.readiness_check, DatabaseReadiness)


async def test_injected_readiness_check_is_kept(settings: Settings) -> None:
    async def fake() -> None:
        raise AssertionError("not called")

    app = create_app(settings, readiness_check=fake)  # type: ignore[arg-type]
    async with serve(app):
        assert app.state.readiness_check is fake
