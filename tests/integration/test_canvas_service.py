"""``freeze``: snapshot the draft as an immutable revision, with dedup (M04 D7, D10; REA-33)."""

import asyncio
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.canvas.evidence import CanvasEvidenceError, CanvasEvidenceRef, validate_canvas_evidence
from app.canvas.repository import (
    EMPTY_GRAPH,
    EMPTY_LAYOUT,
    compare_and_set_draft,
    ensure_draft,
    get_draft,
    get_revision,
    latest_revision,
    revision_content_hash,
)
from app.canvas.schemas import validate_canvas
from app.canvas.service import FreezeResult, freeze

Sessionmaker = async_sessionmaker[AsyncSession]

SESSION_INSERT = (
    "INSERT INTO interview_sessions (id, scenario_id, scenario_version,"
    " scenario_content_hash, scenario_snapshot, snapshot_schema_version, provider,"
    " model_config, app_version)"
    " VALUES (:id, 's', 1, 'h', '{}', 1, 'openai', '{}', '0')"
)
GRAPH: dict[str, Any] = {
    "schema_version": 1,
    "nodes": [{"id": "n1", "type": "client", "label": "Browser"}],
    "edges": [],
}


@pytest.fixture
async def session_id(sessionmaker: Sessionmaker) -> uuid.UUID:
    session_id = uuid.uuid4()
    async with sessionmaker() as db, db.begin():
        await db.execute(text(SESSION_INSERT), {"id": session_id})
    return session_id


async def _freeze(
    sessionmaker: Sessionmaker, session_id: uuid.UUID, reason: Any = "turn_submission"
) -> FreezeResult:
    async with sessionmaker() as db, db.begin():
        return await freeze(db, session_id, reason)


async def _save(
    sessionmaker: Sessionmaker, session_id: uuid.UUID, graph: dict[str, Any], layout: dict[str, Any]
) -> None:
    g, lay = validate_canvas(graph, layout)
    async with sessionmaker() as db, db.begin():
        await ensure_draft(db, session_id)
        version = (await get_draft(db, session_id)).version
        assert await compare_and_set_draft(db, session_id, version, g, lay) == version + 1


async def test_freeze_without_a_draft_freezes_the_empty_graph(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    """D7: every turn after M04 gets a revision, even for an empty canvas."""
    result = await _freeze(sessionmaker, session_id)
    assert (result.revision_no, result.reused) == (1, False)
    async with sessionmaker() as db:
        revision = await get_revision(db, session_id, result.revision_id)
        draft = await get_draft(db, session_id)
    assert revision is not None
    assert (revision.semantic_graph, revision.layout) == (EMPTY_GRAPH, EMPTY_LAYOUT)
    assert (revision.source_draft_version, revision.reason) == (0, "turn_submission")
    assert (revision.node_count, revision.edge_count) == (0, 0)
    assert draft.updated_at is not None  # the freeze created the draft row


async def test_freeze_twice_without_changes_reuses_the_revision(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    await _save(sessionmaker, session_id, GRAPH, {"nodes": {}, "edges": {}})
    first = await _freeze(sessionmaker, session_id)
    # A report request reuses the turn's revision too: dedup compares content only.
    second = await _freeze(sessionmaker, session_id, "report_request")
    assert (first.reused, second.reused) == (False, True)
    assert (second.revision_id, second.revision_no) == (first.revision_id, first.revision_no)
    async with sessionmaker() as db:
        count = (await db.execute(text("SELECT count(*) FROM canvas_revisions"))).scalar_one()
    assert count == 1


async def test_freeze_after_a_change_inserts_the_next_revision_number(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    first = await _freeze(sessionmaker, session_id)
    await _save(sessionmaker, session_id, GRAPH, {"nodes": {}, "edges": {}})
    second = await _freeze(sessionmaker, session_id, "report_request")
    # A layout-only change is a change too (the hash covers the layout).
    await _save(sessionmaker, session_id, GRAPH, {"nodes": {"n1": {"x": 5, "y": 5}}, "edges": {}})
    third = await _freeze(sessionmaker, session_id)

    assert [r.revision_no for r in (first, second, third)] == [1, 2, 3]
    assert not any(r.reused for r in (first, second, third))
    async with sessionmaker() as db:
        stored = await get_revision(db, session_id, second.revision_id)
        latest = await latest_revision(db, session_id)
        draft = await get_draft(db, session_id)
    assert stored is not None and latest is not None
    assert (stored.source_draft_version, stored.reason, stored.node_count) == (
        1,
        "report_request",
        1,
    )
    assert stored.content_hash == revision_content_hash(
        *validate_canvas(GRAPH, EMPTY_LAYOUT.model_dump())
    )
    assert (latest.id, latest.source_draft_version) == (third.revision_id, draft.version)


async def test_a_change_back_to_older_content_is_a_new_revision(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    """Dedup looks at the latest revision only, not the whole history."""
    first = await _freeze(sessionmaker, session_id)
    await _save(sessionmaker, session_id, GRAPH, {"nodes": {}, "edges": {}})
    await _freeze(sessionmaker, session_id)
    await _save(
        sessionmaker,
        session_id,
        EMPTY_GRAPH.model_dump(mode="json"),
        EMPTY_LAYOUT.model_dump(mode="json"),
    )
    third = await _freeze(sessionmaker, session_id)
    assert (third.revision_no, third.reused) == (3, False)
    assert third.revision_id != first.revision_id


async def test_freeze_runs_in_the_callers_transaction(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    """A rolled-back caller leaves neither a revision nor a draft row behind."""

    class Abort(Exception):
        pass

    with pytest.raises(Abort):
        async with sessionmaker() as db, db.begin():
            await freeze(db, session_id, "turn_submission")
            raise Abort
    async with sessionmaker() as db:
        counts = (
            await db.execute(
                text(
                    "SELECT (SELECT count(*) FROM canvas_revisions),"
                    " (SELECT count(*) FROM canvas_drafts)"
                )
            )
        ).one()
    assert tuple(counts) == (0, 0)


async def test_concurrent_freezes_of_one_session_make_one_revision(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    """The draft row lock serialises them; the second sees the first one's revision."""
    await _save(sessionmaker, session_id, GRAPH, {"nodes": {}, "edges": {}})
    results = await asyncio.gather(*(_freeze(sessionmaker, session_id) for _ in range(3)))
    assert len({r.revision_id for r in results}) == 1
    assert sorted(r.reused for r in results) == [False, True, True]


async def test_evidence_is_validated_against_the_stored_revision_of_the_session(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    """D13 over the database: ``get_revision`` filters by session (REA-68)."""
    await _save(sessionmaker, session_id, GRAPH, {"nodes": {}, "edges": {}})
    frozen = await _freeze(sessionmaker, session_id)
    other_session = uuid.uuid4()
    async with sessionmaker() as db, db.begin():
        await db.execute(text(SESSION_INSERT), {"id": other_session})

    def ref(**ids: object) -> CanvasEvidenceRef:
        return CanvasEvidenceRef.model_validate(
            {"kind": "canvas_revision", "revision_id": str(frozen.revision_id), **ids}
        )

    async with sessionmaker() as db:
        revision = await validate_canvas_evidence(db, session_id, ref(node_ids=["n1"]))
        assert revision.id == frozen.revision_id
        for owner, reference, code in [
            (other_session, ref(), "revision_not_in_session"),
            (session_id, ref(node_ids=["n2"]), "unknown_node_id"),
            (session_id, ref(edge_ids=["e1"]), "unknown_edge_id"),
        ]:
            with pytest.raises(CanvasEvidenceError) as caught:
                await validate_canvas_evidence(db, owner, reference)
            assert caught.value.code == code
