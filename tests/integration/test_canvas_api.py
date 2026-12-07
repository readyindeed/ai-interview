"""Canvas REST routes: ETag / If-Match, the D8 status table, limits and revision reads
(M04 D8, D9, D14; REA-41).

Real PostgreSQL through ``ASGITransport``. Error order of the PUT (approved on
REA-41): 413, 428, 422, then inside the transaction 404, 409 and 412.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.canvas.service import freeze
from app.config import Settings
from app.factory import create_app
from app.llm.contracts import LlmRequest, ModelConfig
from app.llm.gateway import LlmGateway
from tests.conftest import serve
from tests.integration.interview_fixtures import fake_mode
from tests.integration.test_turn_canvas import Gateways, ok_scripts, submit
from tests.integration.test_turns_api import MUTATION, new_session, parse_sse

type Maker = async_sessionmaker[AsyncSession]

SENTINEL = "SENTINEL-canvas-label-9b2e"
MAX_BODY = 256 * 1024

GRAPH: dict[str, Any] = {
    "schema_version": 1,
    "nodes": [
        {"id": "n1", "type": "client", "label": "Browser"},
        {
            "id": "n2",
            "type": "database",
            "label": "Users DB",
            "description": "Primary.\nReplicated.",
            "attributes": {"engine": "postgres"},
        },
    ],
    "edges": [
        {"id": "e1", "source": "n1", "target": "n2", "kind": "sync_request", "label": "reads"}
    ],
}
LAYOUT: dict[str, Any] = {
    "nodes": {"n1": {"x": 0, "y": -10.5}, "n2": {"x": 240, "y": 80, "w": 160, "h": 60}},
    "edges": {"e1": {"source_handle": "right", "target_handle": "left"}},
}


def canvas_body(graph: dict[str, Any] | None = None, layout: dict[str, Any] | None = None) -> Any:
    """``GRAPH`` with ``LAYOUT``; another graph gets an empty layout unless one is given."""
    if layout is None:
        layout = LAYOUT if graph is None else {"nodes": {}, "edges": {}}
    return {
        "schema_version": 1,
        "semantic_graph": GRAPH if graph is None else graph,
        "layout": layout,
    }


def one_node(label: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "nodes": [{"id": "n1", "type": "service", "label": label}],
        "edges": [],
    }


@dataclass
class CountingGateways:
    """A gateway factory that counts every gateway built. A canvas route must build none."""

    built: int = 0

    def __call__(
        self, provider: str, model_config: ModelConfig, recorder: Any, tracer: Any = None
    ) -> LlmGateway:
        self.built += 1
        raise AssertionError("no canvas route may build an LLM gateway")


@pytest.fixture
def gateways() -> CountingGateways:
    return CountingGateways()


@pytest.fixture
async def client(
    sessionmaker: Maker, test_settings: Settings, gateways: CountingGateways
) -> AsyncIterator[httpx.AsyncClient]:
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as c:
        yield c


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


def canvas_url(session_id: uuid.UUID | str) -> str:
    return f"/api/sessions/{session_id}/canvas"


async def put(
    client: httpx.AsyncClient,
    session_id: uuid.UUID | str,
    body: Any,
    if_match: str | None,
    **headers: str,
) -> httpx.Response:
    all_headers = {**MUTATION, "Content-Type": "application/json", **headers}
    if if_match is not None:
        all_headers["If-Match"] = if_match
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return await client.put(canvas_url(session_id), content=content, headers=all_headers)


def error_of(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


async def count(sessionmaker: Maker, table: str) -> int:
    assert table in {"canvas_drafts", "canvas_revisions", "llm_calls"}
    async with sessionmaker() as db:
        return int((await db.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one())  # noqa: S608


async def finish(client: httpx.AsyncClient, session_id: uuid.UUID) -> None:
    response = await client.post(
        f"/api/sessions/{session_id}/finish",
        json={"expected_state_version": 1, "confirm": True},
        headers=MUTATION,
    )
    assert response.status_code == 200


# --- GET and PUT, the happy path ---------------------------------------------------------


async def test_a_session_without_a_draft_reads_the_empty_graph_without_writing(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    session_id = await new_session(client)
    response = await client.get(canvas_url(session_id))

    assert response.status_code == 200
    assert response.headers["etag"] == '"0"'
    assert response.json() == {
        "version": 0,
        "schema_version": 1,
        "semantic_graph": {"schema_version": 1, "nodes": [], "edges": []},
        "layout": {"nodes": {}, "edges": {}},
    }
    assert await count(sessionmaker, "canvas_drafts") == 0  # M00 D6: GET never writes


async def test_save_then_get_restores_graph_and_layout(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    session_id = await new_session(client)
    saved = await put(client, session_id, canvas_body(), '"0"')

    assert saved.status_code == 200
    assert saved.json() == {"version": 1}
    assert saved.headers["etag"] == '"1"'

    loaded = await client.get(canvas_url(session_id))
    assert loaded.headers["etag"] == '"1"'
    body = loaded.json()
    assert (body["version"], body["schema_version"]) == (1, 1)
    assert body["layout"] == LAYOUT
    graph = body["semantic_graph"]
    assert [(n["id"], n["label"]) for n in graph["nodes"]] == [
        ("n1", "Browser"),
        ("n2", "Users DB"),
    ]
    assert graph["nodes"][1]["description"] == "Primary.\nReplicated."
    assert graph["nodes"][1]["attributes"] == {"engine": "postgres"}
    assert graph["edges"] == [
        {"id": "e1", "source": "n1", "target": "n2", "kind": "sync_request", "label": "reads"}
    ]

    # The loaded document saves back unchanged: GET's shape is PUT's body.
    again = await put(
        client,
        session_id,
        {k: body[k] for k in ("schema_version", "semantic_graph", "layout")},
        loaded.headers["etag"],
    )
    assert again.json() == {"version": 2}

    (first, second) = logged(caplog, "canvas_saved")
    assert first == {
        **first,
        "session_id": str(session_id),
        "version": 1,
        "node_count": 2,
        "edge_count": 1,
    }
    assert first["bytes"] == len(json.dumps(canvas_body()).encode())
    assert second["version"] == 2


async def test_the_etag_tracks_the_version_across_saves(client: httpx.AsyncClient) -> None:
    session_id = await new_session(client)
    etag = '"0"'
    for i in range(3):
        response = await put(client, session_id, canvas_body(one_node(f"v{i}")), etag)
        assert response.status_code == 200
        etag = response.headers["etag"]
    assert etag == '"3"'
    loaded = await client.get(canvas_url(session_id))
    assert loaded.json()["semantic_graph"]["nodes"][0]["label"] == "v2"


# --- 412 and 428 ---------------------------------------------------------------------------


async def test_a_stale_if_match_is_412_with_the_current_etag(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    session_id = await new_session(client)
    await put(client, session_id, canvas_body(one_node("first")), '"0"')
    for stale in ('"0"', '"2"', '"99"'):
        response = await put(client, session_id, canvas_body(one_node("lost")), stale)
        assert error_of(response) == (412, "stale_canvas_write")
        assert response.headers["etag"] == '"1"'
    loaded = await client.get(canvas_url(session_id))
    assert loaded.json()["semantic_graph"]["nodes"][0]["label"] == "first"


@pytest.mark.parametrize("if_match", ["*", 'W/"0"', 'W/"1"', "1", '"1", "2"', '"01"'])
async def test_star_weak_and_malformed_if_match_are_412(
    client: httpx.AsyncClient, if_match: str
) -> None:
    session_id = await new_session(client)
    await put(client, session_id, canvas_body(), '"0"')
    response = await put(client, session_id, canvas_body(one_node("x")), if_match)
    assert error_of(response) == (412, "stale_canvas_write")
    assert response.headers["etag"] == '"1"'


async def test_a_mismatch_on_a_session_without_a_draft_creates_no_row(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    session_id = await new_session(client)
    for if_match in ('"1"', "*", 'W/"0"'):
        response = await put(client, session_id, canvas_body(), if_match)
        assert error_of(response) == (412, "stale_canvas_write")
        assert response.headers["etag"] == '"0"'
    assert await count(sessionmaker, "canvas_drafts") == 0


async def test_a_missing_if_match_is_428(client: httpx.AsyncClient, sessionmaker: Maker) -> None:
    session_id = await new_session(client)
    response = await put(client, session_id, canvas_body(), None)
    assert error_of(response) == (428, "precondition_required")
    assert await count(sessionmaker, "canvas_drafts") == 0


async def test_two_parallel_puts_with_one_if_match_have_one_winner(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    """Repeated, from a missing row (``"0"``) and from an existing one."""
    for round_no in range(5):
        session_id = await new_session(client)
        etag = '"0"'
        if round_no % 2:
            etag = (await put(client, session_id, canvas_body(one_node("base")), etag)).headers[
                "etag"
            ]
        a, b = await asyncio.gather(
            put(client, session_id, canvas_body(one_node("A")), etag),
            put(client, session_id, canvas_body(one_node("B")), etag),
        )
        assert sorted([a.status_code, b.status_code]) == [200, 412]
        winner, loser = (a, b) if a.status_code == 200 else (b, a)
        winner_label = "A" if winner is a else "B"
        assert loser.headers["etag"] == winner.headers["etag"]
        loaded = (await client.get(canvas_url(session_id))).json()
        assert loaded["semantic_graph"]["nodes"][0]["label"] == winner_label
        assert f'"{loaded["version"]}"' == winner.headers["etag"]


# --- 422 -----------------------------------------------------------------------------------


async def test_an_invalid_graph_is_422_with_paths_and_codes_only(
    client: httpx.AsyncClient, sessionmaker: Maker, caplog: pytest.LogCaptureFixture
) -> None:
    session_id = await new_session(client)
    graph = {
        "schema_version": 1,
        "nodes": [
            {"id": "n1", "type": "service", "label": SENTINEL + "\n"},
            {"id": "n2", "type": "service", "label": SENTINEL, "description": SENTINEL},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n9", "kind": "data_flow"}],
    }
    layout = {"nodes": {"n1": {"x": 1e9, "y": 0}}, "edges": {}}
    response = await put(client, session_id, canvas_body(graph, layout), '"0"')

    assert error_of(response) == (422, "invalid_canvas_graph")
    details = response.json()["error"]["details"]
    assert {"path": "semantic_graph.nodes[0].label", "code": "newline_not_allowed"} in details
    assert {"path": "layout.nodes.n1.x", "code": "out_of_range"} in details
    assert SENTINEL not in response.text
    assert SENTINEL not in caplog.text
    assert all(SENTINEL not in repr(record.msg) for record in caplog.records)
    assert await count(sessionmaker, "canvas_drafts") == 0
    assert logged(caplog, "canvas_saved") == []


async def test_a_reference_error_reports_the_t01_path(client: httpx.AsyncClient) -> None:
    session_id = await new_session(client)
    graph = {**GRAPH, "edges": [{"id": "e1", "source": "n1", "target": "n7", "kind": "data_flow"}]}
    response = await put(client, session_id, canvas_body(graph, {"nodes": {}, "edges": {}}), '"0"')
    assert error_of(response) == (422, "invalid_canvas_graph")
    assert response.json()["error"]["details"] == [
        {"path": "semantic_graph.edges[0].target", "code": "unknown_node_ref"}
    ]


@pytest.mark.parametrize(
    ("raw", "details"),
    [
        (b"{not json", [{"path": "", "code": "invalid_json"}]),
        (b"[]", [{"path": "", "code": "invalid_type"}]),
        (
            json.dumps({"semantic_graph": GRAPH, "layout": LAYOUT}).encode(),
            [{"path": "schema_version", "code": "missing_field"}],
        ),
        (
            json.dumps({**canvas_body(), SENTINEL: 1}).encode(),
            [{"path": "*", "code": "unknown_field"}],
        ),
    ],
)
async def test_a_malformed_body_is_invalid_canvas_graph_not_validation_error(
    client: httpx.AsyncClient, raw: bytes, details: list[dict[str, str]]
) -> None:
    session_id = await new_session(client)
    response = await put(client, session_id, raw, '"0"')
    assert error_of(response) == (422, "invalid_canvas_graph")
    assert response.json()["error"]["details"] == details
    assert SENTINEL not in response.text


async def test_an_invalid_body_comes_before_the_session_checks(
    client: httpx.AsyncClient,
) -> None:
    response = await put(client, uuid.uuid4(), b"{", '"0"')
    assert error_of(response) == (422, "invalid_canvas_graph")


# --- 413 -----------------------------------------------------------------------------------


def padded_body(size: int) -> bytes:
    """A valid canvas body of exactly ``size`` bytes (JSON whitespace as padding)."""
    raw = json.dumps(canvas_body()).encode()
    assert len(raw) <= size
    return raw + b" " * (size - len(raw))


async def test_a_body_of_exactly_256_kib_is_accepted(client: httpx.AsyncClient) -> None:
    session_id = await new_session(client)
    response = await put(client, session_id, padded_body(MAX_BODY), '"0"')
    assert response.status_code == 200


async def test_a_body_over_256_kib_is_413(client: httpx.AsyncClient, sessionmaker: Maker) -> None:
    session_id = await new_session(client)
    response = await put(client, session_id, padded_body(MAX_BODY + 1), '"0"')
    assert error_of(response) == (413, "payload_too_large")
    assert await count(sessionmaker, "canvas_drafts") == 0


async def test_the_size_limit_counts_bytes_without_trusting_content_length(
    client: httpx.AsyncClient,
) -> None:
    """A chunked body has no ``Content-Length``; the bytes are counted while read."""
    session_id = await new_session(client)

    async def chunks() -> AsyncIterator[bytes]:
        yield b'{"schema_version": 1, "semantic_graph": '
        for _ in range(300):
            yield b" " * 1024

    response = await client.put(
        canvas_url(session_id),
        content=chunks(),
        headers={**MUTATION, "Content-Type": "application/json", "If-Match": '"0"'},
    )
    assert error_of(response) == (413, "payload_too_large")


async def test_the_size_limit_comes_before_if_match_and_parsing(
    client: httpx.AsyncClient,
) -> None:
    response = await put(client, uuid.uuid4(), b"x" * (MAX_BODY + 1), None)
    assert error_of(response) == (413, "payload_too_large")


# --- 404 and 409 ---------------------------------------------------------------------------


async def test_an_unknown_session_is_404(client: httpx.AsyncClient) -> None:
    unknown = uuid.uuid4()
    assert error_of(await client.get(canvas_url(unknown))) == (404, "not_found")
    assert error_of(await put(client, unknown, canvas_body(), '"0"')) == (404, "not_found")
    revision = await client.get(f"{canvas_url(unknown)}/revisions/{uuid.uuid4()}")
    assert error_of(revision) == (404, "not_found")


async def test_a_completed_session_refuses_puts_and_still_reads(
    client: httpx.AsyncClient,
) -> None:
    session_id = await new_session(client)
    await put(client, session_id, canvas_body(), '"0"')
    await finish(client, session_id)

    response = await put(client, session_id, canvas_body(one_node("late")), '"1"')
    assert error_of(response) == (409, "session_completed")
    loaded = await client.get(canvas_url(session_id))
    assert loaded.status_code == 200
    assert loaded.headers["etag"] == '"1"'
    assert loaded.json()["semantic_graph"]["nodes"][0]["label"] == "Browser"


async def test_a_paused_session_can_be_edited(client: httpx.AsyncClient) -> None:
    session_id = await new_session(client)
    paused = await client.post(
        f"/api/sessions/{session_id}/pause", json={"expected_state_version": 1}, headers=MUTATION
    )
    assert paused.status_code == 200
    assert (await put(client, session_id, canvas_body(), '"0"')).status_code == 200


async def test_a_session_with_a_running_turn_can_be_edited(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    saved: list[httpx.Response] = []
    holder: dict[str, httpx.AsyncClient] = {}

    async def edit_mid_turn(request: LlmRequest) -> None:
        session_id = request.correlation.session_id
        assert session_id is not None
        saved.append(await put(holder["client"], session_id, canvas_body(), '"0"'))

    gateways = Gateways(ok_scripts(1), hook=edit_mid_turn)
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        holder["client"] = client
        session_id = await new_session(client)
        events = parse_sse((await submit(client, session_id)).text)

    assert events[-1].event == "turn_completed"
    assert [r.status_code for r in saved] == [200]


# --- revisions -----------------------------------------------------------------------------


async def freeze_now(sessionmaker: Maker, session_id: uuid.UUID) -> uuid.UUID:
    async with sessionmaker() as db, db.begin():
        return (await freeze(db, session_id, "turn_submission")).revision_id


async def test_a_frozen_revision_is_returned(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    session_id = await new_session(client)
    await put(client, session_id, canvas_body(), '"0"')
    revision_id = await freeze_now(sessionmaker, session_id)
    # A later edit changes only the draft.
    await put(client, session_id, canvas_body(one_node("later")), '"1"')

    response = await client.get(f"{canvas_url(session_id)}/revisions/{revision_id}")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"id", "revision_no", "reason", "created_at", "semantic_graph", "layout"}
    assert (body["id"], body["revision_no"], body["reason"]) == (
        str(revision_id),
        1,
        "turn_submission",
    )
    assert body["created_at"]
    assert [n["label"] for n in body["semantic_graph"]["nodes"]] == ["Browser", "Users DB"]
    assert body["layout"] == LAYOUT


async def test_another_sessions_revision_is_404(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    owner = await new_session(client)
    other = await new_session(client)
    revision_id = await freeze_now(sessionmaker, owner)
    response = await client.get(f"{canvas_url(other)}/revisions/{revision_id}")
    assert error_of(response) == (404, "not_found")
    unknown = await client.get(f"{canvas_url(owner)}/revisions/{uuid.uuid4()}")
    assert error_of(unknown) == (404, "not_found")


# --- security and inference ----------------------------------------------------------------


async def test_put_without_the_app_header_is_csrf_rejected(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    session_id = await new_session(client)
    response = await client.put(
        canvas_url(session_id),
        json=canvas_body(),
        headers={"Origin": "http://127.0.0.1:8000", "If-Match": '"0"'},
    )
    assert error_of(response) == (403, "csrf_rejected")
    assert await count(sessionmaker, "canvas_drafts") == 0


async def test_put_with_a_foreign_origin_is_rejected(
    client: httpx.AsyncClient, sessionmaker: Maker
) -> None:
    session_id = await new_session(client)
    response = await put(client, session_id, canvas_body(), '"0"', Origin="http://evil.example")
    assert error_of(response) == (403, "forbidden_origin")
    assert await count(sessionmaker, "canvas_drafts") == 0


async def test_put_with_a_form_content_type_is_csrf_rejected(
    client: httpx.AsyncClient,
) -> None:
    session_id = await new_session(client)
    response = await put(client, session_id, canvas_body(), '"0"', **{"Content-Type": "text/plain"})
    assert error_of(response) == (403, "csrf_rejected")


async def test_twenty_saves_make_no_llm_call(
    client: httpx.AsyncClient, sessionmaker: Maker, gateways: CountingGateways
) -> None:
    session_id = await new_session(client)
    etag = '"0"'
    for i in range(20):
        response = await put(client, session_id, canvas_body(one_node(f"v{i}")), etag)
        assert response.status_code == 200
        etag = response.headers["etag"]
    await client.get(canvas_url(session_id))

    assert etag == '"20"'
    assert gateways.built == 0
    assert await count(sessionmaker, "llm_calls") == 0
