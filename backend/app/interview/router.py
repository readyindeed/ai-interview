"""Session routes (M01 D7). Turn routes and SSE arrive with M01-T05.

* ``POST /sessions`` creates a session for a scenario and provider (201).
* ``GET /sessions/{id}`` returns the session, its transcript and its turns.

The scenario snapshot is never returned: it holds the reference design.
POST is an unsafe method, so ``OriginMiddleware`` applies the M00 D7 checks first.
"""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from app.api.errors import ErrorBody, error_response
from app.interview import service
from app.interview.models import InterviewSession, Message, Turn
from app.interview.service import ErrorCode, InterviewError
from app.llm.contracts import ModelConfig

router = APIRouter(tags=["sessions"])

_STATUS: dict[ErrorCode, int] = {
    "validation_error": 422,
    "scenario_not_found": 404,
    "session_not_found": 404,
    "provider_key_missing": 409,
    "model_not_configured": 409,
}


class CreateSessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario_id: StrictStr
    provider: Literal["openai", "baseten"]


class SessionOut(BaseModel):
    id: uuid.UUID
    scenario_id: str
    scenario_version: int
    provider: str
    # ``model_config`` is reserved on Pydantic models, so the field is renamed
    # and serialised under its contract name.
    models: ModelConfig = Field(serialization_alias="model_config")
    status: str
    state_version: int
    created_at: datetime

    def to_json(self) -> dict[str, object]:
        return self.model_dump(mode="json", by_alias=True)

    @classmethod
    def from_row(cls, row: InterviewSession, models: ModelConfig) -> SessionOut:
        return cls(
            id=row.id,
            scenario_id=row.scenario_id,
            scenario_version=row.scenario_version,
            provider=row.provider,
            models=models,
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

    @classmethod
    def from_row(cls, row: Turn) -> TurnOut:
        return cls(
            id=row.id,
            seq=row.seq,
            client_turn_id=row.client_turn_id,
            status=row.status,
            attempt_count=row.attempt_count,
            error_code=row.error_code,
        )


def _error(exc: InterviewError) -> JSONResponse:
    return error_response(_STATUS.get(exc.code, 409), exc.code, exc.message)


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
        )
    except InterviewError as exc:
        return _error(exc)
    out = SessionOut.from_row(row, ModelConfig.model_validate(row.model_config))
    return JSONResponse(out.to_json(), status_code=201)


@router.get("/sessions/{session_id}", responses={404: {"model": ErrorBody}})
async def get_session(session_id: uuid.UUID, request: Request) -> JSONResponse:
    try:
        view = await service.get_session_view(request.app.state.sessionmaker, session_id)
    except InterviewError as exc:
        return _error(exc)
    return JSONResponse(
        {
            "session": SessionOut.from_row(view.session, view.model_config).to_json(),
            "messages": [MessageOut.from_row(m).model_dump(mode="json") for m in view.messages],
            "turns": [TurnOut.from_row(t).model_dump(mode="json") for t in view.turns],
            # M01-T06 fills this from llm_calls. Unknown is null, never zero (D13).
            "usage_totals": None,
        }
    )
