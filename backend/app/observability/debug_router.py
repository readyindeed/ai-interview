"""Debug tracing routes (M03 D12; REA-46). M07's inspector consumes them; no others exist.

* ``GET /settings/debug-tracing`` -> ``{enabled}``.
* ``PUT /settings/debug-tracing`` with ``{enabled: bool}`` -> ``{enabled}``.
  Affects the next turn attempt, never one already running (D11).
* ``GET /debug-traces?session_id=&turn_id=&limit=`` -> ``{items}``, newest
  first; ``limit`` 1 to 200, default 50.
* ``DELETE /debug-traces[?session_id=]`` -> 204. Deletes from ``debug_traces``
  only (``debug_traces.delete_debug_traces``); sessions, turns, messages,
  ``llm_calls`` and summaries stay.

PUT and DELETE are unsafe methods, so ``OriginMiddleware`` applies the M00 D7
CSRF checks first. Errors use the M00 D6 body. The stored payloads are already
redacted; they are returned as stored and never logged.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import select

from app.observability import debug_traces
from app.observability.debug_traces import DebugTracing, Sessionmaker
from app.observability.models import DebugTrace

router = APIRouter(tags=["debug"])

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


class TracingState(BaseModel):
    enabled: bool


class TracingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool


class TraceItem(BaseModel):
    id: uuid.UUID
    created_at: datetime
    session_id: uuid.UUID
    turn_id: uuid.UUID | None
    report_job_id: uuid.UUID | None
    llm_call_id: uuid.UUID | None
    execution_id: uuid.UUID
    kind: str
    payload: dict[str, Any]
    payload_bytes: int
    truncated: bool
    redaction_version: str


class TraceList(BaseModel):
    items: list[TraceItem]


def _toggle(request: Request) -> DebugTracing:
    toggle: DebugTracing = request.app.state.debug_tracing
    return toggle


def _sessionmaker(request: Request) -> Sessionmaker:
    maker: Sessionmaker = request.app.state.sessionmaker
    return maker


@router.get("/settings/debug-tracing")
async def get_debug_tracing(request: Request) -> TracingState:
    return TracingState(enabled=_toggle(request).enabled)


@router.put("/settings/debug-tracing")
async def put_debug_tracing(body: TracingBody, request: Request) -> TracingState:
    toggle = _toggle(request)
    toggle.set(enabled=body.enabled)
    return TracingState(enabled=toggle.enabled)


@router.get("/debug-traces")
async def list_debug_traces(
    request: Request,
    session_id: uuid.UUID | None = None,
    turn_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> TraceList:
    query = select(DebugTrace).order_by(DebugTrace.created_at.desc(), DebugTrace.id.desc())
    if session_id is not None:
        query = query.where(DebugTrace.session_id == session_id)
    if turn_id is not None:
        query = query.where(DebugTrace.turn_id == turn_id)
    async with _sessionmaker(request)() as db:
        rows = (await db.execute(query.limit(limit))).scalars().all()
    return TraceList(items=[TraceItem.model_validate(row, from_attributes=True) for row in rows])


@router.delete("/debug-traces", status_code=204, response_class=Response)
async def delete_debug_traces(request: Request, session_id: uuid.UUID | None = None) -> Response:
    # The service function, shared with the eval session runner (REA-149).
    await debug_traces.delete_debug_traces(_sessionmaker(request), session_id=session_id)
    return Response(status_code=204)
