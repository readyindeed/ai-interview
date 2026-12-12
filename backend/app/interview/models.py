"""Interview tables (M01 D4, ``0002_interview_core``; M02 D6, ``0004_interview_state``;
M04 D7, ``0006_canvas``; M05 D11, ``0007_agent_tools``).

The migration is the source of truth for constraints and indexes; these
mappings mirror it for the ORM. JSONB columns are plain dicts here and are
validated with Pydantic in ``app.interview.service`` on write and read.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, FetchedValue, ForeignKey, Integer, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.persistence.base import Base

# Names of constraints the service inspects (see ``service.is_running_turn_violation``).
ONE_RUNNING_TURN_INDEX = "uq_turns_one_running_per_session"
# ``session_constraints.is_duplicate_activation``.
ONE_ACTIVATION_PER_CONSTRAINT = "uq_session_constraints_session_constraint"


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
    # M02: phase and lifecycle. Server defaults start a new session active in
    # problem_introduction with an empty state.v1 domain state.
    current_phase: Mapped[str] = mapped_column(Text, server_default="problem_introduction")
    phase_started_at: Mapped[datetime] = _created_at()
    phase_turn_count: Mapped[int] = mapped_column(Integer, server_default="0")
    phase_active_ms: Mapped[int] = mapped_column(BigInteger, server_default="0")
    active_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    completion_kind: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Validated with ``DomainState`` on read and write.
    domain_state: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=FetchedValue())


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
    # M02 (D6). ``phase_at_start`` is null for M01 turns.
    phase_at_start: Mapped[str | None] = mapped_column(Text)
    decision: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    decision_schema_version: Mapped[str | None] = mapped_column(Text)
    # M04 D7, D10 (``0006_canvas``): the canvas revision frozen when the turn
    # started. Null for turns from before M04. A plain column here: the foreign
    # key to ``canvas_revisions`` lives in the migration, and naming it would need
    # that table in this metadata.
    canvas_revision_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("interview_sessions.id"))
    turn_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("turns.id"))
    role: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class PhaseTransition(Base):
    """One phase exit (M02 D6): a turn's controlled exit or an early finish."""

    __tablename__ = "phase_transitions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("interview_sessions.id"))
    turn_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("turns.id"))
    from_phase: Mapped[str] = mapped_column(Text)
    to_phase: Mapped[str] = mapped_column(Text)
    exit_reason: Mapped[str] = mapped_column(Text)
    unmet_item_ids: Mapped[list[str]] = mapped_column(JSONB)
    coverage_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # The ended phase's active time, paused time excluded (REA-144). ``NULL`` on
    # rows written before ``0010_phase_active_time``: unknown, never zero.
    active_ms: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = _created_at()


class SessionConstraint(Base):
    """A scenario constraint active in a session (M05 D10, D11).

    Inserted only by a successful turn's commit, with its assistant message
    (``app.interview.turn_commit``); never updated or deleted in V1.
    ``UNIQUE(session_id, constraint_id)`` (``ONE_ACTIVATION_PER_CONSTRAINT``)
    lives in the migration.
    """

    __tablename__ = "session_constraints"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("interview_sessions.id", ondelete="CASCADE")
    )
    constraint_id: Mapped[str] = mapped_column(Text)
    activated_turn_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("turns.id"))
    phase: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
