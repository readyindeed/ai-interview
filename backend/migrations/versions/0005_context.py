"""context: phase summaries, debug traces, llm_calls context telemetry (M03 D7)

Revision ID: 0005_context
Revises: 0004_interview_state
Create Date: 2026-12-04 12:00:00

* ``phase_summaries``: one derived summary per completed phase of a session
  (M03-T02 writes it). The original transcript in ``messages`` is never
  changed; the summary names the first and last message it was made from and
  the digest of that input.
* ``debug_traces``: opt-in, redacted debug records (M03-T05 writes them),
  deletable without touching domain data.
* ``llm_calls.prompt_sha256`` (the digest of the template a call used, D2) and
  ``llm_calls.context_meta`` (how its context was built, D13). Both are null on
  rows written before this revision; old rows keep their prompt version format.

Deleting a session removes its summaries and traces (``ON DELETE CASCADE``, D7).
The other foreign keys follow ``0003`` and ``0004``: plain references.
Downgrade drops both tables and both columns, with their data.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0005_context"
down_revision: str | Sequence[str] | None = "0004_interview_state"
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
TRACE_KINDS = (
    "prompt_rendered",
    "llm_request",
    "llm_response",
    "context_assembly",
    "validation_failure",
)
SHA256 = "'^[0-9a-f]{64}$'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _session_fk(table: str) -> sa.Column[object]:
    return sa.Column(
        "session_id",
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey("interview_sessions.id", name=f"fk_{table}_session", ondelete="CASCADE"),
        nullable=False,
    )


def upgrade() -> None:
    # --- phase_summaries ----------------------------------------------------------------
    op.create_table(
        "phase_summaries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        _session_fk("phase_summaries"),
        sa.Column("phase", sa.Text(), nullable=False),
        # The summarized input: its first and last message and its digest.
        sa.Column("source_first_message_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_last_message_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_transcript_sha256", sa.Text(), nullable=False),
        # ``PhaseSummaryContent`` (app.context.summaries), schema_version inside.
        sa.Column("content", postgresql.JSONB(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        # Null when the call's row could not be recorded (the recorder is best effort).
        sa.Column(
            "llm_call_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("llm_calls.id", name="fk_phase_summaries_llm_call"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(_in("phase", INTERVIEW_PHASES), name="ck_phase_summaries_phase"),
        sa.CheckConstraint(
            f"source_transcript_sha256 ~ {SHA256}", name="ck_phase_summaries_source_sha256"
        ),
        # D5: one summary per phase; a repeated insert is a no-op for the writer.
        sa.UniqueConstraint("session_id", "phase", name="uq_phase_summaries_session_phase"),
    )

    # --- debug_traces -------------------------------------------------------------------
    op.create_table(
        "debug_traces",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        _session_fk("debug_traces"),
        sa.Column(
            "turn_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("turns.id", name="fk_debug_traces_turn"),
            nullable=True,
        ),
        # A plain uuid until M06 creates report jobs.
        sa.Column("report_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "llm_call_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("llm_calls.id", name="fk_debug_traces_llm_call"),
            nullable=True,
        ),
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        # Redacted before it is written (M03-T05); at most 256 KiB, else truncated.
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("payload_bytes", sa.Integer(), nullable=False),
        sa.Column("truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("redaction_version", sa.Text(), nullable=False),
        sa.CheckConstraint(_in("kind", TRACE_KINDS), name="ck_debug_traces_kind"),
        sa.CheckConstraint("payload_bytes >= 0", name="ck_debug_traces_payload_bytes"),
    )
    op.create_index("ix_debug_traces_session_created", "debug_traces", ["session_id", "created_at"])

    # --- llm_calls ----------------------------------------------------------------------
    op.add_column("llm_calls", sa.Column("context_meta", postgresql.JSONB(), nullable=True))
    op.add_column("llm_calls", sa.Column("prompt_sha256", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_llm_calls_prompt_sha256", "llm_calls", f"prompt_sha256 ~ {SHA256}"
    )


def downgrade() -> None:
    op.drop_constraint("ck_llm_calls_prompt_sha256", "llm_calls", type_="check")
    op.drop_column("llm_calls", "prompt_sha256")
    op.drop_column("llm_calls", "context_meta")
    op.drop_index("ix_debug_traces_session_created", table_name="debug_traces")
    op.drop_table("debug_traces")
    op.drop_table("phase_summaries")
