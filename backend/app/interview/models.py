"""Interview tables (M01 D4, migration ``0002_interview_core``).

The migration is the source of truth for constraints and indexes; these
mappings mirror it for the ORM. JSONB columns are plain dicts here and are
validated with Pydantic in ``app.interview.service`` on write and read.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.persistence.base import Base

# Names of constraints the service inspects (see ``service.is_running_turn_violation``).
ONE_RUNNING_TURN_INDEX = "uq_turns_one_running_per_session"


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class InterviewSession(Base):
    __tablename__ = "interview_sessions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    scenario_id: Mapped[str] = mapped_column(Text)
    scenario_version: Mapped[int] = mapped_column(Integer)
    scenario_content_hash: Mapped[str] = mapped_column(Text)
    scenario_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    snapshot_schema_version: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(Text)
    # ``model_config`` is reserved on Pydantic models, not on SQLAlchemy ones.
    model_config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text, server_default="active")
    app_version: Mapped[str] = mapped_column(Text)
    state_version: Mapped[int] = mapped_column(Integer, server_default="1")
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()


class Turn(Base):
    __tablename__ = "turns"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("interview_sessions.id"))
    seq: Mapped[int] = mapped_column(Integer)
    client_turn_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(Text)
    attempt_count: Mapped[int] = mapped_column(Integer, server_default="1")
    error_code: Mapped[str | None] = mapped_column(Text)
    workflow_version: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("interview_sessions.id"))
    turn_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("turns.id"))
    role: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
