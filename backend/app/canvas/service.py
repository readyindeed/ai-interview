"""Canvas use cases over the repository (M04 D7, D10; REA-33, REA-68).

``freeze`` turns the candidate's draft into an immutable revision. A turn
(T07, ``reason="turn_submission"``) and a report request (``"report_request"``)
call it inside their own transaction, so the revision exists only if that
transaction commits.

Steps:

1. ``ensure_draft``: a session that never saved still freezes, as the empty
   graph at version 0 (every turn after M04 has a revision).
2. ``lock_draft_for_freeze``: ``FOR UPDATE`` on the draft row. A save waits until
   the caller commits, and two freezes of one session run one after the other.
   D8 lock order: a turn locks the session row first, then the draft.
3. Hash the draft (``content_hash``, D7) and compare it with the session's latest
   revision. Same hash: reuse that revision (``reused=True``), whatever its
   reason. Otherwise insert ``revision_no = latest + 1``.

Only the latest revision is compared: changing the canvas and changing it back
makes a new revision, because the history in between is real. Because the
draft row lock is held, the ``latest + 1`` number cannot collide with a
concurrent freeze; the ``UNIQUE(session_id, revision_no)`` constraint is the
backstop.

``freeze`` does not log ``canvas_revision_frozen`` (D14): the caller logs it
after its commit, with the turn ID it knows (REA-33, approved).

``get_turn_revision`` is the read side for later consumers (projection, tools,
reports): the turn's frozen revision, never the draft. A retry reads the same
column, so it sees the canvas of the first attempt, whatever was saved since.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.canvas.repository import (
    CanvasRevision,
    RevisionReason,
    ensure_draft,
    insert_revision,
    latest_revision,
    lock_draft_for_freeze,
    revision_content_hash,
    turn_revision,
)


@dataclass(frozen=True)
class FreezeResult:
    revision_id: uuid.UUID
    revision_no: int
    # True when the latest revision already had this content and was returned.
    reused: bool


async def freeze(db: AsyncSession, session_id: uuid.UUID, reason: RevisionReason) -> FreezeResult:
    """Snapshot the session's draft inside the caller's transaction."""
    await ensure_draft(db, session_id)
    draft = await lock_draft_for_freeze(db, session_id)
    digest = revision_content_hash(draft.semantic_graph, draft.layout)
    latest = await latest_revision(db, session_id)
    if latest is not None and latest.content_hash == digest:
        return FreezeResult(revision_id=latest.id, revision_no=latest.revision_no, reused=True)
    revision = await insert_revision(
        db,
        session_id=session_id,
        revision_no=1 if latest is None else latest.revision_no + 1,
        source_draft_version=draft.version,
        semantic_graph=draft.semantic_graph,
        layout=draft.layout,
        reason=reason,
    )
    return FreezeResult(revision_id=revision.id, revision_no=revision.revision_no, reused=False)


async def get_turn_revision(db: AsyncSession, turn_id: uuid.UUID) -> CanvasRevision | None:
    """The revision frozen when ``turn_id`` started, validated (``SemanticGraphV1``,
    layout and metadata), or ``None`` for an unknown turn or one from before M04."""
    return await turn_revision(db, turn_id)
