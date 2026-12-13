"""Opt-in debug traces against real PostgreSQL, keyless (M03 D11, D12; REA-46).

Every test here runs under the integration suite's autouse ``no_outbound``
guard: the only connection allowed is the test database, so a traced turn
proves that tracing makes no network call.
"""

import functools
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import structlog
from fastapi import FastAPI
from sqlalchemy import select, text

from app.config import Settings
from app.content.loader import ScenarioCatalog
from app.factory import create_app
from app.interview.domain.decision import InterviewDecision
from app.interview.phase_summaries import ensure_phase_summaries
from app.llm.contracts import ModelConfig, Usage
from app.llm.fake import FakeLlmAdapter, FakeStream, FakeStructured
from app.llm.gateway import AttemptRecorder, AttemptTracer, LlmGateway
from app.observability import debug_traces
from app.observability.debug_traces import MAX_PAYLOAD_BYTES, REDACTION_VERSION, DebugTraceWriter
from app.observability.llm_calls import record_llm_call
from app.observability.logging import REDACTED
from app.observability.models import DebugTrace, LlmCall
from tests.conftest import serve
from tests.integration.interview_fixtures import fake_mode
from tests.integration.test_phase_summaries import (
    INTRO,
    REQUIREMENTS,
    answer,
    catalog,  # noqa: F401  # the module-scoped fixture the seeding helpers use
    seed,
    two_turns,
)
from tests.integration.test_phase_summaries import new_session as seeded_session
from tests.integration.test_turns_api import MUTATION, Maker, new_session, parse_sse, post_turn

SENTINEL = "SENTINEL-provider-key-4d81aa"  # not a real credential
SK_KEY = "sk-proj-" + "Z9y8X7w6V5u4T3s2R1q0"  # the shape of an OpenAI key, not a real one
USAGE = Usage(input_tokens=300, output_tokens=40, total_tokens=340)
DECISION = InterviewDecision(
    intent="answer",
    proposed_action="ask_question",
    coverage_updates=[],
    focus_item_id=None,
    hint_level=0,
    assessment_note="Starting.",
    response_brief="Ask the candidate to restate the problem.",
)
DOMAIN_TABLES = ("interview_sessions", "turns", "messages", "llm_calls", "phase_summaries")
SETTINGS_URL = "/api/settings/debug-tracing"
TRACES_URL = "/api/debug-traces"


def logged(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    """The structlog event dicts of ``event`` that reached stdlib logging.

    ``capture_logs`` misses loggers the app cached before it was entered; every
    app event also reaches the stdlib root logger, which ``caplog`` sees.
    """
    found = []
    for record in caplog.records:
        if isinstance(record.msg, dict) and record.msg.get("event") == event:
            found.append(record.msg)
    return found


@pytest.fixture(autouse=True)
def _no_cached_loggers() -> Iterator[None]:
    """As in ``test_phase_summaries``: keep ``capture_logs`` working across tests."""
    cached = structlog.get_config()["cache_logger_on_first_use"]
    structlog.configure(cache_logger_on_first_use=False)
    yield
    structlog.configure(cache_logger_on_first_use=cached)


def fake_turn(
    *, reply: tuple[str, ...] = ("Please restate ", "it."), decision: FakeStructured | None = None
) -> FakeLlmAdapter:
    return FakeLlmAdapter(
        "openai",
        script=[FakeStream.ok(*reply, usage=USAGE)],
        structured=[decision or FakeStructured.of(DECISION, usage=USAGE)],
    )


@dataclass
class Gateways:
    """A gateway factory: each turn attempt plays the next fake adapter.

    ``on_build`` runs when the runner builds the gateway, which is after the
    runner has read the tracing toggle for that attempt.
    """

    queue: list[FakeLlmAdapter]
    tracers: list[AttemptTracer | None] = field(default_factory=list)
    on_build: Any = None

    def __call__(
        self,
        provider: str,
        model_config: ModelConfig,
        recorder: AttemptRecorder,
        tracer: AttemptTracer | None,
    ) -> LlmGateway:
        self.tracers.append(tracer)
        if self.on_build is not None:
            self.on_build()
        return LlmGateway(
            provider,
            self.queue.pop(0),
            model_config=model_config,
            recorder=recorder,
            tracer=tracer,
        )


async def trace_rows(sessionmaker: Maker, session_id: uuid.UUID | None = None) -> list[DebugTrace]:
    query = select(DebugTrace).order_by(DebugTrace.created_at, DebugTrace.id)
    if session_id is not None:
        query = query.where(DebugTrace.session_id == session_id)
    async with sessionmaker() as db:
        return list((await db.execute(query)).scalars())


async def table_counts(sessionmaker: Maker) -> dict[str, int]:
    counts: dict[str, int] = {}
    async with sessionmaker() as db:
        for table in (*DOMAIN_TABLES, "debug_traces"):
            # A fixed list of table names, never input.
            query = text(f"SELECT count(*) FROM {table}")  # noqa: S608
            counts[table] = (await db.execute(query)).scalar_one()
    return counts


async def set_tracing(client: httpx.AsyncClient, *, enabled: bool) -> None:
    response = await client.put(SETTINGS_URL, json={"enabled": enabled}, headers=MUTATION)
    assert response.status_code == 200
    assert response.json() == {"enabled": enabled}


async def completed_turn(client: httpx.AsyncClient, session_id: uuid.UUID, content: str) -> None:
    events = parse_sse((await post_turn(client, session_id, content)).text)
    assert events[-1].event == "turn_completed", [e.event for e in events]


@dataclass
class Started:
    client: httpx.AsyncClient
    gateways: Gateways
    app: FastAPI


@pytest.fixture
async def started(sessionmaker: Maker, test_settings: Settings) -> AsyncIterator[Started]:
    gateways = Gateways([])
    app = create_app(fake_mode(test_settings), gateway_factory=gateways)
    async with serve(app) as client:
        yield Started(client, gateways, app)


# --- AC1: off by default, off writes nothing ------------------------------------------


async def test_tracing_is_off_by_default_and_an_untraced_turn_writes_no_row(
    sessionmaker: Maker, started: Started
) -> None:
    client, gateways = started.client, started.gateways
    assert (await client.get(SETTINGS_URL)).json() == {"enabled": False}
    gateways.queue.append(fake_turn())
    session_id = await new_session(client)
    await completed_turn(client, session_id, "Ready.")

    assert gateways.tracers == [None]
    assert await trace_rows(sessionmaker) == []


# --- A traced turn: every kind, linked to its rows ------------------------------------


async def test_a_traced_turn_writes_every_kind_with_its_ids(
    sessionmaker: Maker, started: Started
) -> None:
    client, gateways = started.client, started.gateways
    await set_tracing(client, enabled=True)
    gateways.queue.append(fake_turn())
    session_id = await new_session(client)
    await completed_turn(client, session_id, "Ready.")

    rows = await trace_rows(sessionmaker, session_id)
    assert [(r.kind, r.payload.get("task")) for r in rows if r.kind != "llm_response"] == [
        ("context_assembly", "decision"),
        ("prompt_rendered", "decision"),
        ("llm_request", "decision"),
        ("context_assembly", "response"),
        ("prompt_rendered", "response"),
        ("llm_request", "response"),
    ]
    assert sorted(r.kind for r in rows).count("llm_response") == 2
    async with sessionmaker() as db:
        calls = list(
            (
                await db.execute(
                    select(LlmCall)
                    .where(LlmCall.session_id == session_id)
                    .order_by(LlmCall.started_at)
                )
            ).scalars()
        )
    attempt_rows = [r for r in rows if r.kind in ("llm_request", "llm_response")]
    assert {r.llm_call_id for r in attempt_rows} == {c.id for c in calls}
    assert all(r.llm_call_id is None for r in rows if r.kind not in ("llm_request", "llm_response"))
    turn_ids = {r.turn_id for r in rows}
    assert len(turn_ids) == 1 and None not in turn_ids
    assert len({r.execution_id for r in rows}) == 1
    assert {r.redaction_version for r in rows} == {REDACTION_VERSION}
    assert not any(r.truncated for r in rows)

    response = next(r for r in rows if r.kind == "llm_response" and r.payload["text"])
    assert response.payload["text"] in ("Please restate it.", DECISION.model_dump_json())
    meta = next(r for r in rows if r.kind == "context_assembly").payload["context_meta"]
    assert isinstance(meta["estimated_input_tokens"], int)  # S3: counts stay readable


# --- AC2: the toggle is read once, when the attempt starts ----------------------------


async def test_switching_tracing_on_mid_turn_traces_only_the_next_turn(
    sessionmaker: Maker, started: Started
) -> None:
    client, gateways = started.client, started.gateways
    gateways.queue.extend([fake_turn(), fake_turn()])
    toggle = started.app.state.debug_tracing
    gateways.on_build = lambda: toggle.set(enabled=True)  # during the first turn
    session_id = await new_session(client)

    await completed_turn(client, session_id, "Ready.")
    assert toggle.enabled is True
    assert await trace_rows(sessionmaker, session_id) == []

    await completed_turn(client, session_id, "Here is my answer.")
    assert len(await trace_rows(sessionmaker, session_id)) > 0


# --- AC3: tracing changes no behavior --------------------------------------------------


async def _session_outcome(sessionmaker: Maker, session_id: uuid.UUID) -> dict[str, Any]:
    async with sessionmaker() as db:
        calls = (
            await db.execute(
                text(
                    "SELECT task, profile, status, attempt, error_code, input_tokens,"
                    " output_tokens FROM llm_calls WHERE session_id = :s ORDER BY started_at"
                ),
                {"s": session_id},
            )
        ).all()
        messages = (
            await db.execute(
                text(
                    "SELECT role, content FROM messages WHERE session_id = :s ORDER BY created_at"
                ),
                {"s": session_id},
            )
        ).all()
        state = (
            await db.execute(
                text(
                    "SELECT current_phase, state_version, phase_turn_count, domain_state"
                    " FROM interview_sessions WHERE id = :s"
                ),
                {"s": session_id},
            )
        ).one()
    return {"calls": calls, "messages": messages, "state": tuple(state)}


async def test_the_same_turn_with_tracing_on_and_off_has_the_same_outcome(
    sessionmaker: Maker, started: Started
) -> None:
    client, gateways = started.client, started.gateways
    outcomes = []
    for enabled in (False, True):
        await set_tracing(client, enabled=enabled)
        gateways.queue.extend([fake_turn(), fake_turn()])
        session_id = await new_session(client)
        await completed_turn(client, session_id, "Ready.")
        await completed_turn(client, session_id, "I would start with the requirements.")
        outcomes.append(await _session_outcome(sessionmaker, session_id))
        assert (len(await trace_rows(sessionmaker, session_id)) > 0) is enabled

    untraced, traced = outcomes
    assert traced == untraced
    assert len(traced["calls"]) == 4


# --- AC4: secrets never reach a stored payload ----------------------------------------


async def test_secrets_are_absent_from_every_stored_payload(
    sessionmaker: Maker, started: Started
) -> None:
    client, gateways = started.client, started.gateways
    app_state = started.app.state
    app_state.credentials.set_memory_key("openai", SENTINEL)
    await set_tracing(client, enabled=True)
    leaky = f"key {SENTINEL}, also {SK_KEY}, header Authorization: Bearer {SENTINEL}"
    # The first turn's decision fails its schema: a validation_failure whose
    # error text quotes the sentinel. The second one answers with it.
    invalid = FakeStructured(json.dumps({"intent": leaky}), usage=USAGE)
    gateways.queue.extend([fake_turn(decision=invalid), fake_turn(reply=("Sure: ", leaky))])
    session_id = await new_session(client)
    first = parse_sse((await post_turn(client, session_id, f"Marker one. {leaky}")).text)
    assert first[-1].event == "error"
    await completed_turn(client, session_id, f"Marker two. {leaky}")

    rows = await trace_rows(sessionmaker, session_id)
    kinds = {r.kind for r in rows}
    assert kinds == {
        "context_assembly",
        "prompt_rendered",
        "llm_request",
        "llm_response",
        "validation_failure",
    }
    stored = [json.dumps(r.payload, ensure_ascii=False) for r in rows]
    for payload in stored:
        assert SENTINEL not in payload
        assert SK_KEY not in payload
        assert "Bearer" not in payload
    # The text around the secrets is still there, so redaction did not just empty it.
    assert any("Marker two." in payload and REDACTED in payload for payload in stored)
    failure = next(r for r in rows if r.kind == "validation_failure")
    assert failure.payload["schema_name"] == "InterviewDecision"
    assert "intent" in failure.payload["error"]
    # Not even a shortened part of the key: the error lists no input values.
    assert "4d81aa" not in failure.payload["error"]
    assert REDACTED in failure.payload["content"]


# --- AC5: the size cap -----------------------------------------------------------------


async def test_a_payload_over_256_kib_is_stored_truncated(
    sessionmaker: Maker, started: Started
) -> None:
    client, gateways = started.client, started.gateways
    await set_tracing(client, enabled=True)
    gateways.queue.append(fake_turn(reply=("x" * (MAX_PAYLOAD_BYTES + 10_000),)))
    session_id = await new_session(client)
    await completed_turn(client, session_id, "Ready.")

    rows = await trace_rows(sessionmaker, session_id)
    (big,) = [r for r in rows if r.truncated]
    assert big.kind == "llm_response"
    assert big.payload_bytes > MAX_PAYLOAD_BYTES
    assert set(big.payload) == {"truncated_json"}
    assert len(json.dumps(big.payload, ensure_ascii=False).encode("utf-8")) <= MAX_PAYLOAD_BYTES + 2
    assert not any(r.truncated for r in rows if r is not big)


# --- AC6: a failing write never fails the turn ----------------------------------------


@pytest.fixture
async def broken_trace_table(sessionmaker: Maker) -> AsyncIterator[None]:
    """Every insert into ``debug_traces`` fails inside PostgreSQL."""
    async with sessionmaker() as db, db.begin():
        await db.execute(
            text(
                "CREATE FUNCTION test_reject_trace() RETURNS trigger LANGUAGE plpgsql AS"
                " $$ BEGIN RAISE EXCEPTION 'trace write refused'; END $$"
            )
        )
        await db.execute(
            text(
                "CREATE TRIGGER test_reject_trace BEFORE INSERT ON debug_traces"
                " FOR EACH ROW EXECUTE FUNCTION test_reject_trace()"
            )
        )
    yield
    async with sessionmaker() as db, db.begin():
        await db.execute(text("DROP TRIGGER test_reject_trace ON debug_traces"))
        await db.execute(text("DROP FUNCTION test_reject_trace()"))


async def test_a_failing_trace_write_is_logged_and_the_turn_completes(
    sessionmaker: Maker,
    started: Started,
    broken_trace_table: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, gateways = started.client, started.gateways
    await set_tracing(client, enabled=True)
    gateways.queue.append(fake_turn())
    session_id = await new_session(client)
    caplog.clear()
    await completed_turn(client, session_id, "Ready.")

    failures = logged(caplog, "debug_trace_write_failed")
    assert {e["kind"] for e in failures} == {
        "context_assembly",
        "prompt_rendered",
        "llm_request",
        "llm_response",
    }
    assert all("trace write refused" not in json.dumps(e, default=str) for e in failures)
    assert await trace_rows(sessionmaker, session_id) == []
    outcome = await _session_outcome(sessionmaker, session_id)
    assert [m[0] for m in outcome["messages"]] == ["candidate", "assistant"]


# --- Phase summaries are traced too ----------------------------------------------------


async def test_a_summary_call_is_traced_with_its_llm_call(
    sessionmaker: Maker,
    test_settings: Settings,
    catalog: ScenarioCatalog,  # noqa: F811
) -> None:
    seeded = await seeded_session(sessionmaker, test_settings, catalog)
    await seed(sessionmaker, seeded, {INTRO: two_turns(INTRO)}, current=REQUIREMENTS)
    writer = DebugTraceWriter(
        sessionmaker, session_id=seeded.session_id, turn_id=None, execution_id=uuid.uuid4()
    )
    fake = FakeLlmAdapter("openai", script=[], structured=[answer()])
    gateway = LlmGateway(
        "openai",
        fake,
        model_config=seeded.model_config,
        recorder=functools.partial(record_llm_call, sessionmaker),
        tracer=writer.llm_attempt,
    )
    await ensure_phase_summaries(sessionmaker, gateway, session_id=seeded.session_id, trace=writer)

    rows = await trace_rows(sessionmaker, seeded.session_id)
    assert [r.kind for r in rows] == [
        "context_assembly",
        "prompt_rendered",
        "llm_request",
        "llm_response",
    ]
    assert {r.payload.get("task") for r in rows[:3]} == {"summary"}
    async with sessionmaker() as db:
        (call_id,) = (
            await db.execute(select(LlmCall.id).where(LlmCall.session_id == seeded.session_id))
        ).scalars()
    assert rows[2].llm_call_id == rows[3].llm_call_id == call_id


# --- AC7: deletion touches only debug_traces ------------------------------------------


async def test_delete_removes_traces_and_leaves_domain_data_unchanged(
    sessionmaker: Maker, started: Started
) -> None:
    client, gateways = started.client, started.gateways
    await set_tracing(client, enabled=True)
    gateways.queue.extend([fake_turn(), fake_turn()])
    first = await new_session(client)
    second = await new_session(client)
    await completed_turn(client, first, "Ready.")
    await completed_turn(client, second, "Ready.")
    before = await table_counts(sessionmaker)
    assert before["debug_traces"] > 0 and before["llm_calls"] == 4

    one = await client.delete(TRACES_URL, params={"session_id": str(first)}, headers=MUTATION)
    assert one.status_code == 204 and one.content == b""
    assert await trace_rows(sessionmaker, first) == []
    assert len(await trace_rows(sessionmaker, second)) > 0

    everything = await client.delete(TRACES_URL, headers=MUTATION)
    assert everything.status_code == 204
    after = await table_counts(sessionmaker)
    assert after["debug_traces"] == 0
    assert {t: after[t] for t in DOMAIN_TABLES} == {t: before[t] for t in DOMAIN_TABLES}


async def test_the_delete_route_and_the_eval_runner_share_one_service_function(
    sessionmaker: Maker, started: Started, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REA-149 (M07 A10): the session runner deletes traces through the function the
    route calls, not through HTTP, so both delete the same rows the same way."""
    client, gateways = started.client, started.gateways
    await set_tracing(client, enabled=True)
    gateways.queue.extend([fake_turn(), fake_turn()])
    first = await new_session(client)
    second = await new_session(client)
    await completed_turn(client, first, "Ready.")
    await completed_turn(client, second, "Ready.")
    calls: list[uuid.UUID | None] = []
    real = debug_traces.delete_debug_traces

    async def spy(maker: Maker, *, session_id: uuid.UUID | None = None) -> int:
        calls.append(session_id)
        return await real(maker, session_id=session_id)

    monkeypatch.setattr(debug_traces, "delete_debug_traces", spy)
    response = await client.delete(TRACES_URL, params={"session_id": str(first)}, headers=MUTATION)
    assert response.status_code == 204
    assert calls == [first]
    assert await trace_rows(sessionmaker, first) == []

    remaining = len(await trace_rows(sessionmaker, second))
    assert await real(sessionmaker, session_id=second) == remaining > 0
    assert await trace_rows(sessionmaker) == []


# --- The list endpoint -----------------------------------------------------------------


async def test_the_list_is_newest_first_filtered_and_limited(
    sessionmaker: Maker, started: Started
) -> None:
    client, gateways = started.client, started.gateways
    await set_tracing(client, enabled=True)
    gateways.queue.extend([fake_turn(), fake_turn()])
    first = await new_session(client)
    second = await new_session(client)
    await completed_turn(client, first, "Ready.")
    await completed_turn(client, second, "Ready.")

    listed = await client.get(TRACES_URL)
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert len(items) == len(await trace_rows(sessionmaker))
    created = [item["created_at"] for item in items]
    assert created == sorted(created, reverse=True)
    assert set(items[0]) == {
        "id",
        "created_at",
        "session_id",
        "turn_id",
        "report_job_id",
        "llm_call_id",
        "execution_id",
        "kind",
        "payload",
        "payload_bytes",
        "truncated",
        "redaction_version",
    }

    only_first = (await client.get(TRACES_URL, params={"session_id": str(first)})).json()["items"]
    assert only_first and {i["session_id"] for i in only_first} == {str(first)}
    turn_id = only_first[0]["turn_id"]
    by_turn = (await client.get(TRACES_URL, params={"turn_id": turn_id})).json()["items"]
    assert by_turn and {i["turn_id"] for i in by_turn} == {turn_id}
    limited = (await client.get(TRACES_URL, params={"limit": 3})).json()["items"]
    assert [i["id"] for i in limited] == [i["id"] for i in items[:3]]


async def test_the_list_limit_defaults_to_50_and_is_at_most_200(
    sessionmaker: Maker, started: Started
) -> None:
    client = started.client
    session_id = await new_session(client)
    writer = DebugTraceWriter(
        sessionmaker, session_id=session_id, turn_id=None, execution_id=uuid.uuid4()
    )
    for n in range(60):
        await writer.write("prompt_rendered", {"n": n})
    assert len((await client.get(TRACES_URL)).json()["items"]) == 50
    assert len((await client.get(TRACES_URL, params={"limit": 200})).json()["items"]) == 60
    for bad in ({"limit": 0}, {"limit": 201}, {"session_id": "not-a-uuid"}):
        refused = await client.get(TRACES_URL, params=bad)
        assert refused.status_code == 422
        assert refused.json()["error"]["code"] == "validation_error"


# --- AC8: startup pruning --------------------------------------------------------------


async def test_startup_prunes_rows_older_than_30_days_and_keeps_newer_ones(
    sessionmaker: Maker, test_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    gateways = Gateways([])
    app = create_app(fake_mode(test_settings), gateway_factory=gateways)
    async with serve(app) as client:
        session_id = await new_session(client)
    now = datetime.now(UTC)
    ages = {"old": timedelta(days=31), "recent": timedelta(days=29)}
    async with sessionmaker() as db, db.begin():
        for label, age in ages.items():
            db.add(
                DebugTrace(
                    created_at=now - age,
                    session_id=session_id,
                    execution_id=uuid.uuid4(),
                    kind="prompt_rendered",
                    payload={"label": label},
                    payload_bytes=0,
                    truncated=False,
                    redaction_version=REDACTION_VERSION,
                )
            )

    caplog.clear()
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)):
        pass

    assert [r.payload["label"] for r in await trace_rows(sessionmaker)] == ["recent"]
    (pruned,) = logged(caplog, "debug_traces_pruned")
    assert pruned["deleted"] == 1


# --- AC9: CSRF and Origin ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [("PUT", SETTINGS_URL, {"enabled": True}), ("DELETE", TRACES_URL, None)],
)
@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({"Origin": "http://127.0.0.1:8000"}, "csrf_rejected"),
        ({"X-App-Request": "1"}, "csrf_rejected"),
        ({"Origin": "https://evil.example", "X-App-Request": "1"}, "forbidden_origin"),
    ],
)
async def test_mutations_without_the_csrf_header_or_from_a_foreign_origin_are_refused(
    sessionmaker: Maker,
    started: Started,
    method: str,
    url: str,
    body: dict[str, Any] | None,
    headers: dict[str, str],
    code: str,
) -> None:
    client = started.client
    response = await client.request(method, url, json=body, headers=headers)
    assert response.status_code == 403
    assert response.json() == {
        "error": {"code": code, "message": response.json()["error"]["message"]}
    }
    assert response.json()["error"]["code"] == code
    assert (await client.get(SETTINGS_URL)).json() == {"enabled": False}


async def test_put_refuses_a_body_that_is_not_a_bool(
    started: Started,
) -> None:
    client = started.client
    for body in ({"enabled": "yes"}, {}, {"enabled": True, "extra": 1}):
        refused = await client.put(SETTINGS_URL, json=body, headers=MUTATION)
        assert refused.status_code == 422
        assert refused.json()["error"]["code"] == "validation_error"
    assert (await client.get(SETTINGS_URL)).json() == {"enabled": False}
