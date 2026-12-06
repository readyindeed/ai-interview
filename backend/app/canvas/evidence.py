"""Canvas evidence references (M04 D13; REA-68).

A report criterion or a later tool cites the canvas as
``{kind: "canvas_revision", revision_id, node_ids?, edge_ids?}``. A reference
is valid only when the revision belongs to the session and every listed node
and edge ID exists in that revision. A failure is a ``CanvasEvidenceError`` with
a code; a bad reference is never silently dropped or repaired.

Two steps, so the rule can be tested without a database:

* ``check_canvas_evidence``: pure, over a revision the caller already loaded.
* ``validate_canvas_evidence``: loads the revision through
  ``repository.get_revision``, which filters by session, then runs the check.

Order: the revision first (``revision_not_in_session`` also covers an unknown
revision and another session's, without saying which: no cross-session
existence leak), then node IDs (``unknown_node_id``), then edge IDs
(``unknown_edge_id``). The error names the code and the unknown IDs only; IDs are
generated, never candidate text.

Parsing the reference is Pydantic's job: an unknown ``kind``, a malformed UUID or
an ID that does not match the D3 pattern fails ``CanvasEvidenceRef`` validation
before the check runs.
"""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.canvas.repository import CanvasRevision, get_revision
from app.canvas.schemas import EdgeId, NodeId

EvidenceErrorCode = Literal["revision_not_in_session", "unknown_node_id", "unknown_edge_id"]


class CanvasEvidenceRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["canvas_revision"]
    revision_id: uuid.UUID
    node_ids: tuple[NodeId, ...] | None = None
    edge_ids: tuple[EdgeId, ...] | None = None


class CanvasEvidenceError(ValueError):
    """A reference that does not hold. ``ids`` are the unknown IDs, in the order given."""

    def __init__(self, code: EvidenceErrorCode, ids: tuple[str, ...] = ()) -> None:
        super().__init__(f"{code}: {', '.join(ids)}" if ids else code)
        self.code: EvidenceErrorCode = code
        self.ids = ids


def check_canvas_evidence(
    ref: CanvasEvidenceRef, *, session_id: uuid.UUID, revision: CanvasRevision | None
) -> None:
    """Raises ``CanvasEvidenceError`` unless ``revision`` is the referenced revision
    of ``session_id`` and holds every listed ID."""
    if revision is None or revision.id != ref.revision_id or revision.session_id != session_id:
        raise CanvasEvidenceError("revision_not_in_session")
    node_ids = {node.id for node in revision.semantic_graph.nodes}
    unknown_nodes = tuple(i for i in ref.node_ids or () if i not in node_ids)
    if unknown_nodes:
        raise CanvasEvidenceError("unknown_node_id", unknown_nodes)
    edge_ids = {edge.id for edge in revision.semantic_graph.edges}
    unknown_edges = tuple(i for i in ref.edge_ids or () if i not in edge_ids)
    if unknown_edges:
        raise CanvasEvidenceError("unknown_edge_id", unknown_edges)


async def validate_canvas_evidence(
    db: AsyncSession, session_id: uuid.UUID, ref: CanvasEvidenceRef
) -> CanvasRevision:
    """Loads the referenced revision of ``session_id`` and checks ``ref`` against it.

    Returns the revision, so a caller can render the cited nodes from stored
    data. Raises ``CanvasEvidenceError``.
    """
    revision = await get_revision(db, session_id, ref.revision_id)
    if revision is None:
        raise CanvasEvidenceError("revision_not_in_session")
    check_canvas_evidence(ref, session_id=session_id, revision=revision)
    return revision
