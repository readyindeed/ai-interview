"""canvas: drafts, immutable revisions, turns.canvas_revision_id (M04 D7)

Revision ID: 0006_canvas
Revises: 0005_context
Create Date: 2026-12-06 12:00:00

* ``canvas_drafts``: the candidate's mutable working copy, one row per session.
  ``version`` is its own optimistic lock (not the session's ``state_version``).
  No row means an empty graph at version 0; the first save or freeze inserts it.
* ``canvas_revisions``: frozen snapshots, numbered per session. A ``BEFORE
  UPDATE`` trigger refuses every update, so a row never changes after insert.
  ``UNIQUE(session_id, revision_no)`` is the only extra index: its btree also
  serves "latest revision" lookups scanned backwards (REA-33, approved instead
  of a separate ``(session_id, revision_no DESC)`` index).
* ``turns.canvas_revision_id``: the revision a turn saw. Null for turns created
  before M04. ``ON DELETE RESTRICT``: a revision a turn references is never
  deleted on its own.

Deleting a session removes its draft (``ON DELETE CASCADE``). Revisions keep a
plain reference, as turns do. Downgrade drops the column, the trigger, its
function and both tables, with their data.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0006_canvas"
down_revision: str | Sequence[str] | None = "0005_context"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out here, not imported: a migration must not change when app code does.
REVISION_REASONS = ("turn_submission", "report_request")
SHA256 = "'^[0-9a-f]{64}$'"

IMMUTABLE_FUNCTION = """
CREATE FUNCTION canvas_revisions_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'canvas_revisions rows are immutable';
END;
$$
"""
IMMUTABLE_TRIGGER = """
CREATE TRIGGER trg_canvas_revisions_immutable
BEFORE UPDATE ON canvas_revisions
FOR EACH ROW EXECUTE FUNCTION canvas_revisions_immutable()
"""


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _created_at(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def upgrade() -> None:
    # --- canvas_drafts ------------------------------------------------------------------
    op.create_table(
        "canvas_drafts",
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "interview_sessions.id", name="fk_canvas_drafts_session", ondelete="CASCADE"
            ),
            primary_key=True,
        ),
        sa.Column("version", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        # ``SemanticGraphV1`` and ``CanvasLayoutV1`` (app.canvas.schemas).
        sa.Column("semantic_graph", postgresql.JSONB(), nullable=False),
        sa.Column("layout", postgresql.JSONB(), nullable=False),
        _created_at("updated_at"),
        sa.CheckConstraint("version >= 0", name="ck_canvas_drafts_version"),
    )

    # --- canvas_revisions ---------------------------------------------------------------
    op.create_table(
        "canvas_revisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("interview_sessions.id", name="fk_canvas_revisions_session"),
            nullable=False,
        ),
        sa.Column("revision_no", sa.Integer(), nullable=False),
        sa.Column("source_draft_version", sa.BigInteger(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.CHAR(64), nullable=False),
        sa.Column("semantic_graph", postgresql.JSONB(), nullable=False),
        sa.Column("layout", postgresql.JSONB(), nullable=False),
        sa.Column("node_count", sa.Integer(), nullable=False),
        sa.Column("edge_count", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        _created_at("created_at"),
        sa.CheckConstraint(_in("reason", REVISION_REASONS), name="ck_canvas_revisions_reason"),
        sa.CheckConstraint(f"content_hash ~ {SHA256}", name="ck_canvas_revisions_content_hash"),
        sa.CheckConstraint("revision_no >= 1", name="ck_canvas_revisions_revision_no"),
        sa.CheckConstraint(
            "source_draft_version >= 0 AND node_count >= 0 AND edge_count >= 0",
            name="ck_canvas_revisions_counters",
        ),
        sa.UniqueConstraint(
            "session_id", "revision_no", name="uq_canvas_revisions_session_revision_no"
        ),
    )
    op.execute(IMMUTABLE_FUNCTION)
    op.execute(IMMUTABLE_TRIGGER)

    # --- turns --------------------------------------------------------------------------
    op.add_column(
        "turns",
        sa.Column(
            "canvas_revision_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "canvas_revisions.id", name="fk_turns_canvas_revision", ondelete="RESTRICT"
            ),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_constraint("fk_turns_canvas_revision", "turns", type_="foreignkey")
    op.drop_column("turns", "canvas_revision_id")
    op.execute("DROP TRIGGER trg_canvas_revisions_immutable ON canvas_revisions")
    op.execute("DROP FUNCTION canvas_revisions_immutable()")
    op.drop_table("canvas_revisions")
    op.drop_table("canvas_drafts")
