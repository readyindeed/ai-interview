"""interview state: phases, lifecycle, domain state, phase transitions (M02 D6)

Revision ID: 0004_interview_state
Revises: 0003_llm_calls
Create Date: 2026-12-01 12:00:00

Existing M01 sessions get ``current_phase = problem_introduction``,
``phase_turn_count = 0``, an empty ``state.v1`` domain state, and their clock
starts at upgrade time. ``state_version`` and the one-running-turn index from
``0002_interview_core`` are reused, not redefined (D7).

Downgrade restores M01's ``status IN ('active')`` CHECK. It fails, and changes
nothing, while a session is ``paused`` or ``completed``: there is no M01 value
those sessions could be turned into without losing what happened.
"""

from collections.abc import Sequence
from itertools import pairwise

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0004_interview_state"
down_revision: str | Sequence[str] | None = "0003_llm_calls"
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
ALL_PHASES = (*INTERVIEW_PHASES, "completed")
EMPTY_DOMAIN_STATE = '{"schema_version": "state.v1", "coverage": {}, "hints_used": {}}'


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _legal_steps() -> str:
    """The ``NEXT_PHASE`` pairs (D1)."""
    return " OR ".join(
        f"(from_phase = '{a}' AND to_phase = '{b}')" for a, b in pairwise(ALL_PHASES)
    )


def upgrade() -> None:
    # --- interview_sessions -----------------------------------------------------------
    op.add_column(
        "interview_sessions",
        sa.Column(
            "current_phase", sa.Text(), nullable=False, server_default="problem_introduction"
        ),
    )
    op.add_column(
        "interview_sessions",
        sa.Column(
            "phase_started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.add_column(
        "interview_sessions",
        sa.Column("phase_turn_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "interview_sessions",
        sa.Column("phase_active_ms", sa.BigInteger(), nullable=False, server_default="0"),
    )
    # Set while the session is active: the start of the running interval (D5).
    op.add_column(
        "interview_sessions",
        sa.Column(
            "active_since", sa.DateTime(timezone=True), nullable=True, server_default=sa.func.now()
        ),
    )
    op.add_column("interview_sessions", sa.Column("completion_kind", sa.Text(), nullable=True))
    op.add_column(
        "interview_sessions", sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "interview_sessions",
        sa.Column(
            "domain_state",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text(f"'{EMPTY_DOMAIN_STATE}'::jsonb"),
        ),
    )

    op.drop_constraint("ck_sessions_status", "interview_sessions", type_="check")
    op.create_check_constraint(
        "ck_sessions_status", "interview_sessions", "status IN ('active', 'paused', 'completed')"
    )
    op.create_check_constraint(
        "ck_sessions_current_phase", "interview_sessions", _in("current_phase", ALL_PHASES)
    )
    op.create_check_constraint(
        "ck_sessions_completion_kind",
        "interview_sessions",
        "completion_kind IN ('full', 'early_finish')",
    )
    op.create_check_constraint(
        "ck_sessions_phase_counters",
        "interview_sessions",
        "phase_turn_count >= 0 AND phase_active_ms >= 0",
    )
    # D2: the lifecycle and the phase agree. Completed sessions, and only they,
    # are in the `completed` phase with a completion kind and time; the clock
    # runs (`active_since` set) exactly while the session is active.
    op.create_check_constraint(
        "ck_sessions_lifecycle",
        "interview_sessions",
        "(status = 'completed') = (current_phase = 'completed')"
        " AND (status = 'completed') = (completion_kind IS NOT NULL)"
        " AND (status = 'completed') = (completed_at IS NOT NULL)"
        " AND (status = 'active') = (active_since IS NOT NULL)",
    )

    # --- phase_transitions ------------------------------------------------------------
    op.create_table(
        "phase_transitions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("interview_sessions.id", name="fk_phase_transitions_session"),
            nullable=False,
        ),
        # Null for an early finish, which no turn causes.
        sa.Column(
            "turn_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("turns.id", name="fk_phase_transitions_turn"),
            nullable=True,
        ),
        sa.Column("from_phase", sa.Text(), nullable=False),
        sa.Column("to_phase", sa.Text(), nullable=False),
        sa.Column("exit_reason", sa.Text(), nullable=False),
        sa.Column("unmet_item_ids", postgresql.JSONB(), nullable=False),
        sa.Column("coverage_snapshot", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "exit_reason IN ('coverage_met', 'candidate_request', 'turn_limit', 'early_finish')",
            name="ck_phase_transitions_exit_reason",
        ),
        # D1: one step along NEXT_PHASE, or an early finish (the lifecycle
        # service's one exception, never caused by a turn).
        sa.CheckConstraint(
            f"(exit_reason <> 'early_finish' AND ({_legal_steps()}))"
            f" OR (exit_reason = 'early_finish' AND to_phase = 'completed' AND turn_id IS NULL"
            f" AND {_in('from_phase', INTERVIEW_PHASES)})",
            name="ck_phase_transitions_step",
        ),
        # A phase is left at most once per session.
        sa.UniqueConstraint("session_id", "from_phase", name="uq_phase_transitions_from_phase"),
    )

    # --- turns --------------------------------------------------------------------------
    # Null for M01 turns; the M02 turn start records it (T04).
    op.add_column("turns", sa.Column("phase_at_start", sa.Text(), nullable=True))
    # Decision, approved action and guard adjustments (D6); null until a
    # decision-first turn completes.
    op.add_column("turns", sa.Column("decision", postgresql.JSONB(), nullable=True))
    op.add_column("turns", sa.Column("decision_schema_version", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_turns_phase_at_start", "turns", _in("phase_at_start", INTERVIEW_PHASES)
    )


def downgrade() -> None:
    op.drop_constraint("ck_turns_phase_at_start", "turns", type_="check")
    op.drop_column("turns", "decision_schema_version")
    op.drop_column("turns", "decision")
    op.drop_column("turns", "phase_at_start")

    op.drop_table("phase_transitions")

    for name in (
        "ck_sessions_lifecycle",
        "ck_sessions_phase_counters",
        "ck_sessions_completion_kind",
        "ck_sessions_current_phase",
        "ck_sessions_status",
    ):
        op.drop_constraint(name, "interview_sessions", type_="check")
    op.create_check_constraint("ck_sessions_status", "interview_sessions", "status IN ('active')")
    for column in (
        "domain_state",
        "completed_at",
        "completion_kind",
        "active_since",
        "phase_active_ms",
        "phase_turn_count",
        "phase_started_at",
        "current_phase",
    ):
        op.drop_column("interview_sessions", column)
