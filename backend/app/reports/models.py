"""Report tables (M06 D6, ``0009_reports``; REA-37).

The migration is the source of truth for constraints and indexes; these
mappings mirror it for the ORM. JSONB columns are plain dicts here; the models
in ``app.reports.schemas`` validate them on write and read.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, SmallInteger, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.interview.models import InterviewSession
from app.persistence.base import Base

# The index that allows one open job per session (D7).
ONE_OPEN_JOB_INDEX = "uq_report_jobs_open"
# Everything but ``completed``: a failed job is resumed, not replaced.
OPEN_STATUSES = ("pending", "running", "interrupted", "failed")


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _session_id() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey(InterviewSession.id, ondelete="CASCADE"))


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class ReportJob(Base):
    __tablename__ = "report_jobs"

    id: Mapped[uuid.UUID] = _id()
    session_id: Mapped[uuid.UUID] = _session_id()
    status: Mapped[str] = mapped_column(Text)
    strategy: Mapped[str] = mapped_column(Text)
    thread_id: Mapped[str] = mapped_column(Text)
    attempt: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(Text)
    quality_model: Mapped[str] = mapped_column(Text)
    workflow_version: Mapped[str] = mapped_column(Text)
    prompt_versions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    rubric_version: Mapped[int] = mapped_column(Integer)
    # ``EvidenceSnapshot``; read it with ``evidence.load_evidence``.
    evidence_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    evidence_schema_version: Mapped[str] = mapped_column(Text)
    progress: Mapped[dict[str, Any]] = mapped_column(JSONB)  # ``JobProgress``
    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    interrupted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FeedbackReport(Base):
    __tablename__ = "feedback_reports"

    id: Mapped[uuid.UUID] = _id()
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(ReportJob.id, ondelete="CASCADE"))
    session_id: Mapped[uuid.UUID] = _session_id()
    overall_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    overall_reason: Mapped[str | None] = mapped_column(Text)
    evaluated_weight_ratio: Mapped[Decimal] = mapped_column(Numeric(5, 4))
    phase_scores: Mapped[dict[str, Any]] = mapped_column(JSONB)  # ``PhaseScores``
    synthesis: Mapped[dict[str, Any]] = mapped_column(JSONB)  # ``SynthesisOutput``
    coverage: Mapped[dict[str, Any]] = mapped_column(JSONB)  # ``ReportCoverage``
    schema_version: Mapped[str] = mapped_column(Text)
    app_version: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class CriterionResultRow(Base):
    __tablename__ = "criterion_results"

    id: Mapped[uuid.UUID] = _id()
    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(FeedbackReport.id, ondelete="CASCADE"))
    criterion_id: Mapped[str] = mapped_column(Text)
    phase: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    score: Mapped[int | None] = mapped_column(SmallInteger)
    weight: Mapped[int] = mapped_column(Integer)
    rationale: Mapped[str] = mapped_column(Text)
    evidence_refs: Mapped[list[Any]] = mapped_column(JSONB)
    # A plain column here: the foreign key to ``llm_calls`` lives in the migration.
    llm_call_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
