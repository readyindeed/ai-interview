"""Execution metadata tables (M01 D5, migrations ``0003_llm_calls``, ``0005_context``
and ``0007_agent_tools``).

The migration is the source of truth for constraints and indexes; this mapping
mirrors it for the ORM. ``llm_calls`` and ``tool_executions`` hold no prompt
text, message content, tool arguments, tool results or credentials.
``debug_traces`` (M03 D11) is the exception for content: opt-in, redacted
before it is written, and deletable apart from domain data.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, Numeric, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.persistence.base import Base


class LlmCall(Base):
    """One provider attempt. Retries are separate rows; ``None`` is unknown, never 0."""

    __tablename__ = "llm_calls"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("interview_sessions.id"))
    turn_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("turns.id"))
    # M06 D6 (``0009_reports``). A plain column here: the foreign key to ``report_jobs``
    # lives in the migration, and naming it would need that table in this metadata.
    report_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    parent_execution_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    request_id: Mapped[str | None] = mapped_column(Text)
    task: Mapped[str] = mapped_column(Text)
    profile: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    adapter: Mapped[str] = mapped_column(Text)
    model_requested: Mapped[str] = mapped_column(Text)
    model_reported: Mapped[str | None] = mapped_column(Text)
    prompt_id: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    # M03 D7: null on rows written before ``0005_context``.
    prompt_sha256: Mapped[str | None] = mapped_column(Text)
    # M03 D13: how the call's context was built; written from M03-T04 on.
    context_meta: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB)
    attempt: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cached_input_tokens: Mapped[int | None] = mapped_column(Integer)
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer)
    total_tokens: Mapped[int | None] = mapped_column(Integer)
    estimated_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    pricing_source: Mapped[str | None] = mapped_column(Text)
    ttft_ms: Mapped[float | None] = mapped_column(Float)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DebugTrace(Base):
    """One redacted debug record (M03 D7, D11); written only while tracing is on."""

    __tablename__ = "debug_traces"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("interview_sessions.id", ondelete="CASCADE")
    )
    turn_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("turns.id"))
    report_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    llm_call_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("llm_calls.id"))
    execution_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    payload_bytes: Mapped[int] = mapped_column(Integer)
    truncated: Mapped[bool] = mapped_column(Boolean, server_default="false")
    redaction_version: Mapped[str] = mapped_column(Text)


class ToolExecution(Base):
    """One requested tool call (M05 D11; REA-85), rejected and ignored ones included.

    Written in its own transaction right after the call is handled, so the rows
    of a failed or cancelled turn attempt stay. ``duration_ms`` is ``None`` when
    the tool did not run; ``result_meta`` is a ``ToolResultMeta``.
    """

    __tablename__ = "tool_executions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("interview_sessions.id", ondelete="CASCADE")
    )
    turn_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("turns.id", ondelete="CASCADE"))
    turn_attempt: Mapped[int] = mapped_column(Integer)
    llm_call_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("llm_calls.id"))
    iteration: Mapped[int] = mapped_column(Integer)
    sequence: Mapped[int] = mapped_column(Integer)
    tool_name: Mapped[str] = mapped_column(Text)
    provider_tool_call_id: Mapped[str] = mapped_column(Text)
    phase: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    result_meta: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
