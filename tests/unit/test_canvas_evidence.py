"""Canvas evidence references (M04 D13; REA-68): the pure check, without a database."""

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.canvas.evidence import CanvasEvidenceError, CanvasEvidenceRef, check_canvas_evidence
from app.canvas.repository import CanvasRevision
from app.canvas.schemas import validate_canvas

SESSION = uuid.uuid4()
OTHER_SESSION = uuid.uuid4()


def revision(session_id: uuid.UUID = SESSION) -> CanvasRevision:
    graph, layout = validate_canvas(
        {
            "schema_version": 1,
            "nodes": [
                {"id": "n1", "type": "client", "label": "Browser"},
                {"id": "n2", "type": "service", "label": "API"},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2", "kind": "sync_request"}],
        },
        {"nodes": {}, "edges": {}},
    )
    return CanvasRevision(
        id=uuid.uuid4(),
        session_id=session_id,
        revision_no=1,
        source_draft_version=1,
        schema_version=1,
        content_hash="0" * 64,
        semantic_graph=graph,
        layout=layout,
        node_count=2,
        edge_count=1,
        reason="turn_submission",
        created_at=datetime.now(UTC),
    )


def ref(rev: CanvasRevision, **ids: object) -> CanvasEvidenceRef:
    return CanvasEvidenceRef.model_validate(
        {"kind": "canvas_revision", "revision_id": str(rev.id), **ids}
    )


def code_of(reference: CanvasEvidenceRef, rev: CanvasRevision | None) -> CanvasEvidenceError:
    with pytest.raises(CanvasEvidenceError) as caught:
        check_canvas_evidence(reference, session_id=SESSION, revision=rev)
    return caught.value


def test_a_valid_reference_passes() -> None:
    rev = revision()
    check_canvas_evidence(ref(rev), session_id=SESSION, revision=rev)
    check_canvas_evidence(
        ref(rev, node_ids=["n1", "n2"], edge_ids=["e1"]), session_id=SESSION, revision=rev
    )


def test_an_unknown_revision_is_not_in_the_session() -> None:
    error = code_of(ref(revision()), None)
    assert (error.code, error.ids) == ("revision_not_in_session", ())


def test_another_sessions_revision_is_not_in_the_session() -> None:
    other = revision(OTHER_SESSION)
    error = code_of(ref(other, node_ids=["n1"]), other)
    assert error.code == "revision_not_in_session"


def test_a_revision_that_is_not_the_referenced_one_is_refused() -> None:
    rev = revision()
    assert code_of(ref(revision()), rev).code == "revision_not_in_session"


def test_unknown_node_ids_are_listed() -> None:
    rev = revision()
    error = code_of(ref(rev, node_ids=["n1", "n7", "n9"], edge_ids=["e5"]), rev)
    # Nodes are checked before edges; every unknown node ID is named.
    assert (error.code, error.ids) == ("unknown_node_id", ("n7", "n9"))


def test_unknown_edge_ids_are_listed() -> None:
    rev = revision()
    error = code_of(ref(rev, node_ids=["n2"], edge_ids=["e1", "e2"]), rev)
    assert (error.code, error.ids) == ("unknown_edge_id", ("e2",))


def test_the_message_names_the_code_and_ids_only() -> None:
    rev = revision()
    error = code_of(ref(rev, node_ids=["n7"]), rev)
    assert str(error) == "unknown_node_id: n7"
    assert "Browser" not in str(error)


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "message", "revision_id": str(uuid.uuid4())},
        {"kind": "canvas_revision", "revision_id": "not-a-uuid"},
        {"kind": "canvas_revision", "revision_id": str(uuid.uuid4()), "node_ids": ["x1"]},
        {"kind": "canvas_revision", "revision_id": str(uuid.uuid4()), "edge_ids": ["n1"]},
        {"kind": "canvas_revision", "revision_id": str(uuid.uuid4()), "extra": 1},
    ],
)
def test_a_malformed_reference_fails_parsing(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CanvasEvidenceRef.model_validate(payload)
