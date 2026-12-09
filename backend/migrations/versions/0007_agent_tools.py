"""agent tools: session_constraints, tool_executions (M05 D11)

Revision ID: 0007_agent_tools
Revises: 0006_canvas
Create Date: 2026-12-09 12:00:00

* ``session_constraints``: the scenario constraints active in a session, one row
  per constraint. A row is inserted only by a successful turn's commit, in the
  same transaction as its assistant message (M05 D10). ``UNIQUE(session_id,
  constraint_id)`` is the database's guard against a second activation; a
  violation fails the turn with ``state_conflict``. A constraint is never
  deactivated in V1.
* ``tool_executions``: one metadata row per requested tool call, rejected ones
  included, each written in its own transaction (T08, REA-85). No arguments
  and no results: those go only to ``debug_traces``.

Checks besides D11 (approved 2026-12-09, REA-63): the constraint id pattern,
the phase names, the tool ``status`` list, ``iteration`` 1-4, ``sequence``,
``turn_attempt`` and ``duration_ms`` bounds and ``tool_name`` at most 64
characters. Indexes: the primary keys and the unique constraint only.

Downgrade drops both tables with their data.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0007_agent_tools"
down_revision: str | Sequence[str] | None = "0006_canvas"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out here, not imported: a migration must not change when app code does.
PHASES = (
    "problem_introduction",
    "requirements_clarification",
    "capacity_estimation",
    "high_level_design",
    "deep_dive",
    "tradeoffs_wrapup",
)
# ``succeeded`` and the M05 D6 ``ToolErrorCode`` values.
TOOL_STATUSES = (
    "succeeded",
    "unknown_tool",
    "tool_not_allowed_in_phase",
    "invalid_arguments",
    "tool_timeout",
    "tool_failed",
    "tool_budget_exhausted",
    "duplicate_tool_call",
    "unknown_constraint",
    "duplicate_constraint",
    "constraint_limit_reached",
)
CONSTRAINT_ID = "'^[a-z0-9_-]{1,64}$'"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _created_at() -> sa.Column[object]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _session_fk(table: str) -> sa.Column[object]:
    return sa.Column(
        "session_id",
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey("interview_sessions.id", name=f"fk_{table}_session", ondelete="CASCADE"),
        nullable=False,
    )


def upgrade() -> None:
    # --- session_constraints ------------------------------------------------------------
    op.create_table(
        "session_constraints",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        _session_fk("session_constraints"),
        sa.Column("constraint_id", sa.Text(), nullable=False),
        sa.Column(
            "activated_turn_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("turns.id", name="fk_session_constraints_turn"),
            nullable=False,
        ),
        # Always deep_dive in V1: add_constraint is allowed there only.
        sa.Column("phase", sa.Text(), nullable=False),
        _created_at(),
        sa.CheckConstraint(
            f"constraint_id ~ {CONSTRAINT_ID}", name="ck_session_constraints_constraint_id"
        ),
        sa.CheckConstraint(_in("phase", PHASES), name="ck_session_constraints_phase"),
        sa.UniqueConstraint(
            "session_id", "constraint_id", name="uq_session_constraints_session_constraint"
        ),
    )

    # --- tool_executions ----------------------------------------------------------------
    op.create_table(
        "tool_executions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        _session_fk("tool_executions"),
        sa.Column(
            "turn_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("turns.id", name="fk_tool_executions_turn", ondelete="CASCADE"),
            nullable=False,
        ),
        # ``turns.attempt_count`` when the call was handled.
        sa.Column("turn_attempt", sa.Integer(), nullable=False),
        # The decision call that requested the tool.
        sa.Column(
            "llm_call_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("llm_calls.id", name="fk_tool_executions_llm_call"),
            nullable=False,
        ),
        # 1-3 for tool iterations; 4 only for calls the finalization ignored (D13).
        sa.Column("iteration", sa.Integer(), nullable=False),
        # Order within the turn attempt.
        sa.Column("sequence", sa.Integer(), nullable=False),
        # Unknown names are truncated to 64 characters before the insert.
        sa.Column("tool_name", sa.Text(), nullable=False),
        sa.Column("provider_tool_call_id", sa.Text(), nullable=False),
        sa.Column("phase", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        # Null when the tool was not executed.
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        # Counts, result_bytes, truncated and schema_version; never values (T08).
        sa.Column("result_meta", postgresql.JSONB(), nullable=False),
        _created_at(),
        sa.CheckConstraint(_in("status", TOOL_STATUSES), name="ck_tool_executions_status"),
        sa.CheckConstraint(_in("phase", PHASES), name="ck_tool_executions_phase"),
        sa.CheckConstraint("iteration BETWEEN 1 AND 4", name="ck_tool_executions_iteration"),
        sa.CheckConstraint(
            "sequence >= 1 AND turn_attempt >= 1", name="ck_tool_executions_counters"
        ),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0", name="ck_tool_executions_duration_ms"
        ),
        sa.CheckConstraint("char_length(tool_name) <= 64", name="ck_tool_executions_tool_name"),
    )


def downgrade() -> None:
    op.drop_table("tool_executions")
    op.drop_table("session_constraints")
