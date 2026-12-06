"""The canvas repository against real PostgreSQL (M04 D7; REA-33).

Every function runs inside a transaction the test opens, as a caller would.
"""

import asyncio
import json
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.canvas.repository import (
    EMPTY_GRAPH,
    EMPTY_LAYOUT,
    CanvasDraftMissing,
    StaleCanvasWrite,
    StoredCanvasError,
    compare_and_set_draft,
    ensure_draft,
    get_draft,
    get_revision,
    insert_revision,
    latest_revision,
    lock_draft_for_freeze,
    revision_content_hash,
)
from app.canvas.schemas import (
    CanvasLayoutV1,
    CanvasValidationError,
    SemanticGraphV1,
    validate_canvas,
)

Sessionmaker = async_sessionmaker[AsyncSession]

SESSION_INSERT = (
    "INSERT INTO interview_sessions (id, scenario_id, scenario_version,"
    " scenario_content_hash, scenario_snapshot, snapshot_schema_version, provider,"
    " model_config, app_version)"
    " VALUES (:id, 's', 1, 'h', '{}', 1, 'openai', '{}', '0')"
)
GRAPH: dict[str, Any] = {
    "schema_version": 1,
    "nodes": [
        {"id": "n2", "type": "database", "label": "Users DB"},
        {"id": "n1", "type": "client", "label": "Browser"},
    ],
    "edges": [{"id": "e1", "source": "n1", "target": "n2", "kind": "sync_request"}],
}
LAYOUT: dict[str, Any] = {"nodes": {"n1": {"x": 0, "y": 0}}, "edges": {}}


def _canvas(
    graph: dict[str, Any] = GRAPH, layout: dict[str, Any] = LAYOUT
) -> tuple[SemanticGraphV1, CanvasLayoutV1]:
    return validate_canvas(graph, layout)


async def _new_session(sessionmaker: Sessionmaker) -> uuid.UUID:
    session_id = uuid.uuid4()
    async with sessionmaker() as db, db.begin():
        await db.execute(text(SESSION_INSERT), {"id": session_id})
    return session_id


@pytest.fixture
async def session_id(sessionmaker: Sessionmaker) -> uuid.UUID:
    return await _new_session(sessionmaker)


async def _draft_count(sessionmaker: Sessionmaker) -> int:
    async with sessionmaker() as db:
        return (await db.execute(text("SELECT count(*) FROM canvas_drafts"))).scalar_one()


# --- drafts -----------------------------------------------------------------------------


async def test_get_draft_without_a_row_is_empty_at_version_0_and_writes_nothing(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    async with sessionmaker() as db, db.begin():
        draft = await get_draft(db, session_id)
    assert (draft.session_id, draft.version, draft.schema_version) == (session_id, 0, 1)
    assert (draft.semantic_graph, draft.layout, draft.updated_at) == (
        EMPTY_GRAPH,
        EMPTY_LAYOUT,
        None,
    )
    assert await _draft_count(sessionmaker) == 0


async def test_ensure_draft_inserts_once_and_keeps_an_existing_row(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    async with sessionmaker() as db, db.begin():
        await ensure_draft(db, session_id)
        draft = await get_draft(db, session_id)
    assert (draft.version, draft.semantic_graph, draft.layout) == (0, EMPTY_GRAPH, EMPTY_LAYOUT)
    assert draft.updated_at is not None

    graph, layout = _canvas()
    async with sessionmaker() as db, db.begin():
        assert await compare_and_set_draft(db, session_id, 0, graph, layout) == 1
        await ensure_draft(db, session_id)  # on conflict: nothing
        draft = await get_draft(db, session_id)
    assert (draft.version, draft.semantic_graph, draft.layout) == (1, graph, layout)
    assert await _draft_count(sessionmaker) == 1


async def test_compare_and_set_with_the_current_version_increments_by_one(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    graph, layout = _canvas()
    async with sessionmaker() as db, db.begin():
        await ensure_draft(db, session_id)
        assert await compare_and_set_draft(db, session_id, 0, graph, layout) == 1
    async with sessionmaker() as db, db.begin():
        assert await compare_and_set_draft(db, session_id, 1, EMPTY_GRAPH, EMPTY_LAYOUT) == 2
        draft = await get_draft(db, session_id)
    assert (draft.version, draft.semantic_graph, draft.layout) == (2, EMPTY_GRAPH, EMPTY_LAYOUT)


async def test_compare_and_set_with_another_version_is_stale_and_changes_nothing(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    graph, layout = _canvas()
    async with sessionmaker() as db, db.begin():
        await ensure_draft(db, session_id)
        assert await compare_and_set_draft(db, session_id, 0, graph, layout) == 1
    async with sessionmaker() as db:
        [before] = (await db.execute(text("SELECT * FROM canvas_drafts"))).all()

    for expected in (0, 2, 7):
        async with sessionmaker() as db, db.begin():
            result = await compare_and_set_draft(
                db, session_id, expected, EMPTY_GRAPH, EMPTY_LAYOUT
            )
        assert result == StaleCanvasWrite(current_version=1)

    async with sessionmaker() as db:
        [after] = (await db.execute(text("SELECT * FROM canvas_drafts"))).all()
    assert tuple(after) == tuple(before)  # updated_at included


async def test_compare_and_set_without_a_draft_row_is_a_caller_error(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    async with sessionmaker() as db, db.begin():
        with pytest.raises(CanvasDraftMissing):
            await compare_and_set_draft(db, session_id, 0, EMPTY_GRAPH, EMPTY_LAYOUT)
    assert await _draft_count(sessionmaker) == 0


async def test_compare_and_set_validates_the_graph_and_layout_together(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    """Each model is valid alone; the layout names an edge the graph lacks (D6)."""
    graph = SemanticGraphV1.model_validate(GRAPH)
    layout = CanvasLayoutV1.model_validate({"nodes": {}, "edges": {"e9": {}}})
    async with sessionmaker() as db, db.begin():
        await ensure_draft(db, session_id)
    async with sessionmaker() as db, db.begin():
        with pytest.raises(CanvasValidationError) as excinfo:
            await compare_and_set_draft(db, session_id, 0, graph, layout)
    assert [(d.path, d.code) for d in excinfo.value.details] == [
        ("layout.edges.e9", "unknown_layout_key")
    ]
    async with sessionmaker() as db:
        assert (await get_draft(db, session_id)).version == 0


async def _wait_for_a_lock_wait(sessionmaker: Sessionmaker) -> None:
    """Returns once another backend of this database is waiting for a row lock."""
    query = text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with sessionmaker() as db:
        for _ in range(1000):
            if (await db.execute(query)).scalar_one() > 0:
                return
            await asyncio.sleep(0.01)
    raise AssertionError("the second writer never waited for the row lock")


async def test_two_writers_with_the_same_expected_version_exactly_one_wins(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    """A holds the row after its update; B's update waits on it, then finds the
    version changed once A commits. Ordered by the observed lock wait, not by timing."""
    graph, layout = _canvas()
    async with sessionmaker() as db, db.begin():
        await ensure_draft(db, session_id)

    async def writer_b() -> int | StaleCanvasWrite:
        async with sessionmaker() as db, db.begin():
            return await compare_and_set_draft(db, session_id, 0, EMPTY_GRAPH, EMPTY_LAYOUT)

    async with sessionmaker() as db_a:
        async with db_a.begin():
            result_a = await compare_and_set_draft(db_a, session_id, 0, graph, layout)
            task_b = asyncio.create_task(writer_b())
            await _wait_for_a_lock_wait(sessionmaker)
        result_b = await task_b

    assert (result_a, result_b) == (1, StaleCanvasWrite(current_version=1))
    async with sessionmaker() as db:
        draft = await get_draft(db, session_id)
    assert (draft.version, draft.semantic_graph) == (1, graph)


async def test_two_writers_run_in_parallel_and_exactly_one_succeeds(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    """The same race without a forced order: started together, one result each way."""
    async with sessionmaker() as db, db.begin():
        await ensure_draft(db, session_id)
    graph, layout = _canvas()

    async def writer(g: SemanticGraphV1, lay: CanvasLayoutV1) -> int | StaleCanvasWrite:
        async with sessionmaker() as db, db.begin():
            return await compare_and_set_draft(db, session_id, 0, g, lay)

    results = await asyncio.gather(writer(graph, layout), writer(EMPTY_GRAPH, EMPTY_LAYOUT))
    assert sorted(results, key=str) == sorted([1, StaleCanvasWrite(current_version=1)], key=str)
    async with sessionmaker() as db:
        assert (await get_draft(db, session_id)).version == 1


async def test_lock_draft_for_freeze_returns_the_locked_row(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    graph, layout = _canvas()
    async with sessionmaker() as db, db.begin():
        with pytest.raises(CanvasDraftMissing):
            await lock_draft_for_freeze(db, session_id)
    async with sessionmaker() as db, db.begin():
        await ensure_draft(db, session_id)
        await compare_and_set_draft(db, session_id, 0, graph, layout)
    async with sessionmaker() as db, db.begin():
        draft = await lock_draft_for_freeze(db, session_id)
        assert (draft.version, draft.semantic_graph, draft.layout) == (1, graph, layout)
        # The row stays locked until this transaction ends: another one cannot take it.
        async with sessionmaker() as other, other.begin():
            with pytest.raises(DBAPIError, match="could not obtain lock"):
                await other.execute(
                    text("SELECT 1 FROM canvas_drafts WHERE session_id = :id FOR UPDATE NOWAIT"),
                    {"id": session_id},
                )


# --- revisions ----------------------------------------------------------------------------


async def test_insert_and_read_revisions(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> None:
    graph, layout = _canvas()
    async with sessionmaker() as db, db.begin():
        assert await latest_revision(db, session_id) is None
        first = await insert_revision(
            db,
            session_id=session_id,
            revision_no=1,
            source_draft_version=0,
            semantic_graph=EMPTY_GRAPH,
            layout=EMPTY_LAYOUT,
            reason="turn_submission",
        )
        second = await insert_revision(
            db,
            session_id=session_id,
            revision_no=2,
            source_draft_version=3,
            semantic_graph=graph,
            layout=layout,
            reason="report_request",
        )
    assert (second.revision_no, second.source_draft_version, second.schema_version) == (2, 3, 1)
    assert (second.node_count, second.edge_count, second.reason) == (2, 1, "report_request")
    assert second.content_hash == revision_content_hash(graph, layout)
    assert len(second.content_hash) == 64
    assert first.content_hash != second.content_hash

    async with sessionmaker() as db:
        latest = await latest_revision(db, session_id)
        stored = await get_revision(db, session_id, first.id)
    assert latest == second
    assert stored == first
    assert (stored.semantic_graph, stored.layout) == (EMPTY_GRAPH, EMPTY_LAYOUT)


async def test_get_revision_of_another_session_is_not_found(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    other_session = await _new_session(sessionmaker)
    async with sessionmaker() as db, db.begin():
        revision = await insert_revision(
            db,
            session_id=other_session,
            revision_no=1,
            source_draft_version=0,
            semantic_graph=EMPTY_GRAPH,
            layout=EMPTY_LAYOUT,
            reason="turn_submission",
        )
    async with sessionmaker() as db:
        assert await get_revision(db, session_id, revision.id) is None
        assert await get_revision(db, session_id, uuid.uuid4()) is None
        assert await latest_revision(db, session_id) is None
        assert await get_revision(db, other_session, revision.id) == revision


# --- invalid stored data ------------------------------------------------------------------

BAD_GRAPHS = [
    pytest.param({"schema_version": 1, "nodes": []}, id="missing-edges"),
    pytest.param(
        {
            "schema_version": 1,
            "nodes": [{"id": "n1", "type": "client", "label": "SECRET-LABEL"}],
            "edges": [{"id": "e1", "source": "n1", "target": "n9", "kind": "data_flow"}],
        },
        id="unknown-node-ref",
    ),
    pytest.param(["not", "an", "object"], id="not-an-object"),
]


async def _store_bad_draft(
    sessionmaker: Sessionmaker,
    session_id: uuid.UUID,
    *,
    graph: object = None,
    layout: object = None,
    schema_version: int = 1,
) -> None:
    async with sessionmaker() as db, db.begin():
        await db.execute(
            text(
                "INSERT INTO canvas_drafts (session_id, schema_version, semantic_graph, layout)"
                " VALUES (:id, :v, CAST(:g AS jsonb), CAST(:l AS jsonb))"
            ),
            {
                "id": session_id,
                "v": schema_version,
                "g": json.dumps(EMPTY_GRAPH.model_dump(mode="json") if graph is None else graph),
                "l": json.dumps(EMPTY_LAYOUT.model_dump(mode="json") if layout is None else layout),
            },
        )


@pytest.mark.parametrize("graph", BAD_GRAPHS)
async def test_an_invalid_stored_draft_graph_raises_a_typed_error(
    sessionmaker: Sessionmaker, session_id: uuid.UUID, graph: object
) -> None:
    await _store_bad_draft(sessionmaker, session_id, graph=graph)
    for read in (get_draft, lock_draft_for_freeze):
        async with sessionmaker() as db, db.begin():
            with pytest.raises(StoredCanvasError) as excinfo:
                await read(db, session_id)
        assert "SECRET-LABEL" not in str(excinfo.value)
        assert excinfo.value.__suppress_context__


async def test_an_invalid_stored_layout_or_schema_version_raises_a_typed_error(
    sessionmaker: Sessionmaker,
) -> None:
    bad_layout = await _new_session(sessionmaker)
    await _store_bad_draft(sessionmaker, bad_layout, layout={"nodes": {"n1": {"x": 0, "y": 0}}})
    newer = await _new_session(sessionmaker)
    await _store_bad_draft(sessionmaker, newer, schema_version=2)
    for sid in (bad_layout, newer):
        async with sessionmaker() as db:
            with pytest.raises(StoredCanvasError):
                await get_draft(db, sid)


async def test_an_invalid_stored_revision_raises_a_typed_error(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> None:
    revision_id = uuid.uuid4()
    async with sessionmaker() as db, db.begin():
        await db.execute(
            text(
                "INSERT INTO canvas_revisions (id, session_id, revision_no, source_draft_version,"
                " schema_version, content_hash, semantic_graph, layout, node_count, edge_count,"
                " reason) VALUES (:id, :sid, 1, 0, 1, :hash, CAST(:g AS jsonb),"
                " '{\"nodes\": {}, \"edges\": {}}', 0, 0, 'turn_submission')"
            ),
            {"id": revision_id, "sid": session_id, "hash": "0" * 64, "g": '{"nodes": []}'},
        )
    async with sessionmaker() as db:
        with pytest.raises(StoredCanvasError):
            await get_revision(db, session_id, revision_id)
        with pytest.raises(StoredCanvasError):
            await latest_revision(db, session_id)
