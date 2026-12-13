"""Execution Inspector routes (M07 D9, A7; REA-93). Read-only GETs.

* ``GET /inspector/sessions/{id}/executions`` -> ``SessionTree``
* ``GET /inspector/executions/{id}`` -> ``ExecutionDetail`` (one ``llm_calls`` row)
* ``GET /inspector/report-jobs/{id}`` -> ``ReportJobDetail``

An unknown ID is 404 ``not_found`` with the M00 D6 error body; a malformed one
is 422 ``validation_error``. Tracing and trace deletion stay on the M03 routes
(``debug_router``): nothing here writes. See ``app.observability.inspector``.
"""

import uuid
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.api.errors import ErrorBody, error_response
from app.observability import inspector
from app.observability.debug_traces import Sessionmaker

router = APIRouter(prefix="/inspector", tags=["inspector"])

_NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"model": ErrorBody}, 422: {"model": ErrorBody}}


def _sessionmaker(request: Request) -> Sessionmaker:
    maker: Sessionmaker = request.app.state.sessionmaker
    return maker


def _not_found(what: str) -> JSONResponse:
    return error_response(404, "not_found", f"{what} not found.")


@router.get(
    "/sessions/{session_id}/executions",
    response_model=inspector.SessionTree,
    responses=_NOT_FOUND,
)
async def session_executions(session_id: uuid.UUID, request: Request) -> object:
    try:
        return await inspector.session_tree(_sessionmaker(request), session_id)
    except inspector.NotFoundError:
        return _not_found("Session")


@router.get(
    "/executions/{execution_id}",
    response_model=inspector.ExecutionDetail,
    responses=_NOT_FOUND,
)
async def execution(execution_id: uuid.UUID, request: Request) -> object:
    try:
        return await inspector.execution_detail(_sessionmaker(request), execution_id)
    except inspector.NotFoundError:
        return _not_found("Execution")


@router.get(
    "/report-jobs/{job_id}",
    response_model=inspector.ReportJobDetail,
    responses=_NOT_FOUND,
)
async def report_job(job_id: uuid.UUID, request: Request) -> object:
    try:
        return await inspector.report_job_detail(_sessionmaker(request), job_id)
    except inspector.NotFoundError:
        return _not_found("Report job")
