"""The session history list (M07-T05, REA-88; M07 A11).

History is a UI list only. It reads a few columns of ``interview_sessions`` and
is never part of any AI context: no workflow, prompt or report reads it, so
there is no cross-session memory.

**Order and paging.** Newest first by ``created_at``, then by ``id`` (both
descending), so two sessions created in the same microsecond still have one
order. The cursor is the last row's ``(created_at, id)`` pair, as base64url JSON.
It is opaque to the client: it may change shape, so the client only passes it
back. Keyset paging, not ``OFFSET``: a session created between two page loads
does not shift the next page.
"""

import base64
import binascii
import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.interview.models import InterviewSession

type Sessionmaker = async_sessionmaker[AsyncSession]

MAX_LIMIT = 50
DEFAULT_LIMIT = 20


class InvalidCursor(ValueError):
    """The cursor was not one this module wrote."""


class _Cursor(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    created_at: AwareDatetime
    id: uuid.UUID


def encode_cursor(created_at: datetime, session_id: uuid.UUID) -> str:
    raw = _Cursor(created_at=created_at, id=session_id).model_dump_json().encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


# Unpadded base64url, nothing else. ``urlsafe_b64decode`` alone would skip
# characters outside the alphabet, so a cursor with garbage could still decode.
_CURSOR_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Raises ``InvalidCursor`` for anything ``encode_cursor`` did not write."""
    if _CURSOR_PATTERN.fullmatch(cursor) is None:
        raise InvalidCursor
    try:
        raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        parsed = _Cursor.model_validate(json.loads(raw))
    except (binascii.Error, ValueError, ValidationError) as exc:
        # ``json.JSONDecodeError`` and ``UnicodeDecodeError`` are ``ValueError``s.
        raise InvalidCursor from exc
    # Canonical form only: one cursor per position.
    if encode_cursor(parsed.created_at, parsed.id) != cursor:
        raise InvalidCursor
    return parsed.created_at, parsed.id


@dataclass(frozen=True)
class SessionRow:
    id: uuid.UUID
    scenario_id: str
    # From the session's own snapshot, not the current content: a later content
    # edit does not rename a past session. ``None`` if the snapshot has no title.
    scenario_title: str | None
    provider: str
    status: str
    current_phase: str
    completion_kind: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class SessionPage:
    rows: list[SessionRow]
    next_cursor: str | None


async def list_sessions(
    sessionmaker: Sessionmaker, *, limit: int, cursor: tuple[datetime, uuid.UUID] | None
) -> SessionPage:
    """One page of sessions, newest first. Reads no message, canvas or key."""
    order = (InterviewSession.created_at, InterviewSession.id)
    query = (
        select(
            InterviewSession.id,
            InterviewSession.scenario_id,
            InterviewSession.scenario_snapshot["scenario"]["title"].astext,
            InterviewSession.provider,
            InterviewSession.status,
            InterviewSession.current_phase,
            InterviewSession.completion_kind,
            InterviewSession.created_at,
            InterviewSession.updated_at,
        )
        .order_by(*(column.desc() for column in order))
        # One extra row says whether there is a next page.
        .limit(limit + 1)
    )
    if cursor is not None:
        query = query.where(tuple_(*order) < tuple_(*cursor))
    async with sessionmaker() as db:
        rows = [SessionRow(*row) for row in await db.execute(query)]
    if len(rows) <= limit:
        return SessionPage(rows, None)
    last = rows[limit - 1]
    return SessionPage(rows[:limit], encode_cursor(last.created_at, last.id))
