"""A finished interview in the database, for the report tests (REA-37)."""

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.canvas.repository import compare_and_set_draft, ensure_draft, get_draft
from app.canvas.schemas import validate_canvas
from app.config import Settings
from app.content.loader import load_catalog
from app.interview import lifecycle, service
from app.interview.models import InterviewSession
from app.settings.credentials import CredentialStore
from tests.content_fixtures import SCENARIO_ID
from tests.integration.interview_fixtures import fake_mode

type Maker = async_sessionmaker[AsyncSession]

MUTATION = {"Origin": "http://127.0.0.1:8000", "X-App-Request": "1"}


@dataclass(frozen=True)
class AddedTurn:
    turn_id: uuid.UUID
    candidate_id: uuid.UUID
    assistant_id: uuid.UUID | None
    revision_id: uuid.UUID | None


async def new_session(maker: Maker, settings: Settings) -> uuid.UUID:
    row = await service.create_session(
        maker,
        catalog=load_catalog(),
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        scenario_id=SCENARIO_ID,
        provider="openai",
    )
    return row.id


async def add_turn(
    maker: Maker, session_id: uuid.UUID, content: str, *, end: str = "completed"
) -> AddedTurn:
    """One turn that ends ``completed``, ``failed`` or ``cancelled``. No model call."""
    begun = await service.begin_turn(
        maker, session_id=session_id, client_turn_id=uuid.uuid4(), content=content
    )
    turn, attempt, assistant_id = begun.turn.id, begun.turn.attempt_count, None
    if end == "completed":
        done = await service.complete_turn(
            maker,
            turn_id=turn,
            attempt=attempt,
            expected_state_version=begun.state_version,
            content=f"reply to {content}",
        )
        assistant_id = done.assistant.id
    elif end == "failed":
        await service.fail_turn(maker, turn_id=turn, attempt=attempt, code="provider_timeout")
    else:
        await service.cancel_turn(maker, turn_id=turn, attempt=attempt)
    return AddedTurn(turn, begun.candidate.id, assistant_id, begun.turn.canvas_revision_id)


async def draw(maker: Maker, session_id: uuid.UUID, label: str) -> None:
    """Saves a one-node canvas (node ``n1``) as the session's draft."""
    graph, layout = validate_canvas(
        {
            "schema_version": 1,
            "nodes": [{"id": "n1", "type": "service", "label": label}],
            "edges": [],
        },
        {"nodes": {}, "edges": {}},
    )
    async with maker() as db, db.begin():
        await ensure_draft(db, session_id)
        version = (await get_draft(db, session_id)).version
        saved = await compare_and_set_draft(db, session_id, version, graph, layout)
    assert isinstance(saved, int)


async def finish(maker: Maker, session_id: uuid.UUID) -> None:
    async with maker() as db:
        version, now = (
            await db.execute(
                select(InterviewSession.state_version, func.now()).where(
                    InterviewSession.id == session_id
                )
            )
        ).one()
    await lifecycle.finish(maker, session_id=session_id, expected_state_version=version, now=now)


async def finished_session(maker: Maker, settings: Settings, *contents: str) -> uuid.UUID:
    session_id = await new_session(maker, settings)
    for content in contents or ("I would start with requirements.",):
        await add_turn(maker, session_id, content)
    await finish(maker, session_id)
    return session_id


async def set_session(maker: Maker, session_id: uuid.UUID, **values: Any) -> None:
    async with maker() as db, db.begin():
        await db.execute(
            update(InterviewSession).where(InterviewSession.id == session_id).values(**values)
        )
