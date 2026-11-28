"""baseline

Empty on purpose: it marks the starting point of the schema. Domain tables
arrive with later revisions.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-11-28 13:44:54.447415

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "0001_baseline"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """No schema changes."""


def downgrade() -> None:
    """No schema changes."""
