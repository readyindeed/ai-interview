"""Alembic environment (async template, adapted).

The database URL comes from the app settings (``APP_DATABASE_URL``), never from
``alembic.ini``, so no credentials live in files. Tests pass their own
``Settings`` through ``config.attributes["settings"]``.

Migrations run only through ``alembic upgrade head``; the app never migrates.
"""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import Connection

from app.config import Settings, get_settings
from app.persistence.database import build_engine

config = context.config

# Use the logging setup from alembic.ini on the command line. Tests turn this
# off so pytest's log capture keeps working. disable_existing_loggers=False
# keeps the app's own loggers enabled.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Migrations are written by hand (no autogenerate), so no ORM metadata is wired here.
target_metadata = None


def _settings() -> Settings:
    settings = config.attributes.get("settings")
    if isinstance(settings, Settings):
        return settings
    return get_settings()


def run_migrations_offline() -> None:
    """``alembic upgrade --sql``: write the SQL out instead of running it."""
    context.configure(
        url=_settings().database_url.get_secret_value(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    # Same engine settings as the app (driver check, application_name).
    engine = build_engine(_settings())
    try:
        async with engine.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await engine.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
