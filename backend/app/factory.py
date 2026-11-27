"""Application factory: builds a FastAPI app from explicit settings and dependencies.

Kept separate from ``app.main`` so that importing the factory (as tests do)
never reads the process environment.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import health
from app.api.errors import install_error_handlers
from app.config import Settings
from app.readiness import ReadinessCheck, persistence_not_configured

logger = logging.getLogger(__name__)

API_PREFIX = "/api"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Owns startup and shutdown. M00-T03 adds the database engine here."""
    settings: Settings = app.state.settings
    logger.info("application startup (env=%s)", settings.env)
    try:
        yield
    finally:
        logger.info("application shutdown")


def create_app(
    settings: Settings,
    *,
    readiness_check: ReadinessCheck = persistence_not_configured,
) -> FastAPI:
    app = FastAPI(
        title="AI Interview Platform",
        lifespan=lifespan,
        # The built-in docs pages load remote assets, and no schema endpoint is
        # part of the M00 HTTP contract.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.readiness_check = readiness_check

    install_error_handlers(app)
    app.include_router(health.router, prefix=API_PREFIX)
    return app
