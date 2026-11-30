"""llm_calls: one row per provider attempt (M01 D5, REA-74)

Revision ID: 0003_llm_calls
Revises: 0002_interview_core
Create Date: 2026-11-30 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0003_llm_calls"
down_revision: str | Sequence[str] | None = "0002_interview_core"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _nullable(name: str, type_: sa.types.TypeEngine[object]) -> sa.Column[object]:
    return sa.Column(name, type_, nullable=True)


def upgrade() -> None:
    op.create_table(
        "llm_calls",
        # Identity. A call outside a session (an eval run, for example) has no
        # session or turn; when it has one, the foreign key keeps it real.
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("interview_sessions.id", name="fk_llm_calls_session"),
            nullable=True,
        ),
        sa.Column(
            "turn_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("turns.id", name="fk_llm_calls_turn"),
            nullable=True,
        ),
        _nullable("parent_execution_id", postgresql.UUID(as_uuid=True)),
        _nullable("request_id", sa.Text()),
        sa.Column("task", sa.Text(), nullable=False),
        sa.Column("profile", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("adapter", sa.Text(), nullable=False),
        sa.Column("model_requested", sa.Text(), nullable=False),
        _nullable("model_reported", sa.Text()),
        sa.Column("prompt_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        # Non-sensitive call parameters only: never messages, prompt text or keys.
        sa.Column("params", postgresql.JSONB(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        # Outcome.
        sa.Column("status", sa.Text(), nullable=False),
        _nullable("error_code", sa.Text()),
        # Usage as the provider reported it. NULL is unknown, never 0 (D13).
        _nullable("input_tokens", sa.Integer()),
        _nullable("output_tokens", sa.Integer()),
        _nullable("cached_input_tokens", sa.Integer()),
        _nullable("reasoning_tokens", sa.Integer()),
        _nullable("total_tokens", sa.Integer()),
        # Cost: NULL when the model is unpriced or the usage is incomplete.
        _nullable("estimated_cost_usd", sa.Numeric(12, 6)),
        _nullable("pricing_source", sa.Text()),
        # Timing.
        _nullable("ttft_ms", sa.Float()),
        _nullable("latency_ms", sa.Float()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('succeeded', 'failed', 'cancelled')", name="ck_llm_calls_status"
        ),
        sa.CheckConstraint("adapter IN ('litellm', 'fake')", name="ck_llm_calls_adapter"),
        sa.CheckConstraint("attempt >= 1", name="ck_llm_calls_attempt"),
    )
    op.create_index("ix_llm_calls_session_id", "llm_calls", ["session_id"])
    op.create_index("ix_llm_calls_turn_id", "llm_calls", ["turn_id"])


def downgrade() -> None:
    op.drop_index("ix_llm_calls_turn_id", table_name="llm_calls")
    op.drop_index("ix_llm_calls_session_id", table_name="llm_calls")
    op.drop_table("llm_calls")
