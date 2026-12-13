"""Turn routes over SSE (REA-66, M01 D6/D7/D8/D10/D16), keyless in fake mode.

Each test builds the app with a gateway factory that plays a scripted
``FakeLlmAdapter`` per turn and keeps the adapters, so tests can assert on the
requests the "provider" received.

Since M02 (REA-19) the routes run the decision-first workflow: every turn makes
a structured decision call (the fake's demo decision unless a test scripts one,
with no usage: unknown) and then the streamed response that the script plays.
These tests keep their M01 subject, the transport, persistence and failure
rules; ``test_decision_first_api`` covers what is new.
"""

import asyncio
import json
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.loader import CANARY_PATTERN
from app.factory import create_app
from app.interview import baseline, service, turn_commit
from app.interview.models import InterviewSession, Message, Turn
from app.llm.contracts import ChatMessage, ModelConfig, StreamEnd, TextDelta
from app.llm.errors import AdapterError
from app.llm.fake import (
    DEMO_ANSWER,
    FakeLlmAdapter,
    FakePause,
    FakeStream,
    ScriptEntry,
    load_stream_fixture,
)
from app.llm.gateway import LlmGateway
from app.observability.models import ToolExecution
from tests.conftest import serve
from tests.content_fixtures import SCENARIO_ID
from tests.integration.interview_fixtures import fake_mode

type Maker = async_sessionmaker[AsyncSession]

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "llm_streams"
MUTATION = {"Origin": "http://127.0.0.1:8000", "X-App-Request": "1"}
TERMINAL = {"turn_completed", "error"}


def fixture(name: str) -> list[ScriptEntry]:
    return load_stream_fixture(FIXTURES / f"{name}.yaml")


@dataclass
class ScriptedGateways:
    """A gateway factory: each turn attempt gets a fake adapter with the next script."""

    scripts: list[list[ScriptEntry]]
    fits_context: bool | None = None
    adapters: list[FakeLlmAdapter] = field(default_factory=list)

    def __call__(
        self, provider: str, model_config: ModelConfig, recorder: Any, tracer: Any = None
    ) -> LlmGateway:
        adapter = FakeLlmAdapter(
            provider, script=self.scripts.pop(0), fits_context=self.fits_context
        )
        self.adapters.append(adapter)
        return LlmGateway(provider, adapter, model_config=model_config, recorder=recorder)


@dataclass
class Sse:
    event: str
    id: str
    payload: dict[str, Any]


def parse_sse(body: str) -> list[Sse]:
    events = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, list[str]] = {}
        for line in block.split("\n"):
            if not line or line.startswith(":"):
                continue  # keep-alive comments
            name, _, value = line.partition(": ")
            fields.setdefault(name, []).append(value)
        if fields:
            events.append(
                Sse(fields["event"][0], fields["id"][0], json.loads("\n".join(fields["data"])))
            )
    return events


def app_with(test_settings: Settings, gateways: ScriptedGateways) -> FastAPI:
    return create_app(fake_mode(test_settings), gateway_factory=gateways)


async def new_session(client: httpx.AsyncClient, provider: str = "openai") -> uuid.UUID:
    created = await client.post(
        "/api/sessions", json={"scenario_id": SCENARIO_ID, "provider": provider}, headers=MUTATION
    )
    assert created.status_code == 201
    return uuid.UUID(created.json()["id"])


async def post_turn(
    client: httpx.AsyncClient,
    session_id: uuid.UUID,
    content: str = "I would start with the requirements.",
    client_turn_id: uuid.UUID | None = None,
) -> httpx.Response:
    return await client.post(
        f"/api/sessions/{session_id}/turns",
        json={"client_turn_id": str(client_turn_id or uuid.uuid4()), "content": content},
        headers=MUTATION,
    )


async def post_retry(
    client: httpx.AsyncClient, session_id: uuid.UUID, turn_id: str
) -> httpx.Response:
    return await client.post(f"/api/sessions/{session_id}/turns/{turn_id}/retry", headers=MUTATION)


def assert_well_ordered(events: list[Sse]) -> None:
    """D8, M02 D11: turn_started, decision_started, response_started, deltas,
    usage, then on success phase_changed? and session_state, exactly one
    terminal; seq 1, 2, 3, ...

    The post-commit events (REA-23) come only on a completed turn: a stream
    that ends with ``error`` never carries them, and a completed one always
    carries exactly one ``session_state``.
    """
    types = [e.event for e in events]
    assert types[0] == "turn_started"
    assert types[-1] in TERMINAL
    assert sum(t in TERMINAL for t in types) == 1
    rank = {
        "turn_started": 0,
        "decision_started": 1,
        "response_started": 2,
        "message_delta": 3,
        "usage_updated": 4,
        "phase_changed": 5,
        "session_state": 6,
        "turn_completed": 7,
        "error": 7,
    }
    assert [rank[t] for t in types] == sorted(rank[t] for t in types)
    if types[-1] == "turn_completed":
        assert types.count("session_state") == 1 and types.count("phase_changed") <= 1
    else:
        assert "session_state" not in types and "phase_changed" not in types
    seqs = [e.payload["seq"] for e in events]
    assert seqs == list(range(1, len(events) + 1))
    for e in events:
        assert e.event == e.payload["type"]
        assert e.id == str(e.payload["seq"])
        assert set(e.payload) == {"type", "seq", "turn_id", "data"}
    assert len({e.payload["turn_id"] for e in events}) == 1


def untagged(content: str) -> str:
    """A candidate message's text, without its ``<candidate_message>`` tag (M02 D10)."""
    match = re.fullmatch(r'<candidate_message id="[0-9a-f-]{36}">(.*)</candidate_message>', content)
    assert match is not None, content
    return match.group(1)


async def turn_row(sessionmaker: Maker, turn_id: str) -> Turn:
    async with sessionmaker() as db:
        return (await db.execute(select(Turn).where(Turn.id == uuid.UUID(turn_id)))).scalar_one()


async def messages_of(sessionmaker: Maker, turn_id: str) -> list[tuple[str, str]]:
    async with sessionmaker() as db:
        rows = await db.execute(
            select(Message.role, Message.content).where(Message.turn_id == uuid.UUID(turn_id))
        )
        return sorted((role, content) for role, content in rows)


# --- Success --------------------------------------------------------------------


async def test_a_turn_streams_ordered_events_and_commits_the_reply(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = ScriptedGateways([fixture("baseline_ok")])
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
        response = await post_turn(client, session_id)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(response.text)
    assert_well_ordered(events)
    assert [e.event for e in events] == [
        "turn_started",
        "decision_started",
        "response_started",
        "message_delta",
        "message_delta",
        "usage_updated",
        "usage_updated",
        "session_state",
        "turn_completed",
    ]
    # The first usage event is the decision call's (the demo decision reports none).
    started, decision_usage, usage, completed = events[0], events[5], events[6], events[8]
    assert decision_usage.payload["data"]["call"]["input_tokens"] is None
    assert started.payload["data"] == {"session_id": str(session_id), "attempt": 1}
    reply = "".join(e.payload["data"]["text"] for e in events if e.event == "message_delta")
    call = usage.payload["data"]["call"]
    assert (call["input_tokens"], call["output_tokens"]) == (412, 15)
    assert call["estimated_cost_usd"] is None  # the fixture has no pricing: unknown (D13)
    uuid.UUID(call["llm_call_id"])
    # No cached count and no price: the totals say they are incomplete (REA-74).
    assert usage.payload["data"]["session_totals"] == {
        "input_tokens": 412,
        "output_tokens": 15,
        "cached_input_tokens": 0,
        "estimated_cost_usd": 0.0,
        "incomplete": True,
    }

    turn_id = started.payload["turn_id"]
    turn = await turn_row(sessionmaker, turn_id)
    assert (turn.status, turn.error_code, turn.attempt_count) == ("completed", None, 1)
    assert turn.workflow_version == "decision-first@6"
    async with sessionmaker() as db:
        assistant = (
            await db.execute(
                select(Message).where(Message.turn_id == turn.id, Message.role == "assistant")
            )
        ).scalar_one()
    assert assistant.content == reply
    assert completed.payload["data"] == {
        "assistant_message_id": str(assistant.id),
        "state_version": 2,
    }

    # What the provider received for the streamed reply: the session's provider
    # and balanced model, the response prompt, and the candidate text in the user
    # role only (tagged as data, M02 D10).
    (request,) = gateways.adapters[0].requests
    assert (request.provider, request.model, request.profile) == (
        "openai",
        "gpt-5.4-mini",
        "balanced",
    )
    assert (request.task, request.max_output_tokens) == ("response", 1024)
    assert request.prompt_ref.prompt_id == "response"
    assert request.correlation.session_id == session_id
    assert str(request.correlation.turn_id) == turn_id
    assert [m.role for m in request.messages] == ["system", "user"]
    assert untagged(request.messages[1].content) == "I would start with the requirements."


async def test_the_next_turn_sees_the_completed_history(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = ScriptedGateways([[FakeStream.ok("first reply")], [FakeStream.ok("second")]])
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
        await post_turn(client, session_id, "one")
        await post_turn(client, session_id, "two")

    # The decision call of the second turn sees the whole history (M02: the full
    # transcript), candidate text tagged as data.
    def history(messages: list[ChatMessage]) -> list[tuple[str, str]]:
        return [
            (m.role, untagged(m.content) if m.role == "user" else m.content) for m in messages[1:]
        ]

    expected = [("user", "one"), ("assistant", "first reply"), ("user", "two")]
    second, _ = gateways.adapters[1].structured_requests[0]
    assert history(second.messages) == expected
    # The response call sees the current phase's messages: the same two turns here.
    assert history(gateways.adapters[1].requests[0].messages) == expected


# --- Failure and retry ----------------------------------------------------------


async def test_a_stream_that_fails_after_text_ends_with_stream_interrupted(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = ScriptedGateways([fixture("interrupted")])
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id)).text)

    assert_well_ordered(events)
    assert [e.event for e in events] == [
        "turn_started",
        "decision_started",
        "response_started",
        "message_delta",
        "usage_updated",
        "usage_updated",
        "error",
    ]
    assert events[-1].payload["data"] == {
        "code": "stream_interrupted",
        "message": events[-1].payload["data"]["message"],
        "retryable": True,
        "user_action": "retry",
    }
    turn_id = events[0].payload["turn_id"]
    turn = await turn_row(sessionmaker, turn_id)
    assert (turn.status, turn.error_code) == ("failed", "stream_interrupted")
    # The candidate message stays; the partial reply is discarded.
    assert await messages_of(sessionmaker, turn_id) == [
        ("candidate", "I would start with the requirements.")
    ]


async def test_retry_reuses_the_candidate_message_provider_and_model(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = ScriptedGateways([fixture("interrupted"), fixture("baseline_ok")])
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
        failed = parse_sse((await post_turn(client, session_id)).text)
        turn_id = failed[0].payload["turn_id"]
        retried = await post_retry(client, session_id, turn_id)

    assert retried.status_code == 200
    events = parse_sse(retried.text)
    assert_well_ordered(events)
    assert events[0].payload["turn_id"] == turn_id
    assert events[0].payload["data"]["attempt"] == 2
    assert events[-1].event == "turn_completed"

    first, second = (adapter.requests[0] for adapter in gateways.adapters)
    assert (second.provider, second.model) == (first.provider, first.model)
    assert second.messages == first.messages
    turn = await turn_row(sessionmaker, turn_id)
    assert (turn.status, turn.attempt_count, turn.error_code) == ("completed", 2, None)
    async with sessionmaker() as db:
        candidates = (
            await db.execute(
                select(func.count()).select_from(Message).where(Message.role == "candidate")
            )
        ).scalar_one()
    assert candidates == 1


@pytest.mark.parametrize(
    ("code", "retryable", "user_action"),
    [
        ("provider_auth_failed", False, "configure_key"),
        ("provider_quota_exhausted", False, "check_provider_account"),
        ("content_policy", False, "edit_input"),
        ("provider_rate_limited", True, "wait_and_retry"),
    ],
)
async def test_a_provider_refusal_becomes_an_error_event(
    sessionmaker: Maker, test_settings: Settings, code: str, retryable: bool, user_action: str
) -> None:
    refusal = AdapterError("scripted", code=code)  # type: ignore[arg-type]  # not transient
    gateways = ScriptedGateways([[refusal]])
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id)).text)

    assert_well_ordered(events)
    assert [e.event for e in events] == [
        "turn_started",
        "decision_started",
        "response_started",
        "usage_updated",
        "usage_updated",
        "error",
    ]
    error = events[-1].payload["data"]
    assert (error["code"], error["retryable"], error["user_action"]) == (
        code,
        retryable,
        user_action,
    )
    turn = await turn_row(sessionmaker, events[0].payload["turn_id"])
    assert (turn.status, turn.error_code) == ("failed", code)


async def test_a_context_that_does_not_fit_is_refused_before_any_call(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = ScriptedGateways([[FakeStream.ok("never")]], fits_context=False)
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id)).text)

    # The decision call's fit check refuses it first (M02: both calls are checked).
    assert [e.event for e in events] == ["turn_started", "decision_started", "error"]
    error = events[-1].payload["data"]
    assert (error["code"], error["user_action"]) == ("context_too_large", "edit_input")
    assert gateways.adapters[0].requests == ()
    assert gateways.adapters[0].structured_requests == ()


async def test_a_failing_commit_yields_error_not_turn_completed(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken_commit(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(turn_commit, "commit_turn", broken_commit)
    gateways = ScriptedGateways([fixture("baseline_ok")])
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id)).text)

    assert_well_ordered(events)
    assert events[-1].event == "error"
    assert events[-1].payload["data"]["code"] == "internal_error"
    turn_id = events[0].payload["turn_id"]
    turn = await turn_row(sessionmaker, turn_id)
    assert (turn.status, turn.error_code) == ("failed", "internal_error")
    assert [role for role, _ in await messages_of(sessionmaker, turn_id)] == ["candidate"]


async def test_an_empty_answer_is_not_committed(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = ScriptedGateways([[FakeStream((StreamEnd(finish_reason="stop"),))]])
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id)).text)

    assert events[-1].event == "error"
    turn_id = events[0].payload["turn_id"]
    assert (await turn_row(sessionmaker, turn_id)).status == "failed"
    assert [role for role, _ in await messages_of(sessionmaker, turn_id)] == ["candidate"]


# --- Pre-stream errors (JSON, D7) ---------------------------------------------------


async def test_pre_stream_errors_are_json_with_d7_status_codes(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = ScriptedGateways([fixture("baseline_ok"), fixture("interrupted")])
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)

        async def code_of(response: httpx.Response) -> tuple[int, str]:
            assert response.headers["content-type"].startswith("application/json")
            return response.status_code, response.json()["error"]["code"]

        assert await code_of(await post_turn(client, uuid.uuid4())) == (404, "session_not_found")
        assert await code_of(await post_turn(client, session_id, "   ")) == (
            422,
            "validation_error",
        )
        assert await code_of(await post_turn(client, session_id, "x" * 8001)) == (
            422,
            "validation_error",
        )
        # Text PostgreSQL cannot store is refused before Tx1, not a 500 (REA-111).
        # json.dumps escapes both as \uXXXX, as a browser's JSON.stringify would.
        for unstorable in ("shard by user\x00id", "lone \ud800 surrogate"):
            body = json.dumps({"client_turn_id": str(uuid.uuid4()), "content": unstorable})
            response = await client.post(
                f"/api/sessions/{session_id}/turns",
                content=body,
                headers={**MUTATION, "content-type": "application/json"},
            )
            assert await code_of(response) == (422, "validation_error")

        done_id = uuid.uuid4()
        ok = parse_sse((await post_turn(client, session_id, "hi", done_id)).text)
        assert ok[-1].event == "turn_completed"
        assert await code_of(await post_turn(client, session_id, "hi", done_id)) == (
            409,
            "turn_already_completed",
        )
        assert await code_of(await post_turn(client, session_id, "other", done_id)) == (
            422,
            "idempotency_conflict",
        )
        assert await code_of(await post_retry(client, session_id, ok[0].payload["turn_id"])) == (
            409,
            "turn_already_completed",
        )

        failed_id = uuid.uuid4()
        failed = parse_sse((await post_turn(client, session_id, "again", failed_id)).text)
        assert failed[-1].event == "error"
        assert await code_of(await post_turn(client, session_id, "again", failed_id)) == (
            409,
            "turn_retry_required",
        )

        # A turn left running by someone else keeps the session busy.
        await service.begin_turn(
            sessionmaker, session_id=session_id, client_turn_id=uuid.uuid4(), content="busy"
        )
        assert await code_of(await post_turn(client, session_id)) == (409, "turn_in_progress")
        # Spec §11: a running turn answers before the turn's own codes.
        assert await code_of(
            await post_retry(client, session_id, failed[0].payload["turn_id"])
        ) == (409, "turn_in_progress")


async def test_unknown_body_fields_are_rejected(
    test_settings: Settings, sessionmaker: Maker
) -> None:
    async with serve(app_with(test_settings, ScriptedGateways([]))) as client:
        session_id = await new_session(client)
        response = await client.post(
            f"/api/sessions/{session_id}/turns",
            json={"client_turn_id": str(uuid.uuid4()), "content": "hi", "role": "system"},
            headers=MUTATION,
        )
    assert response.status_code == 422


# --- Leaks ------------------------------------------------------------------------


def _prompt_lines() -> Iterator[str]:
    for line in baseline.system_prompt().splitlines():
        if len(line.strip()) >= 20:
            yield line.strip()


async def test_no_event_or_body_contains_the_prompt_or_the_canary(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = ScriptedGateways(
        [fixture("baseline_ok"), fixture("interrupted"), fixture("baseline_ok")]
    )
    bodies: list[str] = []
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
        bodies.append((await post_turn(client, session_id)).text)
        failed = await post_turn(client, session_id)
        bodies.append(failed.text)
        bodies.append(
            (
                await post_retry(client, session_id, parse_sse(failed.text)[0].payload["turn_id"])
            ).text
        )
        bodies.append((await post_turn(client, session_id, "")).text)
        bodies.append((await client.get(f"/api/sessions/{session_id}")).text)

    prompt_lines = list(_prompt_lines())
    assert prompt_lines, "the prompt has no line long enough to check"
    for body in bodies:
        assert not CANARY_PATTERN.search(body)
        assert baseline.system_prompt().strip() not in body
        for line in prompt_lines:
            assert line not in body
    for adapter in gateways.adapters:
        for request in adapter.requests:
            assert not CANARY_PATTERN.search(request.model_dump_json())


# --- Disconnect --------------------------------------------------------------------


async def _stream_then_disconnect(app: FastAPI, path: str, body: dict[str, str]) -> bytes:
    """Drive the app as uvicorn does (ASGI spec 2.3): the client goes away after
    the first ``message_delta``. httpx's ASGITransport cannot do this."""
    raw = json.dumps(body).encode()
    gone = asyncio.Event()
    received = bytearray()
    body_sent = False

    async def receive() -> dict[str, Any]:
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.body":
            received.extend(message.get("body", b""))
            if b"event: message_delta" in received:
                gone.set()

    headers = [
        (b"host", b"127.0.0.1:8000"),
        (b"origin", b"http://127.0.0.1:8000"),
        (b"x-app-request", b"1"),
        (b"content-type", b"application/json"),
        (b"content-length", str(len(raw)).encode()),
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
        "state": {},
    }
    await asyncio.wait_for(app(scope, receive, send), timeout=10)
    return bytes(received)


async def _wait_until_not_running(sessionmaker: Maker, turn_id: str) -> Turn:
    """The cancel write is shielded and may finish just after the response ends."""
    for _ in range(100):
        turn = await turn_row(sessionmaker, turn_id)
        if turn.status != "running":
            return turn
        await asyncio.sleep(0.02)
    return turn


async def test_a_client_disconnect_cancels_the_turn(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    slow = FakeStream((TextDelta(text="Hello"), FakePause(30), TextDelta(text="never")))
    gateways = ScriptedGateways([[slow]])
    app = app_with(test_settings, gateways)
    async with serve(app) as client:
        session_id = await new_session(client)
        received = await _stream_then_disconnect(
            app,
            f"/api/sessions/{session_id}/turns",
            {"client_turn_id": str(uuid.uuid4()), "content": "please wait"},
        )
    events = parse_sse(received.decode())
    assert [e.event for e in events] == [
        "turn_started",
        "decision_started",
        "response_started",
        "message_delta",
    ]
    turn_id = events[0].payload["turn_id"]

    turn = await _wait_until_not_running(sessionmaker, turn_id)
    assert (turn.status, turn.error_code) == ("cancelled", "cancelled_by_client")
    assert await messages_of(sessionmaker, turn_id) == [("candidate", "please wait")]
    # The provider stream was closed, not left running for 30 s.
    for _ in range(100):
        if gateways.adapters[0].closed_streams == 1:
            break
        await asyncio.sleep(0.02)
    assert gateways.adapters[0].closed_streams == 1


async def test_the_default_factory_in_fake_mode_streams_the_demo_answer(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    # What Compose and the browser E2E run: fake mode, no injected factory, no key.
    async with serve(create_app(fake_mode(test_settings))) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id)).text)
    assert_well_ordered(events)
    assert events[-1].event == "turn_completed"
    reply = "".join(e.payload["data"]["text"] for e in events if e.event == "message_delta")
    assert reply == DEMO_ANSWER
    usages = [e.payload["data"]["call"] for e in events if e.event == "usage_updated"]
    # The demo decision and the demo answer report no usage: unknown, not zero.
    assert [u["input_tokens"] for u in usages] == [None, None]


# --- Review fixes (REA-66 review) ---------------------------------------------------


async def test_closing_the_stream_right_after_turn_started_cancels_the_turn(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = ScriptedGateways([fixture("baseline_ok")])
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
    begun = await service.begin_turn(
        sessionmaker, session_id=session_id, client_turn_id=uuid.uuid4(), content="hi"
    )
    config = await service.load_llm_config(sessionmaker, session_id)
    stream = baseline.run_turn(
        sessionmaker,
        gateway_factory=gateways,
        provider=config.provider,
        model_config=config.model_config,
        begun=begun,
    )
    first = await anext(stream)
    assert first.type == "turn_started"
    await stream.aclose()  # the client went away while turn_started was being sent

    turn = await _wait_until_not_running(sessionmaker, str(begun.turn.id))
    assert (turn.status, turn.error_code) == ("cancelled", "cancelled_by_client")


async def test_a_config_failure_never_leaves_a_running_turn(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateways = ScriptedGateways([fixture("baseline_ok")])
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
        original = service.load_llm_config

        async def broken(*args: object, **kwargs: object) -> None:
            raise RuntimeError("the database went away")

        monkeypatch.setattr(service, "load_llm_config", broken)
        failed = await post_turn(client, session_id)
        monkeypatch.setattr(service, "load_llm_config", original)
        assert failed.status_code == 500
        assert failed.json()["error"]["code"] == "internal_error"
        async with sessionmaker() as db:
            running = (
                await db.execute(
                    select(func.count()).select_from(Turn).where(Turn.status == "running")
                )
            ).scalar_one()
        assert running == 0
        # The session is not left busy: the next turn goes through.
        events = parse_sse((await post_turn(client, session_id)).text)
    assert events[-1].event == "turn_completed"


@pytest.mark.parametrize("script", ["baseline_ok", "interrupted"])
async def test_a_failing_failure_write_still_ends_with_one_error_event(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(turn_commit, "commit_turn", broken)
    monkeypatch.setattr(service, "fail_turn", broken)
    gateways = ScriptedGateways([fixture(script)])
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
        response = await post_turn(client, session_id)

    assert response.status_code == 200
    events = parse_sse(response.text)
    assert_well_ordered(events)
    expected = "internal_error" if script == "baseline_ok" else "stream_interrupted"
    assert events[-1].payload["data"]["code"] == expected


@pytest.mark.parametrize("route", ["new", "retry"])
async def test_closing_the_route_dependency_cancels_the_turn_at_once(
    sessionmaker: Maker,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    """Cleanup is tied to the request's end, not to the event loop's
    async-generator finalizer (REA-66 review)."""
    from starlette.requests import Request

    from app.interview import router

    cancelled: list[uuid.UUID] = []
    real_cancel = service.cancel_turn

    async def spy(maker: Maker, *, turn_id: uuid.UUID, attempt: int) -> None:
        cancelled.append(turn_id)
        await real_cancel(maker, turn_id=turn_id, attempt=attempt)

    monkeypatch.setattr(service, "cancel_turn", spy)
    gateways = ScriptedGateways([fixture("interrupted"), fixture("baseline_ok")])
    app = app_with(test_settings, gateways)
    async with serve(app) as client:
        session_id = await new_session(client)
        request = Request({"type": "http", "app": app, "headers": []})
        if route == "new":
            body = router.PostTurnBody(client_turn_id=uuid.uuid4(), content="hi")
            dependency = router._new_turn(session_id, body, request)
        else:
            failed = parse_sse((await post_turn(client, session_id)).text)
            turn_id = uuid.UUID(failed[0].payload["turn_id"])
            dependency = router._retry_turn(session_id, turn_id, request)

        stream = await anext(dependency)
        first = await anext(stream)
        assert first.type == "turn_started"
        await dependency.aclose()  # what FastAPI does when the request ends

        # No extra event-loop turns: the cancel already ran.
        assert cancelled == [first.turn_id]


async def test_the_gateway_is_built_off_the_event_loop(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """The first LiteLLM-mode build imports LiteLLM (over a second); it must not
    stall the event loop that serves every other request (REA-111)."""
    import threading

    loop_thread = threading.get_ident()
    built_on: list[int] = []

    class Recording(ScriptedGateways):
        def __call__(
            self, provider: str, model_config: ModelConfig, recorder: Any, tracer: Any = None
        ) -> LlmGateway:
            built_on.append(threading.get_ident())
            return super().__call__(provider, model_config, recorder)

    async with serve(app_with(test_settings, Recording([fixture("baseline_ok")]))) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id)).text)

    assert events[-1].event == "turn_completed"
    assert len(built_on) == 1
    assert built_on[0] != loop_thread


@pytest.mark.parametrize("route", ["new", "retry"])
async def test_a_request_that_ends_before_the_first_event_cancels_its_turn(
    sessionmaker: Maker,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    """The request ends after Tx1 but before the workflow generator ever ran
    (a disconnect between the dependency and the first event). Only the
    router's never-started branch can end that running turn (REA-111)."""
    from starlette.requests import Request

    from app.interview import router

    cancelled: list[uuid.UUID] = []
    real_cancel = service.cancel_turn

    async def spy(maker: Maker, *, turn_id: uuid.UUID, attempt: int) -> None:
        cancelled.append(turn_id)
        await real_cancel(maker, turn_id=turn_id, attempt=attempt)

    monkeypatch.setattr(service, "cancel_turn", spy)
    gateways = ScriptedGateways([fixture("interrupted")])
    app = app_with(test_settings, gateways)
    async with serve(app) as client:
        session_id = await new_session(client)
        request = Request({"type": "http", "app": app, "headers": []})
        if route == "new":
            body = router.PostTurnBody(client_turn_id=uuid.uuid4(), content="hi")
            dependency = router._new_turn(session_id, body, request)
        else:
            failed = parse_sse((await post_turn(client, session_id)).text)
            turn_id = uuid.UUID(failed[0].payload["turn_id"])
            dependency = router._retry_turn(session_id, turn_id, request)

        await anext(dependency)  # Tx1 committed; the stream is never pulled
        await dependency.aclose()

        assert len(cancelled) == 1
        row = await turn_row(sessionmaker, str(cancelled[0]))
        assert row.status == "cancelled"
        assert row.error_code == "cancelled_by_client"
        # The workflow never ran, so no gateway was built for this attempt.
        assert len(gateways.adapters) == (0 if route == "new" else 1)


# --- Baseten sessions (REA-76) -------------------------------------------------------


async def test_the_full_turn_flow_with_a_baseten_session(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """The T05 flow (success, interruption, retry) with a ``baseten`` session in
    fake mode: the session's provider and its frozen Baseten model reach every request."""
    gateways = ScriptedGateways(
        [fixture("baseline_ok"), fixture("interrupted"), fixture("baseline_ok")]
    )
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client, "baseten")
        ok = parse_sse((await post_turn(client, session_id, "one")).text)
        failed = parse_sse((await post_turn(client, session_id, "two")).text)
        retried = parse_sse(
            (await post_retry(client, session_id, failed[0].payload["turn_id"])).text
        )

    for events in (ok, failed, retried):
        assert_well_ordered(events)
    assert ok[-1].event == "turn_completed"
    assert failed[-1].payload["data"]["code"] == "stream_interrupted"
    assert retried[-1].event == "turn_completed"
    assert retried[0].payload["data"]["attempt"] == 2

    requests = [r for adapter in gateways.adapters for r in adapter.requests]
    assert {(r.provider, r.model) for r in requests} == {
        ("baseten", "deepseek-ai/DeepSeek-V4.1-Flash-1017")
    }
    assert requests[2].messages == requests[1].messages  # the retry reuses the input


async def test_the_default_factory_serves_a_baseten_session_in_fake_mode(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    async with serve(create_app(fake_mode(test_settings))) as client:
        session_id = await new_session(client, "baseten")
        events = parse_sse((await post_turn(client, session_id)).text)
    assert events[-1].event == "turn_completed"


# --- Sessions created before REA-16 -------------------------------------------------------


async def _make_outdated(sessionmaker: Maker, session_id: uuid.UUID) -> None:
    """Turns a fresh session into one created before REA-16: snapshot version 1."""
    async with sessionmaker() as db, db.begin():
        row = await db.get(InterviewSession, session_id)
        assert row is not None
        old = {**row.scenario_snapshot, "snapshot_schema_version": 1}
        await db.execute(
            update(InterviewSession)
            .where(InterviewSession.id == session_id)
            .values(scenario_snapshot=old, snapshot_schema_version=1)
        )


async def test_a_session_with_a_version_1_snapshot_cannot_take_new_turns(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """REA-16, approved 2026-11-30: the stored snapshot is never rewritten; the
    session stays readable, but new turns and retries answer 409
    ``session_outdated`` before anything is stored."""
    gateways = ScriptedGateways([fixture("interrupted")])
    async with serve(app_with(test_settings, gateways)) as client:
        session_id = await new_session(client)
        failed = parse_sse((await post_turn(client, session_id, "first")).text)
        assert failed[-1].event == "error"
        await _make_outdated(sessionmaker, session_id)

        turn = await post_turn(client, session_id, "second")
        assert turn.status_code == 409
        assert turn.json()["error"]["code"] == "session_outdated"
        retry = await post_retry(client, session_id, failed[0].payload["turn_id"])
        assert retry.status_code == 409
        assert retry.json()["error"]["code"] == "session_outdated"

        view = await client.get(f"/api/sessions/{session_id}")
        assert view.status_code == 200
        assert [m["content"] for m in view.json()["messages"]] == ["first"]
    async with sessionmaker() as db:
        turns = (await db.execute(select(Turn).where(Turn.session_id == session_id))).scalars()
        assert [(t.status, t.attempt_count) for t in turns] == [("failed", 1)]
        row = await db.get(InterviewSession, session_id)
        assert row is not None
        assert row.snapshot_schema_version == 1  # untouched
        assert row.scenario_snapshot["snapshot_schema_version"] == 1
    assert len(gateways.adapters) == 1  # no LLM call for the refused requests


# --- APP_FAKE_SCRIPT (REA-86) -------------------------------------------------------------


async def test_the_default_factory_plays_the_fake_script_per_session(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """The browser E2E's stack: no gateway factory is passed, so the app's own
    factory serves ``e2e_session.yaml`` (REA-86, extended for REA-38). Every
    session plays the whole script from its start, through the real API:

    1. a stream that breaks, then a retry with usage;
    2. a decision that does not parse, then a retry that moves to
       ``requirements_clarification``;
    3. a long answer the client leaves (Stop), then a retry that moves to
       ``capacity_estimation``;
    4. (REA-88) an ``estimate_capacity`` tool turn that moves to
       ``high_level_design``, then two turns that move to ``deep_dive`` and
       ``tradeoffs_wrapup``;
    5. the demo decision and answer once the script has run out.
    """
    settings = fake_mode(test_settings, fake_script=FIXTURES / "e2e_session.yaml")
    app = create_app(settings)
    async with serve(app) as client:
        for _ in range(2):  # a second session starts from the beginning again
            session_id = await new_session(client)

            # 1. The stream breaks after its first text; the retry answers.
            failed = parse_sse((await post_turn(client, session_id, "hello")).text)
            assert failed[-1].event == "error"
            assert failed[-1].payload["data"]["code"] == "stream_interrupted"
            assert failed[-1].payload["data"]["retryable"] is True

            retried = parse_sse(
                (await post_retry(client, session_id, failed[0].payload["turn_id"])).text
            )
            assert_well_ordered(retried)
            assert retried[-1].event == "turn_completed"
            text = "".join(e.payload["data"]["text"] for e in retried if e.event == "message_delta")
            assert text == "Thanks. Who will use the short links, and how many are created per day?"
            usage = [e for e in retried if e.event == "usage_updated"][-1].payload["data"]
            assert usage["call"]["input_tokens"] == 120
            assert usage["call"]["estimated_cost_usd"] is not None
            # The failed attempt had no usage, so the totals are partial.
            assert usage["session_totals"]["incomplete"] is True
            assert "phase_changed" not in [e.event for e in retried]

            # 2. decision_invalid, then a retry that moves on.
            invalid = parse_sse((await post_turn(client, session_id, "let us move on")).text)
            assert [e.event for e in invalid][-1] == "error"
            assert "response_started" not in [e.event for e in invalid]
            assert invalid[-1].payload["data"]["code"] == "decision_invalid"
            assert invalid[-1].payload["data"]["retryable"] is True
            moved = parse_sse(
                (await post_retry(client, session_id, invalid[0].payload["turn_id"])).text
            )
            assert_well_ordered(moved)
            changed = next(e for e in moved if e.event == "phase_changed").payload["data"]
            assert (changed["from"], changed["to"], changed["exit_reason"]) == (
                "problem_introduction",
                "requirements_clarification",
                "candidate_request",
            )
            state = next(e for e in moved if e.event == "session_state").payload["data"]
            assert state["current_phase"] == "requirements_clarification"

            # 3. The client leaves a long answer (Stop), then retries it.
            received = await _stream_then_disconnect(
                app,
                f"/api/sessions/{session_id}/turns",
                {"client_turn_id": str(uuid.uuid4()), "content": "features first"},
            )
            stopped_id = parse_sse(received.decode())[0].payload["turn_id"]
            stopped = await _wait_until_not_running(sessionmaker, stopped_id)
            assert stopped.status == "cancelled"
            moved_again = parse_sse((await post_retry(client, session_id, stopped_id)).text)
            assert_well_ordered(moved_again)
            state = next(e for e in moved_again if e.event == "session_state").payload["data"]
            assert state["current_phase"] == "capacity_estimation"
            # The retry reused the stored candidate message: it is there once.
            assert await messages_of(sessionmaker, stopped_id) == [
                (
                    "assistant",
                    "Now let us estimate the scale. How many new links are created per second?",
                ),
                ("candidate", "features first"),
            ]

            # 4.-6. (REA-88) A tool turn in capacity_estimation, then on to the wrap-up.
            walked = []
            for content in ("about 100 writes a second", "my design", "the redirect path"):
                events = parse_sse((await post_turn(client, session_id, content)).text)
                assert_well_ordered(events)
                walked.append(next(e for e in events if e.event == "phase_changed").payload)
            assert [(w["data"]["from"], w["data"]["to"]) for w in walked] == [
                ("capacity_estimation", "high_level_design"),
                ("high_level_design", "deep_dive"),
                ("deep_dive", "tradeoffs_wrapup"),
            ]
            async with sessionmaker() as db:
                tools = (
                    await db.execute(
                        select(ToolExecution.tool_name, ToolExecution.status).where(
                            ToolExecution.session_id == session_id
                        )
                    )
                ).all()
            assert [tuple(t) for t in tools] == [("estimate_capacity", "succeeded")]

            # 7. The script has run out: the demo decision and answer.
            after = parse_sse((await post_turn(client, session_id, "next")).text)
            assert after[-1].event == "turn_completed"
            assert "phase_changed" not in [e.event for e in after]


async def test_an_invalid_fake_script_stops_startup(
    test_settings: Settings, tmp_path: Path
) -> None:
    broken = tmp_path / "broken.yaml"
    broken.write_text("schema_version: 1\nstreams: []\n", encoding="utf-8")
    with pytest.raises(ValidationError):  # streams: at least one entry
        async with serve(create_app(fake_mode(test_settings, fake_script=broken))):
            pass
