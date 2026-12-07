"""Canvas drafts and revisions in PostgreSQL (M04 D7; REA-33, migration ``0006_canvas``).

**Transactions belong to the caller.** Every function takes an open
``AsyncSession`` and never begins, commits or rolls back. ``freeze``
(``app.canvas.service``) runs inside a turn's or a report request's transaction.

**Draft.** One mutable row per session in ``canvas_drafts``. ``version`` is the
draft's own optimistic lock, separate from the session's ``state_version``.
No row means an empty graph at version 0: ``get_draft`` returns that without
writing (M00 D6, no state-changing GET), and ``ensure_draft`` inserts the row
only for a save or a freeze.

``compare_and_set_draft`` is one ``UPDATE ... WHERE version = :expected``. Two
writers with the same expected version cannot both win: PostgreSQL makes the
second ``UPDATE`` wait for the first one's row lock and then re-checks its
``WHERE`` against the committed row, which no longer matches. The loser gets a
``StaleCanvasWrite`` value with the current version (the API turns it into a
412, D8). Alternatives not taken: ``SELECT ... FOR UPDATE`` and then compare in
Python (two round trips, same result) or a serializable transaction (retries
for the caller).

**Revisions.** ``canvas_revisions`` rows are immutable: a database trigger
refuses every ``UPDATE``. Readers filter by session, so another session's
revision is "not found", never an error that confirms it exists.

**Turns and sessions.** ``turns`` and ``interview_sessions`` belong to
``app.interview``, which this package never imports (D2). ``turn_revision``
and the session reads below use small Core ``table()``s of their own with
only the columns they need, not the ORM mappings.

**Validation.** JSONB goes through ``validate_canvas`` on every write and every
read, so the layout-keys-are-graph-IDs rule is checked too, not only each model
on its own. A stored value that fails raises ``StoredCanvasError``: a server
fault, never silently replaced by an empty graph. Its message names the table
only; candidate text never reaches it.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import (
    CHAR,
    BigInteger,
    DateTime,
    Integer,
    Select,
    Text,
    column,
    func,
    select,
    table,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.canvas.schemas import (
    SCHEMA_VERSION,
    CanvasLayoutV1,
    CanvasValidationError,
    SemanticGraphV1,
    content_hash,
    validate_canvas,
)
from app.persistence.base import Base

RevisionReason = Literal["turn_submission", "report_request"]
# Stored text -> the typed value (the ``ck_canvas_revisions_reason`` CHECK allows only these).
_REASONS: dict[str, RevisionReason] = {
    "turn_submission": "turn_submission",
    "report_request": "report_request",
}

EMPTY_GRAPH = SemanticGraphV1(schema_version=1, nodes=(), edges=())
EMPTY_LAYOUT = CanvasLayoutV1(nodes={}, edges={})


# --- tables (mirror ``0006_canvas``; the migration owns the constraints) -------------------
#
# The session columns carry no ``ForeignKey`` here: the ORM would have to resolve
# ``interview_sessions`` in the metadata, and ``app.canvas`` never imports
# ``app.interview`` (D2). The foreign keys exist in the database all the same.


class CanvasDraftRow(Base):
    __tablename__ = "canvas_drafts"

    session_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger, server_default="0")
    schema_version: Mapped[int] = mapped_column(Integer)
    semantic_graph: Mapped[dict[str, Any]] = mapped_column(JSONB)
    layout: Mapped[dict[str, Any]] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CanvasRevisionRow(Base):
    __tablename__ = "canvas_revisions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    session_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    revision_no: Mapped[int] = mapped_column(Integer)
    source_draft_version: Mapped[int] = mapped_column(BigInteger)
    schema_version: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(CHAR(64))
    semantic_graph: Mapped[dict[str, Any]] = mapped_column(JSONB)
    layout: Mapped[dict[str, Any]] = mapped_column(JSONB)
    node_count: Mapped[int] = mapped_column(Integer)
    edge_count: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# Only the columns ``turn_revision`` reads; the interview module owns the table.
_TURNS = table(
    "turns",
    column("id", UUID(as_uuid=True)),
    column("canvas_revision_id", UUID(as_uuid=True)),
)


# Only the columns a canvas save and read need (REA-41).
_SESSIONS = table(
    "interview_sessions",
    column("id", UUID(as_uuid=True)),
    column("status", Text),
)


# --- results and errors ---------------------------------------------------------------------


@dataclass(frozen=True)
class CanvasDraft:
    """The working copy. ``updated_at`` is ``None`` when no row exists yet."""

    session_id: uuid.UUID
    version: int
    schema_version: int
    semantic_graph: SemanticGraphV1
    layout: CanvasLayoutV1
    updated_at: datetime | None


@dataclass(frozen=True)
class CanvasRevision:
    id: uuid.UUID
    session_id: uuid.UUID
    revision_no: int
    source_draft_version: int
    schema_version: int
    content_hash: str
    semantic_graph: SemanticGraphV1
    layout: CanvasLayoutV1
    node_count: int
    edge_count: int
    reason: RevisionReason
    created_at: datetime


@dataclass(frozen=True)
class StaleCanvasWrite:
    """A compare-and-set lost: the draft is at ``current_version``, not the expected one."""

    current_version: int


class StoredCanvasError(ValueError):
    """A stored draft or revision failed validation on read. Not a client error."""


class CanvasDraftMissing(LookupError):
    """The draft row does not exist. Callers run ``ensure_draft`` first, so this
    is a programming error, not a client one."""


# --- helpers -------------------------------------------------------------------------------


def revision_content_hash(semantic_graph: SemanticGraphV1, layout: CanvasLayoutV1) -> str:
    """The D7 ``content_hash`` of a validated canvas (the dedup key of ``freeze``)."""
    return content_hash(
        SCHEMA_VERSION, semantic_graph.model_dump(mode="json"), layout.model_dump(mode="json")
    )


def _checked(
    semantic_graph: SemanticGraphV1, layout: CanvasLayoutV1
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The JSONB to write, after validating graph and layout together.

    Raises ``CanvasValidationError`` (a client error the API reports as 422).
    """
    graph, canvas_layout = validate_canvas(
        semantic_graph.model_dump(mode="json"), layout.model_dump(mode="json")
    )
    return graph.model_dump(mode="json"), canvas_layout.model_dump(mode="json")


def _loaded(
    table: str, schema_version: int, semantic_graph: object, layout: object
) -> tuple[SemanticGraphV1, CanvasLayoutV1]:
    """Validates a stored canvas, or raises ``StoredCanvasError`` naming only the table."""
    if schema_version != SCHEMA_VERSION:
        raise StoredCanvasError(f"{table}.schema_version is not supported")
    try:
        return validate_canvas(semantic_graph, layout)
    except CanvasValidationError:
        raise StoredCanvasError(f"{table} failed validation") from None


def _draft(row: CanvasDraftRow) -> CanvasDraft:
    graph, layout = _loaded("canvas_drafts", row.schema_version, row.semantic_graph, row.layout)
    return CanvasDraft(
        session_id=row.session_id,
        version=row.version,
        schema_version=row.schema_version,
        semantic_graph=graph,
        layout=layout,
        updated_at=row.updated_at,
    )


def _revision(row: CanvasRevisionRow) -> CanvasRevision:
    graph, layout = _loaded("canvas_revisions", row.schema_version, row.semantic_graph, row.layout)
    reason = _REASONS.get(row.reason)
    if reason is None:
        raise StoredCanvasError("canvas_revisions.reason is not supported")
    return CanvasRevision(
        id=row.id,
        session_id=row.session_id,
        revision_no=row.revision_no,
        source_draft_version=row.source_draft_version,
        schema_version=row.schema_version,
        content_hash=row.content_hash,
        semantic_graph=graph,
        layout=layout,
        node_count=row.node_count,
        edge_count=row.edge_count,
        reason=reason,
        created_at=row.created_at,
    )


def _draft_query(session_id: uuid.UUID) -> Select[CanvasDraftRow]:
    # ``populate_existing``: a draft read again in the same session must show the
    # row as it is now, not the copy an earlier read left in the identity map.
    return (
        select(CanvasDraftRow)
        .where(CanvasDraftRow.session_id == session_id)
        .execution_options(populate_existing=True)
    )


# --- sessions (REA-41) ----------------------------------------------------------------------


async def session_status(db: AsyncSession, session_id: uuid.UUID) -> str | None:
    """The session's status, or ``None`` for an unknown session. No lock."""
    return (
        await db.execute(select(_SESSIONS.c.status).where(_SESSIONS.c.id == session_id))
    ).scalar_one_or_none()


async def lock_session_for_save(db: AsyncSession, session_id: uuid.UUID) -> str | None:
    """``SELECT status ... FOR SHARE`` on the session row, or ``None`` for an unknown session.

    D8 lock order: a save takes the session row ``FOR SHARE``, then the draft; a
    turn start takes the session row ``FOR UPDATE``, then the draft. Saves do not
    block each other, but finish (``FOR UPDATE``) waits for a save in progress,
    and a save waits for a finish, so a save never lands after the session
    became completed.
    """
    return (
        await db.execute(
            select(_SESSIONS.c.status)
            .where(_SESSIONS.c.id == session_id)
            .with_for_update(read=True)
        )
    ).scalar_one_or_none()


# --- drafts ---------------------------------------------------------------------------------


async def get_draft(db: AsyncSession, session_id: uuid.UUID) -> CanvasDraft:
    """The draft, or an empty graph at version 0 when no row exists. Never writes."""
    row = (await db.execute(_draft_query(session_id))).scalar_one_or_none()
    if row is None:
        return CanvasDraft(
            session_id=session_id,
            version=0,
            schema_version=SCHEMA_VERSION,
            semantic_graph=EMPTY_GRAPH,
            layout=EMPTY_LAYOUT,
            updated_at=None,
        )
    return _draft(row)


async def ensure_draft(db: AsyncSession, session_id: uuid.UUID) -> None:
    """Inserts the empty version-0 draft if there is none. For saves and freezes only.

    A concurrent insert of the same row waits for the other transaction and then
    does nothing (``ON CONFLICT DO NOTHING``).
    """
    await db.execute(
        insert(CanvasDraftRow)
        .values(
            session_id=session_id,
            version=0,
            schema_version=SCHEMA_VERSION,
            semantic_graph=EMPTY_GRAPH.model_dump(mode="json"),
            layout=EMPTY_LAYOUT.model_dump(mode="json"),
        )
        .on_conflict_do_nothing(index_elements=[CanvasDraftRow.session_id])
    )


async def compare_and_set_draft(
    db: AsyncSession,
    session_id: uuid.UUID,
    expected_version: int,
    semantic_graph: SemanticGraphV1,
    layout: CanvasLayoutV1,
) -> int | StaleCanvasWrite:
    """Replaces the draft if it is still at ``expected_version``; returns the new version.

    Otherwise returns ``StaleCanvasWrite`` and changes nothing. Raises
    ``CanvasValidationError`` for an invalid canvas and ``CanvasDraftMissing``
    when the row does not exist (run ``ensure_draft`` first).
    """
    graph_json, layout_json = _checked(semantic_graph, layout)
    new_version = (
        await db.execute(
            update(CanvasDraftRow)
            .where(
                CanvasDraftRow.session_id == session_id,
                CanvasDraftRow.version == expected_version,
            )
            .values(
                version=CanvasDraftRow.version + 1,
                schema_version=SCHEMA_VERSION,
                semantic_graph=graph_json,
                layout=layout_json,
                updated_at=func.now(),
            )
            .returning(CanvasDraftRow.version)
            .execution_options(synchronize_session=False)
        )
    ).scalar_one_or_none()
    if new_version is not None:
        return new_version
    current = (
        await db.execute(
            select(CanvasDraftRow.version).where(CanvasDraftRow.session_id == session_id)
        )
    ).scalar_one_or_none()
    if current is None:
        raise CanvasDraftMissing("canvas draft row does not exist")
    return StaleCanvasWrite(current_version=current)


async def lock_draft_for_freeze(db: AsyncSession, session_id: uuid.UUID) -> CanvasDraft:
    """``SELECT ... FOR UPDATE`` on the draft row: saves wait until the caller's
    transaction ends. Raises ``CanvasDraftMissing`` without a row."""
    row = (await db.execute(_draft_query(session_id).with_for_update())).scalar_one_or_none()
    if row is None:
        raise CanvasDraftMissing("canvas draft row does not exist")
    return _draft(row)


# --- revisions ------------------------------------------------------------------------------


async def insert_revision(
    db: AsyncSession,
    *,
    session_id: uuid.UUID,
    revision_no: int,
    source_draft_version: int,
    semantic_graph: SemanticGraphV1,
    layout: CanvasLayoutV1,
    reason: RevisionReason,
) -> CanvasRevision:
    """Stores a frozen snapshot. The hash and counts are computed here, from the
    validated canvas, so they always match what is stored."""
    graph_json, layout_json = _checked(semantic_graph, layout)
    row = CanvasRevisionRow(
        id=uuid.uuid4(),
        session_id=session_id,
        revision_no=revision_no,
        source_draft_version=source_draft_version,
        schema_version=SCHEMA_VERSION,
        content_hash=content_hash(SCHEMA_VERSION, graph_json, layout_json),
        semantic_graph=graph_json,
        layout=layout_json,
        node_count=len(semantic_graph.nodes),
        edge_count=len(semantic_graph.edges),
        reason=reason,
    )
    db.add(row)
    await db.flush()
    await db.refresh(row, ["created_at"])
    return _revision(row)


async def latest_revision(db: AsyncSession, session_id: uuid.UUID) -> CanvasRevision | None:
    """The session's revision with the highest number, or ``None``."""
    row = (
        await db.execute(
            select(CanvasRevisionRow)
            .where(CanvasRevisionRow.session_id == session_id)
            .order_by(CanvasRevisionRow.revision_no.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return None if row is None else _revision(row)


async def get_revision(
    db: AsyncSession, session_id: uuid.UUID, revision_id: uuid.UUID
) -> CanvasRevision | None:
    """The revision if it belongs to ``session_id``; another session's is ``None``."""
    row = (
        await db.execute(
            select(CanvasRevisionRow).where(
                CanvasRevisionRow.id == revision_id, CanvasRevisionRow.session_id == session_id
            )
        )
    ).scalar_one_or_none()
    return None if row is None else _revision(row)


async def turn_revision(db: AsyncSession, turn_id: uuid.UUID) -> CanvasRevision | None:
    """The revision frozen for ``turn_id`` (``turns.canvas_revision_id``).

    ``None`` when the turn does not exist or has no revision (a turn from before
    M04). Never reads the draft. The turn and its revision are of one session by
    construction: only the turn start sets the column.
    """
    row = (
        await db.execute(
            select(CanvasRevisionRow)
            .join(_TURNS, _TURNS.c.canvas_revision_id == CanvasRevisionRow.id)
            .where(_TURNS.c.id == turn_id)
        )
    ).scalar_one_or_none()
    return None if row is None else _revision(row)
