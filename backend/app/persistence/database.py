"""Builds the async engine and session factory from the app settings.

There is no module-level engine. The app lifespan (``app.factory``) creates one
engine per process at startup and disposes it at shutdown. Alembic's
``env.py`` builds its own short-lived engine with the same function.
"""

from sqlalchemy import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import Settings

REQUIRED_DRIVER = "postgresql+asyncpg"

# Shown in pg_stat_activity, so the app's connections can be told apart from
# psql sessions or other tools.
APPLICATION_NAME = "ready-indeed"


class DatabaseConfigError(ValueError):
    """APP_DATABASE_URL cannot be used. The message never contains the URL."""


def safe_url(url: str | URL) -> str:
    """The URL without secrets, safe for logs and messages.

    ``hide_password=True`` masks only the ``user:password@`` part. Query
    parameters can carry credentials too (asyncpg accepts ``?password=...``),
    so all of them are dropped rather than filtered by name.
    """
    try:
        parsed = make_url(url)
    except ArgumentError, ValueError:
        return "<invalid database URL>"
    return parsed.set(query={}).render_as_string(hide_password=True)


def build_engine(settings: Settings) -> AsyncEngine:
    """Creates the engine. This does not connect: the pool connects on first use.

    Raises ``DatabaseConfigError`` for a malformed URL or a driver other than
    asyncpg. ``from None`` drops the original exception from the traceback,
    because SQLAlchemy and int() errors can quote the URL, password included.
    """
    try:
        url = make_url(settings.database_url.get_secret_value())
    except ArgumentError, ValueError:
        raise DatabaseConfigError("APP_DATABASE_URL is not a valid database URL.") from None

    if url.drivername != REQUIRED_DRIVER:
        raise DatabaseConfigError(
            f"APP_DATABASE_URL must use the {REQUIRED_DRIVER} driver, for example "
            f"{REQUIRED_DRIVER}://user:password@host:5432/dbname."
        )

    try:
        return create_async_engine(
            url,
            pool_pre_ping=True,  # replace connections the server closed while idle
            pool_size=5,
            max_overflow=5,
            echo=False,
            # Keep bound values out of exception text: an unexpected DB error is
            # logged with its traceback, and parameters can be interview text
            # (M00 D9, REA-111).
            hide_parameters=True,
            connect_args={"server_settings": {"application_name": APPLICATION_NAME}},
        )
    except ArgumentError, ValueError:
        raise DatabaseConfigError("APP_DATABASE_URL is not a valid database URL.") from None


def build_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Session factory. ``expire_on_commit=False`` keeps loaded attributes readable
    after commit; async code cannot lazily reload them."""
    return async_sessionmaker(engine, expire_on_commit=False)
