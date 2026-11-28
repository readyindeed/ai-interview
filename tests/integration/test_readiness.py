"""Readiness against real PostgreSQL: reachable, migrated, timeouts, failures."""

import asyncio
import logging
import time
from collections.abc import Callable

import pytest
from alembic import command
from sqlalchemy import make_url, text

from app.config import Settings
from app.factory import create_app
from app.persistence.database import build_engine
from app.persistence.readiness import DatabaseReadiness, read_script_head
from tests.conftest import SENTINEL_SECRET, serve
from tests.integration.conftest import alembic_config, settings_for


def _with_port(url: str, port: int) -> str:
    return make_url(url).set(port=port).render_as_string(hide_password=False)


def _with_password(url: str, password: str) -> str:
    return make_url(url).set(password=password).render_as_string(hide_password=False)


def _with_query_password(url: str, password: str) -> str:
    """The password moved from user:password@ to ?password=, which asyncpg also accepts."""
    parsed = make_url(url).set(password=None)
    return parsed.update_query_dict({"password": password}).render_as_string(hide_password=False)


async def test_ready_when_migrated_and_reachable(
    test_settings: Settings, migrated_database: None
) -> None:
    async with serve(create_app(test_settings)) as client:
        response = await client.get("/api/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


async def test_not_ready_when_migration_is_pending(
    test_settings: Settings, migrated_database: None, caplog: pytest.LogCaptureFixture
) -> None:
    config = alembic_config(test_settings)
    caplog.set_level(logging.WARNING)
    await asyncio.to_thread(command.downgrade, config, "base")
    try:
        async with serve(create_app(test_settings)) as client:
            response = await client.get("/api/ready")
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}
    assert "migration_pending" in caplog.text


async def test_not_ready_quickly_when_database_is_unreachable(
    test_database_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    settings = settings_for(_with_port(test_database_url, 1))  # nothing listens on port 1
    async with serve(create_app(settings)) as client:
        started = time.monotonic()
        response = await client.get("/api/ready")
        elapsed = time.monotonic() - started
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}
    assert elapsed < 2.5
    # Some systems refuse the connection at once; others retry until the 2 s limit.
    assert "db_unreachable" in caplog.text or "db_timeout" in caplog.text


async def test_timeout_is_reported_as_db_timeout(
    test_settings: Settings, migrated_database: None
) -> None:
    engine = build_engine(test_settings)
    try:
        check = DatabaseReadiness(engine, read_script_head(), timeout=0)
        result = await check()
    finally:
        await engine.dispose()
    assert result.ready is False
    assert result.reason == "db_timeout"


@pytest.mark.parametrize(
    "build_url",
    [
        pytest.param(_with_password, id="password-in-userinfo"),
        pytest.param(_with_query_password, id="password-in-query"),
    ],
)
async def test_wrong_password_never_leaks(
    test_database_url: str,
    caplog: pytest.LogCaptureFixture,
    build_url: Callable[[str, str], str],
) -> None:
    caplog.set_level(logging.DEBUG)
    settings = settings_for(build_url(test_database_url, SENTINEL_SECRET))
    async with serve(create_app(settings)) as client:
        response = await client.get("/api/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}
    assert "db_unreachable" in caplog.text
    assert SENTINEL_SECRET not in caplog.text
    assert SENTINEL_SECRET not in response.text + str(response.headers)


async def test_not_ready_when_version_table_has_several_revisions(
    test_settings: Settings, migrated_database: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A database in an unexpected state answers 503, never 500."""
    caplog.set_level(logging.WARNING)
    engine = build_engine(test_settings)
    insert = text("INSERT INTO alembic_version (version_num) VALUES ('9999_unexpected')")
    delete = text("DELETE FROM alembic_version WHERE version_num = '9999_unexpected'")
    try:
        async with engine.begin() as connection:
            await connection.execute(insert)
        async with serve(create_app(test_settings)) as client:
            response = await client.get("/api/ready")
    finally:
        async with engine.begin() as connection:
            await connection.execute(delete)
        await engine.dispose()
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}
    assert "migration_pending" in caplog.text
