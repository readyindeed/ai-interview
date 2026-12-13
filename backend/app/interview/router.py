"""Session and turn routes (M01 D7, D8).

* ``POST /sessions`` creates a session for a scenario and provider (201).
* ``GET /sessions/{id}`` returns the session, its transcript and its turns.
* ``POST /sessions/{id}/turns`` stores the candidate message (Tx1) and streams
  the turn as SSE (REA-66). Tx1 also freezes the canvas; an optional
  ``canvas_version`` that is not the draft's is a 409 ``canvas_out_of_sync``
  with the current ``ETag`` (M04 D10, REA-68).
* ``POST /sessions/{id}/turns/{turn_id}/retry`` sets the latest failed or
  cancelled turn running again and streams it.
* ``POST /sessions/{id}/pause``, ``/resume``, ``/finish`` and
  ``GET /sessions/{id}/state``: the M02 lifecycle (D12), each returning a
  ``SessionStateView``. No report route exists in M02.

The scenario snapshot is never returned: it holds the reference design.
POST is an unsafe method, so ``OriginMiddleware`` applies the M00 D7 checks first.

**How a turn route streams.** FastAPI's native SSE (``EventSourceResponse``)
streams whatever a generator path operation yields and adds a keep-alive
comment every 15 s. Once the generator runs, the 200 status is already sent, so
everything that can still be refused with a JSON error must happen before it:
that is the ``_new_turn`` / ``_retry_turn`` dependency. It runs Tx1; an
``InterviewError`` there becomes the M00 D6 JSON body with the D7 status code
(``install_error_handler``). After Tx1 every outcome is an SSE event.

**Disconnect.** Uvicorn reports the client going away; Starlette then cancels
the response, and FastAPI cancels the task that pulls events from the path
operation. The workflow sees ``CancelledError`` and marks the turn
``cancelled``. The dependency also closes the workflow's generator when the
request ends, and cancels a turn whose generator never started, so no turn is
left ``running``.
"""

import inspect
import uuid
from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Literal

import structlog
from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    ValidationError,
)

from app.api.errors import ErrorBody, error_response
from app.interview import history, lifecycle, service
from app.interview.domain.state import SessionStateView
from app.interview.events import TurnEvent
from app.interview.model_config import parse_model_config
from app.interview.models import InterviewSession, Message, Turn
from app.interview.service import (
    BegunTurn,
    CanvasOutOfSync,
    ErrorCode,
    InterviewError,
    StoredDataError,
)
from app.interview.workflow import runner
from app.llm.contracts import ModelConfig
from app.observability.llm_calls import UsageTotals, session_usage_totals, sessions_usage_totals
from app.reports.events import JobStatus
from app.reports.service import latest_job_statuses

router = APIRouter(tags=["sessions"])

_STATUS: dict[ErrorCode, int] = {
    "validation_error": 422,
    "scenario_not_found": 404,
    "session_not_found": 404,
    "provider_key_missing": 409,
    "model_not_configured": 409,
    "idempotency_conflict": 422,
    # M07 A2 (REA-77): as on the report route.
    "provider_not_supported": 422,
    "model_not_discovered": 422,
    "model_capability_missing": 422,
    # Everything else is 409: turn_in_progress, turn_already_completed,
    # turn_retry_required, turn_not_retryable, session_outdated,
    # session_paused, session_completed, state_conflict, canvas_out_of_sync.
}


class RequestedModelsBody(BaseModel):
    """M07 D7: per-profile models; a missing one is the provider's default. The D1
    ID rule is the service's, so its refusals keep their own codes."""

    model_config = ConfigDict(extra="forbid")

    fast: StrictStr | None = None
    balanced: StrictStr | None = None
    quality: StrictStr | None = None


class CreateSessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario_id: StrictStr
    provider: Literal["openai", "baseten"]
    # ``model_config`` is reserved on Pydantic models: read under its contract name.
    models: RequestedModelsBody | None = Field(default=None, alias="model_config")


class SessionOut(BaseModel):
    id: uuid.UUID
    scenario_id: str
    scenario_version: int
    provider: str
    # ``model_config`` is reserved on Pydantic models, so the field is renamed
    # and serialised under its contract name.
    models: ModelConfig = Field(serialization_alias="model_config")
    # M07 D5, D7 (REA-77): what the session runs on that is unverified or unknown,
    # from the snapshot stored at creation; empty for a session from before it.
    capability_warnings: list[str]
    status: str
    state_version: int
    created_at: datetime

    def to_json(self) -> dict[str, object]:
        return self.model_dump(mode="json", by_alias=True)

    @classmethod
    def from_row(cls, row: InterviewSession) -> SessionOut:
        try:
            models, snapshot = parse_model_config(row.model_config)
        except ValidationError:
            raise StoredDataError("interview_sessions.model_config failed validation") from None
        return cls(
            id=row.id,
            scenario_id=row.scenario_id,
            scenario_version=row.scenario_version,
            provider=row.provider,
            models=models,
            capability_warnings=snapshot.warnings if snapshot is not None else [],
            status=row.status,
            state_version=row.state_version,
            created_at=row.created_at,
        )


class MessageOut(BaseModel):
    id: uuid.UUID
    turn_id: uuid.UUID
    role: str
    content: str
    created_at: datetime

    @classmethod
    def from_row(cls, row: Message) -> MessageOut:
        return cls(
            id=row.id,
            turn_id=row.turn_id,
            role=row.role,
            content=row.content,
            created_at=row.created_at,
        )


class TurnOut(BaseModel):
    id: uuid.UUID
    seq: int
    client_turn_id: uuid.UUID
    status: str
    attempt_count: int
    error_code: str | None
    # M04 D10, additive: the canvas revision frozen at the turn's start; null for
    # turns from before M04.
    canvas_revision_id: uuid.UUID | None

    @classmethod
    def from_row(cls, row: Turn) -> TurnOut:
        return cls(
            id=row.id,
            seq=row.seq,
            client_turn_id=row.client_turn_id,
            status=row.status,
            attempt_count=row.attempt_count,
            error_code=row.error_code,
            canvas_revision_id=row.canvas_revision_id,
        )


def _error(exc: InterviewError) -> JSONResponse:
    response = error_response(_STATUS.get(exc.code, 409), exc.code, exc.message)
    if isinstance(exc, CanvasOutOfSync):
        # M04 D10: the draft's current version, as the canvas GET's strong ETag.
        response.headers["ETag"] = f'"{exc.current_version}"'
    return response


@router.post("/sessions", status_code=201, responses={404: {"model": ErrorBody}})
async def create_session(body: CreateSessionBody, request: Request) -> JSONResponse:
    state = request.app.state
    try:
        row = await service.create_session(
            state.sessionmaker,
            catalog=state.scenarios,
            settings=state.settings,
            credentials=state.credentials,
            scenario_id=body.scenario_id,
            provider=body.provider,
            requested=(
                service.RequestedModels(**body.models.model_dump())
                if body.models is not None
                else None
            ),
            is_discovered=state.discovery.is_discovered,
        )
    except InterviewError as exc:
        return _error(exc)
    out = SessionOut.from_row(row)
    return JSONResponse(out.to_json(), status_code=201)


class SessionListItem(BaseModel):
    """One row of the session history (REA-88): these fields only, never a message,
    the canvas, the snapshot or a key."""

    id: uuid.UUID
    scenario_id: str
    scenario_title: str | None
    provider: str
    status: str
    current_phase: str
    completion_kind: str | None
    created_at: datetime
    updated_at: datetime
    # The newest report job's status; ``None`` when no report was requested.
    report_status: JobStatus | None
    usage_totals: UsageTotals


class SessionListPage(BaseModel):
    items: list[SessionListItem]
    next_cursor: str | None


@router.get("/sessions", response_model=SessionListPage, responses={422: {"model": ErrorBody}})
async def list_sessions(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=history.MAX_LIMIT)] = history.DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query()] = None,
) -> JSONResponse:
    """The session history, newest first (M07 A11). A UI list only: no AI context
    reads it."""
    try:
        after = history.decode_cursor(cursor) if cursor is not None else None
    except history.InvalidCursor:
        return error_response(422, "validation_error", "The cursor is not valid.")
    sessionmaker = request.app.state.sessionmaker
    page = await history.list_sessions(sessionmaker, limit=limit, cursor=after)
    ids = [row.id for row in page.rows]
    usage = await sessions_usage_totals(sessionmaker, ids)
    reports = await latest_job_statuses(sessionmaker, ids)
    body = SessionListPage(
        items=[
            SessionListItem(
                id=row.id,
                scenario_id=row.scenario_id,
                scenario_title=row.scenario_title,
                provider=row.provider,
                status=row.status,
                current_phase=row.current_phase,
                completion_kind=row.completion_kind,
                created_at=row.created_at,
                updated_at=row.updated_at,
                report_status=reports.get(row.id),
                usage_totals=usage[row.id],
            )
            for row in page.rows
        ],
        next_cursor=page.next_cursor,
    )
    return JSONResponse(body.model_dump(mode="json"))


@router.get("/sessions/{session_id}", responses={404: {"model": ErrorBody}})
async def get_session(session_id: uuid.UUID, request: Request) -> JSONResponse:
    sessionmaker = request.app.state.sessionmaker
    try:
        view = await service.get_session_view(sessionmaker, session_id)
    except InterviewError as exc:
        return _error(exc)
    totals = await session_usage_totals(sessionmaker, session_id)
    return JSONResponse(
        {
            "session": SessionOut.from_row(view.session).to_json(),
            "messages": [MessageOut.from_row(m).model_dump(mode="json") for m in view.messages],
            "turns": [TurnOut.from_row(t).model_dump(mode="json") for t in view.turns],
            # Sums of known values; ``incomplete`` when any call's usage or cost is unknown (D13).
            "usage_totals": totals.model_dump(mode="json"),
        }
    )


# --- Turns (REA-66) ---------------------------------------------------------------


class PostTurnBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_turn_id: uuid.UUID
    # 1-8000 characters after trimming; checked by the service (D7).
    content: StrictStr
    # M04 D10: the canvas draft version the client saved last. Absent: freeze
    # whatever the draft is now.
    canvas_version: Annotated[StrictInt, Field(ge=0)] | None = None


type TurnStream = AsyncGenerator[TurnEvent]


@asynccontextmanager
async def _owned_stream(
    request: Request, config: service.SessionLlmConfig, begun: BegunTurn
) -> AsyncIterator[TurnStream]:
    """The workflow's event stream, owned for the length of the request.

    Entered right after Tx1 commits. Nothing here awaits before the ``try``, so
    from the moment Tx1 returns the ``finally`` owns the running turn. A context
    manager, not a generator the dependency iterates: ``async with`` runs the
    ``finally`` when the request ends, not when the event loop's async-generator
    finalizer gets to it (REA-66 review).
    """
    state = request.app.state
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    stream = runner.run_turn(
        state.sessionmaker,
        gateway_factory=state.gateway_factory,
        provider=config.provider,
        model_config=config.model_config,
        begun=begun,
        request_id=request_id if isinstance(request_id, str) else None,
        debug_tracing=state.debug_tracing,
    )
    try:
        yield stream
    finally:
        never_started = inspect.getasyncgenstate(stream) == inspect.AGEN_CREATED
        # A generator left at a ``yield`` (the response was cancelled while it
        # waited to send) gets GeneratorExit and cancels its turn now.
        await stream.aclose()
        if never_started:
            # Its body never ran, so nothing else would end the running turn.
            await service.cancel_turn(
                state.sessionmaker, turn_id=begun.turn.id, attempt=begun.turn.attempt_count
            )


async def _new_turn(
    session_id: uuid.UUID, body: PostTurnBody, request: Request
) -> AsyncIterator[TurnStream]:
    """Tx1 for a new turn. Refusals here are JSON, before any SSE byte.

    The session config is read before Tx1: a failure there leaves no turn behind.
    """
    config = await service.load_llm_config(request.app.state.sessionmaker, session_id)
    begun = await service.begin_turn(
        request.app.state.sessionmaker,
        session_id=session_id,
        client_turn_id=body.client_turn_id,
        content=body.content,
        canvas_version=body.canvas_version,
        workflow_version=runner.WORKFLOW_VERSION,
    )
    async with _owned_stream(request, config, begun) as stream:
        yield stream


async def _retry_turn(
    session_id: uuid.UUID, turn_id: uuid.UUID, request: Request
) -> AsyncIterator[TurnStream]:
    """Tx1 for a retry: the stored candidate message, the session's provider and models."""
    config = await service.load_llm_config(request.app.state.sessionmaker, session_id)
    # A retry runs, and records, the decision-first workflow, also for a turn
    # that first ran under the M01 baseline (decided on 2026-12-02).
    begun = await service.begin_retry(
        request.app.state.sessionmaker,
        session_id=session_id,
        turn_id=turn_id,
        workflow_version=runner.WORKFLOW_VERSION,
    )
    async with _owned_stream(request, config, begun) as stream:
        yield stream


def _sse(event: TurnEvent) -> ServerSentEvent:
    # D8: SSE ``event`` = type, ``id`` = seq, data = the whole envelope.
    return ServerSentEvent(raw_data=event.model_dump_json(), event=event.type, id=str(event.seq))


_TURN_ERRORS: dict[int | str, dict[str, object]] = {
    404: {"model": ErrorBody},
    409: {"model": ErrorBody},
    422: {"model": ErrorBody},
}


@router.post(
    "/sessions/{session_id}/turns", response_class=EventSourceResponse, responses=_TURN_ERRORS
)
async def post_turn(
    stream: Annotated[TurnStream, Depends(_new_turn)],
) -> AsyncIterable[ServerSentEvent]:
    async for event in stream:
        yield _sse(event)


@router.post(
    "/sessions/{session_id}/turns/{turn_id}/retry",
    response_class=EventSourceResponse,
    responses=_TURN_ERRORS,
)
async def retry_turn(
    stream: Annotated[TurnStream, Depends(_retry_turn)],
) -> AsyncIterable[ServerSentEvent]:
    async for event in stream:
        yield _sse(event)


# --- Lifecycle (M02 D12) ----------------------------------------------------------------


class LifecycleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_state_version: Annotated[StrictInt, Field(ge=1)]


def _exactly_true(value: object) -> object:
    """``Literal[True]`` alone also takes 1, because ``1 == True`` in Python."""
    if value is not True:
        raise ValueError("must be true")
    return value


class FinishBody(LifecycleBody):
    # Only the JSON value ``true``: an explicit confirmation, never a default.
    confirm: Annotated[Literal[True], BeforeValidator(_exactly_true)]


_LIFECYCLE_ERRORS: dict[int | str, dict[str, object]] = {
    404: {"model": ErrorBody},
    409: {"model": ErrorBody},
    422: {"model": ErrorBody},
}


def _now() -> datetime:
    return datetime.now(UTC)


def _state(view: SessionStateView) -> JSONResponse:
    return JSONResponse(view.model_dump(mode="json"))


@router.get("/sessions/{session_id}/state", responses=_LIFECYCLE_ERRORS)
async def get_state(session_id: uuid.UUID, request: Request) -> JSONResponse:
    view = await lifecycle.get_state(request.app.state.sessionmaker, session_id, now=_now())
    return _state(view)


@router.post("/sessions/{session_id}/pause", responses=_LIFECYCLE_ERRORS)
async def pause_session(
    session_id: uuid.UUID, body: LifecycleBody, request: Request
) -> JSONResponse:
    view = await lifecycle.pause(
        request.app.state.sessionmaker,
        session_id=session_id,
        expected_state_version=body.expected_state_version,
        now=_now(),
    )
    return _state(view)


@router.post("/sessions/{session_id}/resume", responses=_LIFECYCLE_ERRORS)
async def resume_session(
    session_id: uuid.UUID, body: LifecycleBody, request: Request
) -> JSONResponse:
    view = await lifecycle.resume(
        request.app.state.sessionmaker,
        session_id=session_id,
        expected_state_version=body.expected_state_version,
        now=_now(),
    )
    return _state(view)


@router.post("/sessions/{session_id}/finish", responses=_LIFECYCLE_ERRORS)
async def finish_session(session_id: uuid.UUID, body: FinishBody, request: Request) -> JSONResponse:
    """Early finish. Makes no LLM call and creates no report (D2)."""
    view = await lifecycle.finish(
        request.app.state.sessionmaker,
        session_id=session_id,
        expected_state_version=body.expected_state_version,
        now=_now(),
    )
    return _state(view)


async def _interview_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, InterviewError):  # registered only for this type
        raise exc
    return _error(exc)


def install_error_handler(app: FastAPI) -> None:
    """Refusals raised in the turn dependencies and the lifecycle routes become
    D7 JSON errors."""
    app.add_exception_handler(InterviewError, _interview_error_handler)
