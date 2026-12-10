"""``inspect_canvas`` reads the turn's frozen revision and writes nothing (M05 D8; REA-56).

Real PostgreSQL, fake gateway. The tool is not wired into the turn graph yet
(T07), so the tests run it where T07 will: inside a running turn, on the
canvas ``load_turn_inputs`` loaded for it (``TurnContext.canvas``). The hook
runs before the turn's first gateway call, after the turn froze its revision.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import structlog
from sqlalchemy import select, text, update

from app.canvas.repository import compare_and_set_draft, ensure_draft, get_draft
from app.canvas.schemas import validate_canvas
from app.config import Settings
from app.factory import create_app
from app.interview import service
from app.interview.models import InterviewSession, Turn
from app.interview.tools.canvas_inspection import inspect_canvas
from app.interview.tools.contracts import ToolErrorCode, ToolFailure, ToolResult, ToolSuccess
from app.interview.tools.specs import InspectCanvasArguments
from app.llm.contracts import LlmRequest
from tests.conftest import serve
from tests.integration.interview_fixtures import fake_mode
from tests.integration.test_turn_canvas import (
    LAYOUT,
    Gateways,
    Maker,
    new_session,
    ok_scripts,
    parse_sse,
    submit,
    turn_of,
)

EVERY_ANALYSIS = ["summary", "disconnected_nodes", "cycles", "paths", "dependencies"]


@pytest.fixture(autouse=True)
def _no_cached_loggers() -> Iterator[None]:
    """As in ``test_turn_canvas``: a turn here would otherwise cache the app's
    loggers, and later tests' ``capture_logs`` would miss their lines."""
    cached = structlog.get_config()["cache_logger_on_first_use"]
    structlog.configure(cache_logger_on_first_use=False)
    yield
    structlog.configure(cache_logger_on_first_use=cached)


def graph(labels: list[str], edges: list[tuple[int, int]]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "nodes": [
            {"id": f"n{i}", "type": "service", "label": label}
            for i, label in enumerate(labels, start=1)
        ],
        "edges": [
            {"id": f"e{i}", "source": f"n{s}", "target": f"n{t}", "kind": "sync_request"}
            for i, (s, t) in enumerate(edges, start=1)
        ],
    }


# Submitted: n1 -> n2 -> n3 -> n1. The draft saved during the turn has no cycle
# and a fourth node.
SUBMITTED = graph(["Gateway", "Service", "Cache"], [(1, 2), (2, 3), (3, 1)])
EDITED = graph(["Edited A", "Edited B", "Edited C", "Edited D"], [(1, 2), (2, 3), (3, 4)])


async def save_graph(sessionmaker: Maker, session_id: uuid.UUID, data: dict[str, Any]) -> int:
    """The PUT's transaction (M04 D8): session ``FOR SHARE``, then one compare-and-set."""
    semantic_graph, layout = validate_canvas(data, LAYOUT)
    async with sessionmaker() as db, db.begin():
        await db.execute(
            select(InterviewSession.id)
            .where(InterviewSession.id == session_id)
            .with_for_update(read=True)
        )
        await ensure_draft(db, session_id)
        version = (await get_draft(db, session_id)).version
        result = await compare_and_set_draft(db, session_id, version, semantic_graph, layout)
    assert isinstance(result, int)
    return result


def every_analysis() -> InspectCanvasArguments:
    return InspectCanvasArguments.model_validate(
        {
            "analyses": EVERY_ANALYSIS,
            "from_node_id": "n1",
            "to_node_id": "n3",
            "node_id": "n2",
            "max_paths": None,
        }
    )


async def canvas_rows(sessionmaker: Maker, session_id: uuid.UUID) -> list[dict[str, Any]]:
    """Every draft and revision row of the session, all columns."""
    rows: list[dict[str, Any]] = []
    async with sessionmaker() as db:
        for table in ("canvas_drafts", "canvas_revisions"):
            result = await db.execute(
                text(f"SELECT * FROM {table} WHERE session_id = :id ORDER BY 1"),  # noqa: S608
                {"id": session_id},
            )
            rows += [{"table": table, **row} for row in result.mappings()]
    return rows


async def run_in_turn(
    sessionmaker: Maker, test_settings: Settings, *, edit_mid_turn: bool
) -> tuple[uuid.UUID, uuid.UUID, ToolResult, list[dict[str, Any]], list[dict[str, Any]]]:
    """Submit a turn on ``SUBMITTED``; inside it, optionally save ``EDITED``, then
    run the tool on the turn's inputs. Returns the session, the turn, the result
    and the canvas rows just before and just after the call."""
    seen: dict[str, Any] = {}

    async def inside_the_turn(request: LlmRequest) -> None:
        session_id, turn_id = request.correlation.session_id, request.correlation.turn_id
        assert session_id is not None and turn_id is not None
        if edit_mid_turn:
            await save_graph(sessionmaker, session_id, EDITED)
        inputs = await service.load_turn_inputs(sessionmaker, turn_id=turn_id)
        seen["before"] = await canvas_rows(sessionmaker, session_id)
        seen["result"] = inspect_canvas(every_analysis(), inputs.canvas)
        seen["after"] = await canvas_rows(sessionmaker, session_id)

    gateways = Gateways(ok_scripts(1), hook=inside_the_turn)
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        await save_graph(sessionmaker, session_id, SUBMITTED)
        events = parse_sse((await submit(client, session_id, canvas_version=1)).text)

    assert events[-1].event == "turn_completed"
    turn_id = uuid.UUID(events[0].payload["turn_id"])
    return session_id, turn_id, seen["result"], seen["before"], seen["after"]


async def test_the_tool_reads_the_frozen_revision_not_the_changed_draft(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    _, turn_id, result, _, after = await run_in_turn(
        sessionmaker, test_settings, edit_mid_turn=True
    )

    turn = await turn_of(sessionmaker, turn_id)
    assert isinstance(result, ToolSuccess)
    assert result.result == {
        "revision_id": str(turn.canvas_revision_id),
        "node_count": 3,
        "edge_count": 3,
        "node_counts_by_type": {"service": 3},
        "disconnected_node_ids": [],
        "components": [["n1", "n2", "n3"]],
        "cycles": [["n1", "n2", "n3"]],
        "cycles_capped": False,
        "paths": [["n1", "n2", "n3"]],
        "paths_capped": False,
        "dependencies": {"upstream": ["n1"], "downstream": ["n3"]},
        "labels": {"n1": "Gateway", "n2": "Service", "n3": "Cache"},
    }
    # The draft really changed during the turn.
    (draft,) = [row for row in after if row["table"] == "canvas_drafts"]
    assert draft["version"] == 2
    assert [node["label"] for node in draft["semantic_graph"]["nodes"]] == [
        "Edited A",
        "Edited B",
        "Edited C",
        "Edited D",
    ]


async def test_draft_and_revision_rows_are_unchanged_after_a_call(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    _, _, result, before, after = await run_in_turn(
        sessionmaker, test_settings, edit_mid_turn=False
    )

    assert isinstance(result, ToolSuccess)
    assert [row["table"] for row in before] == ["canvas_drafts", "canvas_revisions"]
    assert after == before


async def test_a_turn_without_a_revision_gives_canvas_unavailable(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = Gateways(ok_scripts(1))
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        events = parse_sse((await submit(client, await new_session(client))).text)
    turn_id = uuid.UUID(events[0].payload["turn_id"])
    # A turn from before M04 has no revision.
    async with sessionmaker() as db, db.begin():
        await db.execute(update(Turn).where(Turn.id == turn_id).values(canvas_revision_id=None))

    inputs = await service.load_turn_inputs(sessionmaker, turn_id=turn_id)
    assert inputs.canvas is None
    result = inspect_canvas(every_analysis(), inputs.canvas)
    assert isinstance(result, ToolFailure)
    assert (result.error.code, result.error.message) == (
        ToolErrorCode.TOOL_FAILED,
        "canvas_unavailable",
    )
