"""interview core: sessions, turns and messages (M01 D4)

Revision ID: 0002_interview_core
Revises: 0001_baseline
Create Date: 2026-11-29 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0002_interview_core"
down_revision: str | Sequence[str] | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamp(name: str, *, nullable: bool = False) -> sa.Column[sa.DateTime]:
    if nullable:
        return sa.Column(name, sa.DateTime(timezone=True), nullable=True)
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def upgrade() -> None:
    op.create_table(
        "interview_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("scenario_id", sa.Text(), nullable=False),
        sa.Column("scenario_version", sa.Integer(), nullable=False),
        sa.Column("scenario_content_hash", sa.Text(), nullable=False),
        sa.Column("scenario_snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("snapshot_schema_version", sa.Integer(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model_config", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="active"),
        sa.Column("app_version", sa.Text(), nullable=False),
        sa.Column("state_version", sa.Integer(), nullable=False, server_default="1"),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        # M07 widens the providers, M02 adds paused and completed.
        sa.CheckConstraint("provider IN ('openai', 'baseten')", name="ck_sessions_provider"),
        sa.CheckConstraint("status IN ('active')", name="ck_sessions_status"),
    )

    op.create_table(
        "turns",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("interview_sessions.id", name="fk_turns_session"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("client_turn_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("workflow_version", sa.Text(), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        _timestamp("finished_at", nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'failed', 'cancelled')", name="ck_turns_status"
        ),
        sa.UniqueConstraint("session_id", "client_turn_id", name="uq_turns_client_turn_id"),
        sa.UniqueConstraint("session_id", "seq", name="uq_turns_seq"),
    )
    # One active turn per session (D4). The service maps a violation to turn_in_progress.
    op.create_index(
        "uq_turns_one_running_per_session",
        "turns",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )

    op.create_table(
        "messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("interview_sessions.id", name="fk_messages_session"),
            nullable=False,
        ),
        sa.Column(
            "turn_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("turns.id", name="fk_messages_turn"),
            nullable=False,
        ),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        _timestamp("created_at"),
        sa.CheckConstraint("role IN ('candidate', 'assistant')", name="ck_messages_role"),
        sa.UniqueConstraint("turn_id", "role", name="uq_messages_turn_role"),
    )


def downgrade() -> None:
    op.drop_table("messages")
    op.drop_index("uq_turns_one_running_per_session", table_name="turns")
    op.drop_table("turns")
    op.drop_table("interview_sessions")
