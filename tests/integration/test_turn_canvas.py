"""Turn snapshot freeze, retry reuse and the turn's canvas revision (M04 D7, D8, D10, D14; REA-68).

Real PostgreSQL, fake gateway. ``save_canvas`` writes the draft directly, in
the D8 lock order of the PUT (session row ``FOR SHARE``, then one
compare-and-set), so these tests do not depend on the HTTP route. The PUT route
itself is covered in ``test_canvas_api`` (REA-41) and end to end in T09.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
import structlog
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.canvas.repository import (
    EMPTY_LAYOUT,
    CanvasRevision,
    compare_and_set_draft,
    ensure_draft,
    get_draft,
)
from app.canvas.schemas import validate_canvas
from app.canvas.service import get_turn_revision
from app.config import Settings
from app.factory import create_app
from app.interview.models import InterviewSession, Turn
from app.llm.contracts import (
    DecisionStepResult,
    LlmRequest,
    ModelConfig,
    StructuredOutput,
    StructuredResult,
)
from app.llm.fake import FakeLlmAdapter, ScriptEntry
from app.llm.gateway import LlmGateway
from tests.conftest import serve
from tests.integration.interview_fixtures import fake_mode
from tests.integration.test_turns_api import (
    MUTATION,
    fixture,
    new_session,
    parse_sse,
    post_retry,
)

type Maker = async_sessionmaker[AsyncSession]
type Hook = Callable[[LlmRequest], Awaitable[None]]

LAYOUT: dict[str, Any] = {"nodes": {}, "edges": {}}


def graph(label: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "nodes": [{"id": "n1", "type": "service", "label": label}],
        "edges": [],
    }


class HookedAdapter(FakeLlmAdapter):
    """A fake adapter that runs ``hook`` before its first structured (decision) call,
    which is the first call any turn makes."""

    def __init__(self, provider: str, *, script: list[ScriptEntry], hook: Hook | None) -> None:
        super().__init__(provider, script=script)
        self._hook = hook

    async def complete_structured(
        self, request: LlmRequest, output: StructuredOutput
    ) -> StructuredResult:
        hook, self._hook = self._hook, None
        if hook is not None:
            await hook(request)
        return await super().complete_structured(request, output)

    async def complete_decision_step(
        self, request: LlmRequest, output: StructuredOutput
    ) -> DecisionStepResult:
        # Since REA-80 the decision is a decision step.
        hook, self._hook = self._hook, None
        if hook is not None:
            await hook(request)
        return await super().complete_decision_step(request, output)


@dataclass
class Gateways:
    scripts: list[list[ScriptEntry]]
    hook: Hook | None = None
    adapters: list[HookedAdapter] = field(default_factory=list)

    def __call__(
        self, provider: str, model_config: ModelConfig, recorder: Any, tracer: Any = None
    ) -> LlmGateway:
        adapter = HookedAdapter(provider, script=self.scripts.pop(0), hook=self.hook)
        self.adapters.append(adapter)
        return LlmGateway(provider, adapter, model_config=model_config, recorder=recorder)


def ok_scripts(n: int) -> list[list[ScriptEntry]]:
    return [fixture("baseline_ok") for _ in range(n)]


async def save_canvas(sessionmaker: Maker, session_id: uuid.UUID, label: str) -> int:
    """The PUT's transaction (D8): session ``FOR SHARE``, then one compare-and-set."""
    g, lay = validate_canvas(graph(label), LAYOUT)
    async with sessionmaker() as db, db.begin():
        await db.execute(
            select(InterviewSession.id)
            .where(InterviewSession.id == session_id)
            .with_for_update(read=True)
        )
        await ensure_draft(db, session_id)
        version = (await get_draft(db, session_id)).version
        result = await compare_and_set_draft(db, session_id, version, g, lay)
    assert isinstance(result, int)
    return result


async def draft_version(sessionmaker: Maker, session_id: uuid.UUID) -> int:
    async with sessionmaker() as db:
        return (await get_draft(db, session_id)).version


async def submit(
    client: Any,
    session_id: uuid.UUID,
    *,
    canvas_version: int | None = None,
    client_turn_id: uuid.UUID | None = None,
    content: str = "I would start with the requirements.",
) -> Any:
    body: dict[str, Any] = {
        "client_turn_id": str(client_turn_id or uuid.uuid4()),
        "content": content,
    }
    if canvas_version is not None:
        body["canvas_version"] = canvas_version
    return await client.post(f"/api/sessions/{session_id}/turns", json=body, headers=MUTATION)


async def turn_of(sessionmaker: Maker, turn_id: str | uuid.UUID) -> Turn:
    async with sessionmaker() as db:
        return (
            await db.execute(select(Turn).where(Turn.id == uuid.UUID(str(turn_id))))
        ).scalar_one()


async def revision_of(sessionmaker: Maker, turn_id: str | uuid.UUID) -> CanvasRevision:
    async with sessionmaker() as db:
        revision = await get_turn_revision(db, uuid.UUID(str(turn_id)))
    assert revision is not None
    return revision


COUNTS = {
    table: text(f"SELECT count(*) FROM {table}")  # noqa: S608 - fixed table names only
    for table in ("turns", "messages", "canvas_revisions", "canvas_drafts")
}


async def count(sessionmaker: Maker, table: str) -> int:
    async with sessionmaker() as db:
        return int((await db.execute(COUNTS[table])).scalar_one())


def labels(revision: CanvasRevision) -> list[str]:
    return [node.label for node in revision.semantic_graph.nodes]


@pytest.fixture(autouse=True)
def _no_cached_loggers() -> Iterator[None]:
    """As in ``test_debug_traces``: loggers the app caches would bypass ``caplog``."""
    cached = structlog.get_config()["cache_logger_on_first_use"]
    structlog.configure(cache_logger_on_first_use=False)
    yield
    structlog.configure(cache_logger_on_first_use=cached)


def logged(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    return [
        record.msg
        for record in caplog.records
        if isinstance(record.msg, dict) and record.msg.get("event") == event
    ]


# --- Freeze at turn start ---------------------------------------------------------------


async def test_the_revision_is_set_before_the_first_gateway_call(
    sessionmaker: Maker, test_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[CanvasRevision] = []

    async def check(request: LlmRequest) -> None:
        turn_id = request.correlation.turn_id
        assert turn_id is not None
        turn = await turn_of(sessionmaker, turn_id)
        assert turn.canvas_revision_id is not None
        seen.append(await revision_of(sessionmaker, turn_id))

    gateways = Gateways(ok_scripts(1), hook=check)
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        await save_canvas(sessionmaker, session_id, "API")
        response = await submit(client, session_id, canvas_version=1)

    events = parse_sse(response.text)
    assert events[-1].event == "turn_completed"
    (revision,) = seen
    assert (labels(revision), revision.source_draft_version) == (["API"], 1)
    assert (revision.reason, revision.session_id) == ("turn_submission", session_id)
    turn_id = events[0].payload["turn_id"]
    assert (await turn_of(sessionmaker, turn_id)).canvas_revision_id == revision.id

    (frozen,) = logged(caplog, "canvas_revision_frozen")
    assert frozen["session_id"] == str(session_id)
    assert frozen["turn_id"] == turn_id
    assert frozen["revision_id"] == str(revision.id)
    assert (frozen["revision_no"], frozen["reused"]) == (1, False)
    # D14: no candidate text in the log.
    assert "API" not in repr(frozen)


async def test_a_turn_on_an_untouched_canvas_freezes_the_empty_graph(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = Gateways(ok_scripts(1))
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        events = parse_sse((await submit(client, session_id)).text)

    revision = await revision_of(sessionmaker, events[0].payload["turn_id"])
    assert (revision.node_count, revision.edge_count, revision.source_draft_version) == (0, 0, 0)
    assert revision.layout == EMPTY_LAYOUT


async def test_a_mismatched_canvas_version_is_409_with_the_current_etag(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = Gateways(ok_scripts(1))
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        await save_canvas(sessionmaker, session_id, "API")
        await save_canvas(sessionmaker, session_id, "API v2")
        stale = await submit(client, session_id, canvas_version=1)
        ahead = await submit(client, session_id, canvas_version=7)

    for response in (stale, ahead):
        assert response.status_code == 409
        assert response.headers["content-type"].startswith("application/json")
        assert response.json()["error"]["code"] == "canvas_out_of_sync"
        assert response.headers["etag"] == '"2"'
    assert gateways.adapters == []
    for table in ("turns", "messages", "canvas_revisions"):
        assert await count(sessionmaker, table) == 0
    assert await draft_version(sessionmaker, session_id) == 2


async def test_canvas_version_zero_matches_a_session_without_a_draft_row(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = Gateways(ok_scripts(1))
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        ok = await submit(client, session_id, canvas_version=0)
    assert parse_sse(ok.text)[-1].event == "turn_completed"


async def test_a_mismatch_on_a_session_without_a_draft_row_persists_nothing(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = Gateways(ok_scripts(1))
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        response = await submit(client, session_id, canvas_version=3)
    assert (response.status_code, response.headers["etag"]) == (409, '"0"')
    # The draft row the check needed was rolled back with the rest.
    for table in ("turns", "messages", "canvas_revisions", "canvas_drafts"):
        assert await count(sessionmaker, table) == 0


@pytest.mark.parametrize("value", [-1, 1.5, "1", True])
async def test_an_invalid_canvas_version_is_a_validation_error(
    sessionmaker: Maker, test_settings: Settings, value: object
) -> None:
    gateways = Gateways(ok_scripts(1))
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        response = await client.post(
            f"/api/sessions/{session_id}/turns",
            json={"client_turn_id": str(uuid.uuid4()), "content": "Hi", "canvas_version": value},
            headers=MUTATION,
        )
    assert (response.status_code, response.json()["error"]["code"]) == (422, "validation_error")
    assert await count(sessionmaker, "turns") == 0


async def test_idempotency_conflict_takes_precedence_over_canvas_out_of_sync(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """The order: session checks, then the duplicate checks, then another running
    turn, then the canvas version. A resubmission answers the same whatever the canvas."""
    gateways = Gateways(ok_scripts(1))
    client_turn_id = uuid.uuid4()
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        first = await submit(client, session_id, client_turn_id=client_turn_id, canvas_version=0)
        turn_id = parse_sse(first.text)[0].payload["turn_id"]
        await save_canvas(sessionmaker, session_id, "edited later")
        conflict = await submit(
            client, session_id, client_turn_id=client_turn_id, content="other", canvas_version=0
        )
        completed = await submit(
            client, session_id, client_turn_id=client_turn_id, canvas_version=0
        )

    assert (conflict.status_code, conflict.json()["error"]["code"]) == (422, "idempotency_conflict")
    assert completed.json()["error"]["code"] == "turn_already_completed"
    # The resubmission froze nothing: the turn keeps its revision of the empty canvas.
    assert await count(sessionmaker, "canvas_revisions") == 1
    assert labels(await revision_of(sessionmaker, turn_id)) == []


# --- Retry and edits during a turn -----------------------------------------------------------


async def test_retry_after_an_edit_reuses_the_original_revision(
    sessionmaker: Maker, test_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    gateways = Gateways([fixture("interrupted"), fixture("baseline_ok")])
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        await save_canvas(sessionmaker, session_id, "original")
        failed = parse_sse((await submit(client, session_id, canvas_version=1)).text)
        turn_id = failed[0].payload["turn_id"]
        original = await turn_of(sessionmaker, turn_id)
        assert original.status == "failed"
        await save_canvas(sessionmaker, session_id, "edited")
        retried = parse_sse((await post_retry(client, session_id, turn_id)).text)

    assert retried[-1].event == "turn_completed"
    turn = await turn_of(sessionmaker, turn_id)
    assert (turn.attempt_count, turn.canvas_revision_id) == (2, original.canvas_revision_id)
    revision = await revision_of(sessionmaker, turn_id)
    assert (revision.id, labels(revision)) == (original.canvas_revision_id, ["original"])
    assert await count(sessionmaker, "canvas_revisions") == 1
    # Only the freeze logs; the retry froze nothing.
    assert len(logged(caplog, "canvas_revision_frozen")) == 1


async def test_a_retry_sends_the_original_revisions_projection_not_the_newer_draft(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """M04 D10, D12 (REA-75): the calls read the frozen revision, never the draft."""
    gateways = Gateways([fixture("interrupted"), fixture("baseline_ok")])
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        # High-Level Design shows the full projection (D12). Set directly: the
        # phase walk is not what this test is about.
        async with sessionmaker() as db, db.begin():
            await db.execute(
                text("UPDATE interview_sessions SET current_phase = :phase WHERE id = :id"),
                {"phase": "high_level_design", "id": session_id},
            )
        await save_canvas(sessionmaker, session_id, "Original API")
        failed = parse_sse((await submit(client, session_id, canvas_version=1)).text)
        turn_id = failed[0].payload["turn_id"]
        assert (await turn_of(sessionmaker, turn_id)).status == "failed"
        await save_canvas(sessionmaker, session_id, "Edited API")
        retried = parse_sse((await post_retry(client, session_id, turn_id)).text)

    assert retried[-1].event == "turn_completed"
    first, retry = gateways.adapters
    ((decision, _),) = retry.structured_requests
    (response,) = retry.requests
    original = '<candidate_canvas revision_no="1" projection_version="1" untrusted="true">'
    for request in (*(r for r, _ in first.structured_requests), decision, response):
        system = request.messages[0].content
        assert original in system
        assert 'n1 [service] "Original API"' in system
        assert "Edited API" not in system
    assert decision.context_meta is not None and response.context_meta is not None
    assert decision.context_meta["policy_version"] == "decision-context@5"
    assert response.context_meta["policy_version"] == "response-context@4"


async def test_a_save_during_a_running_turn_leaves_the_frozen_revision_alone(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    saved: list[int] = []

    async def edit_mid_turn(request: LlmRequest) -> None:
        assert request.correlation.session_id is not None
        saved.append(await save_canvas(sessionmaker, request.correlation.session_id, "mid-turn"))

    gateways = Gateways(ok_scripts(1), hook=edit_mid_turn)
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        await save_canvas(sessionmaker, session_id, "submitted")
        events = parse_sse((await submit(client, session_id, canvas_version=1)).text)

    assert events[-1].event == "turn_completed"
    assert saved == [2]
    revision = await revision_of(sessionmaker, events[0].payload["turn_id"])
    assert (labels(revision), revision.source_draft_version) == (["submitted"], 1)
    async with sessionmaker() as db:
        assert [n.label for n in (await get_draft(db, session_id)).semantic_graph.nodes] == [
            "mid-turn"
        ]


async def test_two_turns_without_edits_share_one_revision(
    sessionmaker: Maker, test_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    gateways = Gateways(ok_scripts(2))
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        await save_canvas(sessionmaker, session_id, "API")
        first = parse_sse((await submit(client, session_id)).text)
        second = parse_sse((await submit(client, session_id, canvas_version=1)).text)

    a = await turn_of(sessionmaker, first[0].payload["turn_id"])
    b = await turn_of(sessionmaker, second[0].payload["turn_id"])
    assert a.canvas_revision_id is not None and a.canvas_revision_id == b.canvas_revision_id
    assert await count(sessionmaker, "canvas_revisions") == 1
    assert [e["reused"] for e in logged(caplog, "canvas_revision_frozen")] == [False, True]


async def test_the_session_view_shows_each_turns_revision(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = Gateways(ok_scripts(1))
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        session_id = await new_session(client)
        events = parse_sse((await submit(client, session_id)).text)
        # A turn from before M04 has no revision.
        async with sessionmaker() as db, db.begin():
            await db.execute(
                text("UPDATE turns SET canvas_revision_id = NULL WHERE id = :id"),
                {"id": uuid.UUID(events[0].payload["turn_id"])},
            )
        gateways.scripts.append(fixture("baseline_ok"))
        later = parse_sse((await submit(client, session_id)).text)
        view = (await client.get(f"/api/sessions/{session_id}")).json()

    old_turn, new_turn = view["turns"]
    assert old_turn["canvas_revision_id"] is None
    stored = (await turn_of(sessionmaker, later[0].payload["turn_id"])).canvas_revision_id
    assert new_turn["canvas_revision_id"] == str(stored)


async def test_get_turn_revision_is_none_for_a_turn_without_one(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    async with sessionmaker() as db:
        assert await get_turn_revision(db, uuid.uuid4()) is None


# --- Concurrency ---------------------------------------------------------------------------


async def test_a_save_racing_a_turn_submit_freezes_exactly_one_draft_version(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """20 races of a save and a turn submit. Each frozen revision is the whole
    canvas of one stored draft version, never a mix. A fresh session per race keeps
    the interview far from its phase limits."""
    rounds = 20
    gateways = Gateways(ok_scripts(rounds))
    outcomes: set[int] = set()
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        for i in range(rounds):
            session_id = await new_session(client)
            # Version 1: one node. Version 2: a different label, written by the racer.
            await save_canvas(sessionmaker, session_id, f"r{i} v1")
            written = {1: f"r{i} v1", 2: f"r{i} v2"}
            _, response = await asyncio.gather(
                save_canvas(sessionmaker, session_id, f"r{i} v2"), submit(client, session_id)
            )
            events = parse_sse(response.text)
            assert events[-1].event == "turn_completed"
            revision = await revision_of(sessionmaker, events[0].payload["turn_id"])
            assert labels(revision) == [written[revision.source_draft_version]]
            outcomes.add(revision.source_draft_version)
    # Not asserted: which side wins depends on scheduling. Both are valid.
    assert outcomes <= {1, 2}
