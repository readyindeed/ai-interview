"""Canvas use cases over the repository (M04 D7, D8, D10; REA-33, REA-41, REA-68).

``save_draft`` is the PUT's write (D8, REA-41), described at the function.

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
    CanvasDraft,
    CanvasDraftMissing,
    CanvasRevision,
    RevisionReason,
    StaleCanvasWrite,
    compare_and_set_draft,
    ensure_draft,
    get_draft,
    get_revision,
    insert_revision,
    latest_revision,
    lock_draft_for_freeze,
    lock_session_for_save,
    revision_content_hash,
    session_status,
    turn_revision,
)
from app.canvas.schemas import CanvasLayoutV1, SemanticGraphV1

# ``interview_sessions.status`` of a session that has ended. The value belongs to
# ``app.interview``, which this package does not import (D2).
_COMPLETED = "completed"


class CanvasSessionNotFound(LookupError):
    """No session with this ID (404 ``not_found``)."""


class CanvasSessionCompleted(Exception):
    """The session is completed; its canvas is read-only (409 ``session_completed``)."""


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


# --- reads and the save (REA-41) -----------------------------------------------------------


async def read_draft(db: AsyncSession, session_id: uuid.UUID) -> CanvasDraft:
    """The session's draft (an empty graph at version 0 when it has none). Never writes.

    Raises ``CanvasSessionNotFound`` for an unknown session; a completed session reads.
    """
    if await session_status(db, session_id) is None:
        raise CanvasSessionNotFound
    return await get_draft(db, session_id)


async def read_revision(
    db: AsyncSession, session_id: uuid.UUID, revision_id: uuid.UUID
) -> CanvasRevision | None:
    """The frozen revision if it belongs to ``session_id``, else ``None``.

    An unknown session, an unknown revision and another session's revision all
    look the same, so a caller cannot learn that a revision exists elsewhere.
    """
    return await get_revision(db, session_id, revision_id)


async def save_draft(
    db: AsyncSession,
    session_id: uuid.UUID,
    expected_version: int | None,
    semantic_graph: SemanticGraphV1,
    layout: CanvasLayoutV1,
) -> int | StaleCanvasWrite:
    """Replaces the draft if it is still at ``expected_version``; returns the new version.

    Runs inside the caller's transaction. ``expected_version`` is ``None`` when
    ``If-Match`` names no version (``*``, a weak or a malformed ETag): that can
    never match, so it is a stale write like any other mismatch (D8).

    1. Lock the session row ``FOR SHARE`` (D8 lock order) and refuse an unknown
       (``CanvasSessionNotFound``) or completed (``CanvasSessionCompleted``)
       session. Paused sessions and sessions with a running turn are editable.
    2. Only ``expected_version == 0`` inserts the missing version-0 row first, so
       a mismatch never leaves a row behind and the caller need not roll back.
    3. One compare-and-set. A lost race returns ``StaleCanvasWrite`` with the
       version that won; the draft is unchanged.
    """
    status = await lock_session_for_save(db, session_id)
    if status is None:
        raise CanvasSessionNotFound
    if status == _COMPLETED:
        raise CanvasSessionCompleted
    if expected_version is None:
        return StaleCanvasWrite(current_version=(await get_draft(db, session_id)).version)
    if expected_version == 0:
        await ensure_draft(db, session_id)
    try:
        return await compare_and_set_draft(db, session_id, expected_version, semantic_graph, layout)
    except CanvasDraftMissing:
        # No row and a non-zero expected version: the draft is at version 0.
        return StaleCanvasWrite(current_version=0)
