"""phase_transitions: the active time of the phase that ended (REA-144)

Revision ID: 0010_phase_active_time
Revises: 0009_reports
Create Date: 2026-12-13 12:00:00

``interview_sessions.phase_active_ms`` holds the current phase only and is reset
on every phase change, so a finished session kept no per-phase time. The new
nullable ``phase_transitions.active_ms`` keeps the ended phase's active time
(paused time excluded), written by the turn commit and the early finish just
before the reset. Rows written before this revision stay ``NULL`` ("unknown");
there is no backfill. ``ck_phase_transitions_active_ms`` refuses negative values.

M07 Technical Decisions A4 and A13: ``0010``, ``down_revision = "0009_reports"``.

Downgrade drops the column and its values; the rows stay.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0010_phase_active_time"
down_revision: str | Sequence[str] | None = "0009_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECK = "ck_phase_transitions_active_ms"


def upgrade() -> None:
    op.add_column("phase_transitions", sa.Column("active_ms", sa.BigInteger(), nullable=True))
    op.create_check_constraint(CHECK, "phase_transitions", "active_ms >= 0")


def downgrade() -> None:
    op.drop_constraint(CHECK, "phase_transitions", type_="check")
    op.drop_column("phase_transitions", "active_ms")
