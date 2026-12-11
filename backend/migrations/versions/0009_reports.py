"""reports: report jobs, reports and criterion results (M06 D6, D7, A1)

Revision ID: 0009_reports
Revises: 0008_tool_execution_trace
Create Date: 2026-12-11 12:00:00

* ``report_jobs``: one requested report, its frozen evidence and its state. The
  partial unique index ``uq_report_jobs_open`` allows one open job per session;
  only ``completed`` is not open.
* ``feedback_reports``: the finished report, at most one per session.
* ``criterion_results``: one row per rubric criterion of a report.
* ``llm_calls.report_job_id`` and a foreign key on ``debug_traces.report_job_id``,
  which has been a plain uuid since ``0005_context``.

Deleting a session removes its jobs, its report and the traces of those jobs
(``ON DELETE CASCADE``). ``llm_calls`` keeps plain references, as it does for
sessions and turns.

Downgrade drops the three tables and the column with their data. It also clears
``debug_traces.report_job_id``: an id without its job would stop a later upgrade.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0009_reports"
down_revision: str | Sequence[str] | None = "0008_tool_execution_trace"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out here, not imported: a migration must not change when app code does.
INTERVIEW_PHASES = (
    "problem_introduction",
    "requirements_clarification",
    "capacity_estimation",
    "high_level_design",
    "deep_dive",
    "tradeoffs_wrapup",
)
JOB_STATUSES = ("pending", "running", "completed", "failed", "interrupted")
OPEN_STATUSES = ("pending", "running", "interrupted", "failed")
STRATEGIES = ("parallel", "single_pass")
CRITERION_STATUSES = ("scored", "not_addressed", "insufficient_evidence")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _id() -> sa.Column[object]:
    return sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True)


def _text(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.Text(), nullable=False)


def _jsonb(name: str) -> sa.Column[object]:
    return sa.Column(name, postgresql.JSONB(), nullable=False)


def _created_at() -> sa.Column[object]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _fk(name: str, target: str, constraint: str, *, unique: bool = False) -> sa.Column[object]:
    """A required reference whose row goes when its target does."""
    return sa.Column(
        name,
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey(target, name=constraint, ondelete="CASCADE"),
        nullable=False,
        unique=unique,
    )


def upgrade() -> None:
    # --- report_jobs ----------------------------------------------------------------------
    op.create_table(
        "report_jobs",
        _id(),
        _fk("session_id", "interview_sessions.id", "fk_report_jobs_session"),
        _text("status"),
        _text("strategy"),
        _text("thread_id"),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        _text("provider"),
        _text("quality_model"),
        _text("workflow_version"),
        _jsonb("prompt_versions"),
        sa.Column("rubric_version", sa.Integer(), nullable=False),
        # ``EvidenceSnapshot`` (app.reports.schemas): ids and hashes, never text.
        _jsonb("evidence_snapshot"),
        _text("evidence_schema_version"),
        _jsonb("progress"),
        sa.Column("error_code", sa.Text(), nullable=True),
        # Fixed, safe text only.
        sa.Column("error_message", sa.Text(), nullable=True),
        _created_at(),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("interrupted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(_in("status", JOB_STATUSES), name="ck_report_jobs_status"),
        sa.CheckConstraint(_in("strategy", STRATEGIES), name="ck_report_jobs_strategy"),
        sa.CheckConstraint("attempt >= 1", name="ck_report_jobs_attempt"),
    )
    op.create_index(
        "uq_report_jobs_open",
        "report_jobs",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text(_in("status", OPEN_STATUSES)),
    )

    # --- feedback_reports -----------------------------------------------------------------
    op.create_table(
        "feedback_reports",
        _id(),
        _fk("job_id", "report_jobs.id", "fk_feedback_reports_job", unique=True),
        _fk("session_id", "interview_sessions.id", "fk_feedback_reports_session", unique=True),
        # NULL with a reason when too little of the rubric could be judged (D4).
        sa.Column("overall_score", sa.Numeric(5, 2), nullable=True),
        sa.Column("overall_reason", sa.Text(), nullable=True),
        sa.Column("evaluated_weight_ratio", sa.Numeric(5, 4), nullable=False),
        _jsonb("phase_scores"),
        _jsonb("synthesis"),
        _jsonb("coverage"),
        _text("schema_version"),
        _text("app_version"),
        _created_at(),
        sa.CheckConstraint(
            "overall_score BETWEEN 0 AND 100", name="ck_feedback_reports_overall_score"
        ),
        sa.CheckConstraint(
            "overall_reason = 'insufficient_evidence'", name="ck_feedback_reports_overall_reason"
        ),
        sa.CheckConstraint(
            "(overall_score IS NULL) = (overall_reason IS NOT NULL)",
            name="ck_feedback_reports_score_or_reason",
        ),
        sa.CheckConstraint(
            "evaluated_weight_ratio BETWEEN 0 AND 1", name="ck_feedback_reports_weight_ratio"
        ),
    )

    # --- criterion_results ----------------------------------------------------------------
    op.create_table(
        "criterion_results",
        _id(),
        _fk("report_id", "feedback_reports.id", "fk_criterion_results_report"),
        _text("criterion_id"),
        _text("phase"),
        _text("status"),
        sa.Column("score", sa.SmallInteger(), nullable=True),
        sa.Column("weight", sa.Integer(), nullable=False),
        _text("rationale"),
        _jsonb("evidence_refs"),
        # Null when the call's row could not be recorded (the recorder is best effort).
        sa.Column(
            "llm_call_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("llm_calls.id", name="fk_criterion_results_llm_call"),
            nullable=True,
        ),
        sa.CheckConstraint(_in("phase", INTERVIEW_PHASES), name="ck_criterion_results_phase"),
        sa.CheckConstraint(_in("status", CRITERION_STATUSES), name="ck_criterion_results_status"),
        sa.CheckConstraint("score BETWEEN 0 AND 4", name="ck_criterion_results_score"),
        sa.CheckConstraint(
            "(status = 'scored') = (score IS NOT NULL)", name="ck_criterion_results_status_score"
        ),
        sa.CheckConstraint("weight BETWEEN 1 AND 5", name="ck_criterion_results_weight"),
        sa.UniqueConstraint(
            "report_id", "criterion_id", name="uq_criterion_results_report_criterion"
        ),
    )

    # --- llm_calls, debug_traces ----------------------------------------------------------
    op.add_column(
        "llm_calls",
        sa.Column(
            "report_job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("report_jobs.id", name="fk_llm_calls_report_job"),
            nullable=True,
        ),
    )
    op.create_foreign_key(
        "fk_debug_traces_report_job",
        "debug_traces",
        "report_jobs",
        ["report_job_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint("fk_debug_traces_report_job", "debug_traces", type_="foreignkey")
    op.execute("UPDATE debug_traces SET report_job_id = NULL WHERE report_job_id IS NOT NULL")
    op.drop_column("llm_calls", "report_job_id")
    op.drop_table("criterion_results")
    op.drop_table("feedback_reports")
    op.drop_table("report_jobs")
