"""Liveness and readiness routes."""

from typing import Literal

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.readiness import ReadinessCheck

logger = structlog.stdlib.get_logger(__name__)

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok"]


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]


@router.get("/health")
async def health() -> HealthResponse:
    """Liveness: the process is up. Never touches the database."""
    return HealthResponse(status="ok")


@router.get("/ready", response_model=ReadinessResponse)
async def ready(request: Request) -> JSONResponse:
    """Readiness: 200 when the app can serve traffic, otherwise 503."""
    check: ReadinessCheck = request.app.state.readiness_check
    result = await check()
    if result.ready:
        return JSONResponse(ReadinessResponse(status="ready").model_dump())
    logger.warning("readiness_failed", reason=result.reason)
    return JSONResponse(ReadinessResponse(status="not_ready").model_dump(), status_code=503)
