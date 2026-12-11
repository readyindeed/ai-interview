"""The decision-first turn over the HTTP API (M02 D8, D9, D10, D11; REA-19), keyless.

Real PostgreSQL, the fake adapter, the real turn graph. Each turn attempt
builds a gateway from the next ``FakeLlmAdapter``, kept for assertions on what
the "provider" received.
"""

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest
from sqlalchemy import select, text, update

from app.config import Settings
from app.content.loader import CANARY_PATTERN
from app.factory import create_app
from app.interview.domain.decision import InterviewDecision
from app.interview.models import Message, Turn
from app.llm.contracts import (
    ModelCapabilities,
    ModelConfig,
    StreamEnd,
    TextDelta,
    Usage,
    UsageReport,
)
from app.llm.errors import LlmError
from app.llm.fake import FakeLlmAdapter, FakePause, FakeStream, FakeStructured
from app.llm.gateway import LlmGateway
from app.observability.models import LlmCall
from tests.conftest import serve
from tests.integration.interview_fixtures import fake_mode
from tests.integration.test_turns_api import (
    MUTATION,
    Maker,
    _stream_then_disconnect,
    _wait_until_not_running,
    new_session,
    parse_sse,
    post_turn,
)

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


@dataclass
class Adapters:
    """A gateway factory: each turn attempt plays the next fake adapter."""

    queue: list[FakeLlmAdapter]
    used: list[FakeLlmAdapter] = field(default_factory=list)

    def __call__(
        self, provider: str, model_config: ModelConfig, recorder: Any, tracer: Any = None
    ) -> LlmGateway:
        adapter = self.queue.pop(0)
        self.used.append(adapter)
        return LlmGateway(provider, adapter, model_config=model_config, recorder=recorder)


def adapter(
    *decisions: FakeStructured | LlmError,
    streams: list[Any] | None = None,
    provider: str = "openai",
    **kwargs: Any,
) -> FakeLlmAdapter:
    return FakeLlmAdapter(
        provider,
        script=streams
        if streams is not None
        else [FakeStream.ok("Please restate ", "it.", usage=USAGE)],
        structured=list(decisions),
        **kwargs,
    )


async def rows(sessionmaker: Maker, session_id: uuid.UUID) -> list[LlmCall]:
    async with sessionmaker() as db:
        result = await db.execute(
            select(LlmCall).where(LlmCall.session_id == session_id).order_by(LlmCall.started_at)
        )
        return list(result.scalars())


async def turns(sessionmaker: Maker, session_id: uuid.UUID) -> list[Turn]:
    async with sessionmaker() as db:
        result = await db.execute(
            select(Turn).where(Turn.session_id == session_id).order_by(Turn.seq)
        )
        return list(result.scalars())


async def messages(sessionmaker: Maker, session_id: uuid.UUID) -> list[tuple[str, str]]:
    async with sessionmaker() as db:
        result = await db.execute(
            select(Message.role, Message.content)
            .where(Message.session_id == session_id)
            .order_by(Message.created_at)
        )
        return [(role, content) for role, content in result]


async def test_a_normal_turn_is_two_calls_two_rows_and_the_d11_event_order(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    adapters = Adapters([adapter(FakeStructured.of(DECISION, usage=USAGE))])
    app = create_app(fake_mode(test_settings), gateway_factory=adapters)
    async with serve(app) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id, "Ready.")).text)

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
    assert [int(e.id) for e in events] == list(range(1, 10))
    assert events[1].payload["data"] == {} and events[2].payload["data"] == {}

    (used,) = adapters.used
    assert len(used.structured_requests) == 1 and len(used.requests) == 1
    assert "tools" not in used.requests[0].model_dump()

    stored = await rows(sessionmaker, session_id)
    assert [(r.task, r.profile, r.status, r.prompt_id) for r in stored] == [
        ("decision", "fast", "succeeded", "decision"),
        ("response", "balanced", "succeeded", "response"),
    ]
    assert (
        stored[0].params["stream"] is False and stored[0].params["response_format"] == "json_schema"
    )
    assert stored[0].prompt_version == "decision@6"  # M03 A2
    (turn,) = await turns(sessionmaker, session_id)
    assert (turn.status, turn.workflow_version, turn.phase_at_start) == (
        "completed",
        "decision-first@6",
        "problem_introduction",
    )
    assert await messages(sessionmaker, session_id) == [
        ("candidate", "Ready."),
        ("assistant", "Please restate it."),
    ]
    # The decision is never streamed.
    body = " ".join(str(e.payload) for e in events)
    assert "Starting." not in body and "restate the problem" not in body


async def test_an_invalid_decision_fails_the_turn_with_no_response_call(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    adapters = Adapters([adapter(FakeStructured('{"intent": 7}', usage=USAGE))])
    app = create_app(fake_mode(test_settings), gateway_factory=adapters)
    async with serve(app) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id, "Ready.")).text)

    assert [e.event for e in events] == [
        "turn_started",
        "decision_started",
        "usage_updated",
        "error",
    ]
    error = events[-1].payload["data"]
    assert (error["code"], error["retryable"], error["user_action"]) == (
        "decision_invalid",
        True,
        "retry",
    )
    (used,) = adapters.used
    assert used.requests == (), "no response call"
    assert len(used.structured_requests) == 1, "no repair call"
    stored = await rows(sessionmaker, session_id)
    assert [(r.task, r.status, r.error_code, r.input_tokens) for r in stored] == [
        ("decision", "failed", "decision_invalid", 300)
    ]
    (turn,) = await turns(sessionmaker, session_id)
    assert (turn.status, turn.error_code) == ("failed", "decision_invalid")
    assert await messages(sessionmaker, session_id) == [("candidate", "Ready.")]


@pytest.mark.parametrize(
    ("answer", "code", "retryable", "user_action"),
    [
        (
            FakeStructured('{"intent": "ans', usage=USAGE, finish_reason="length"),
            "decision_truncated",
            True,
            "retry",
        ),
        (FakeStructured("", usage=USAGE, refused=True), "decision_refused", False, "edit_input"),
        (
            FakeStructured('{"intent": "ans', usage=USAGE, finish_reason="content_filter"),
            "content_policy",
            False,
            "edit_input",
        ),
    ],
    ids=["truncated", "refused", "content_filter"],
)
async def test_why_a_decision_failed_reaches_the_client_the_turn_and_llm_calls(
    answer: FakeStructured,
    code: str,
    retryable: bool,
    user_action: str,
    sessionmaker: Maker,
    test_settings: Settings,
) -> None:
    """REA-122: each cause has its own code in the error event, ``turns.error_code``
    and the attempt's ``llm_calls`` row. No response call, no repair call."""
    adapters = Adapters([adapter(answer)])
    app = create_app(fake_mode(test_settings), gateway_factory=adapters)
    async with serve(app) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id, "Ready.")).text)

    assert [e.event for e in events] == [
        "turn_started",
        "decision_started",
        "usage_updated",
        "error",
    ]
    error = events[-1].payload["data"]
    assert (error["code"], error["retryable"], error["user_action"]) == (
        code,
        retryable,
        user_action,
    )
    (used,) = adapters.used
    assert used.requests == () and len(used.structured_requests) == 1
    stored = await rows(sessionmaker, session_id)
    assert [(r.task, r.status, r.error_code, r.input_tokens) for r in stored] == [
        ("decision", "failed", code, 300)
    ]
    (turn,) = await turns(sessionmaker, session_id)
    assert (turn.status, turn.error_code) == ("failed", code)


async def test_a_reply_cut_off_at_the_limit_is_not_committed_and_retry_commits_once(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """REA-122: a reply that ended with ``finish_reason = length`` fails the turn
    with ``response_truncated``; the user's Retry is the only new call."""
    cut = FakeStream(
        (
            TextDelta(text="Please rest"),
            UsageReport(usage=USAGE),
            StreamEnd(finish_reason="length", model_reported="fake-model"),
        )
    )
    adapters = Adapters(
        [
            adapter(FakeStructured.of(DECISION), streams=[cut]),
            adapter(FakeStructured.of(DECISION)),
        ]
    )
    app = create_app(fake_mode(test_settings), gateway_factory=adapters)
    async with serve(app) as client:
        session_id = await new_session(client)
        failed = parse_sse((await post_turn(client, session_id, "Ready.")).text)
        assert await messages(sessionmaker, session_id) == [("candidate", "Ready.")]
        turn_id = failed[0].payload["turn_id"]
        retried = parse_sse(
            (
                await client.post(
                    f"/api/sessions/{session_id}/turns/{turn_id}/retry", headers=MUTATION
                )
            ).text
        )

    error = failed[-1].payload["data"]
    assert (failed[-1].event, error["code"], error["retryable"]) == (
        "error",
        "response_truncated",
        True,
    )
    assert retried[-1].event == "turn_completed"
    stored = await rows(sessionmaker, session_id)
    assert [(r.task, r.status, r.error_code) for r in stored] == [
        ("decision", "succeeded", None),
        ("response", "failed", "response_truncated"),
        ("decision", "succeeded", None),
        ("response", "succeeded", None),
    ]
    assert await messages(sessionmaker, session_id) == [
        ("candidate", "Ready."),
        ("assistant", "Please restate it."),
    ]


@pytest.mark.parametrize("provider", ["openai", "baseten"])
async def test_a_model_without_structured_output_fails_before_any_call(
    provider: str, sessionmaker: Maker, test_settings: Settings
) -> None:
    # Since REA-80 the decision is a decision step, which reads the model's
    # capabilities (M05 D14); real adapters derive both from one map entry.
    unsupported = adapter(
        provider=provider,
        structured_support="unsupported",
        capabilities=ModelCapabilities(
            supports_tools="verified",
            supports_parallel_flag="verified",
            supports_structured_output="unsupported",
        ),
    )
    adapters = Adapters([unsupported])
    app = create_app(fake_mode(test_settings), gateway_factory=adapters)
    async with serve(app) as client:
        session_id = await new_session(client, provider)
        events = parse_sse((await post_turn(client, session_id, "Ready.")).text)

    assert [e.event for e in events] == ["turn_started", "decision_started", "error"]
    error = events[-1].payload["data"]
    assert (error["code"], error["retryable"]) == ("model_capability_missing", False)
    assert unsupported.structured_requests == () and unsupported.requests == ()
    assert await rows(sessionmaker, session_id) == []


async def test_a_retry_after_an_invalid_decision_commits_once(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    adapters = Adapters([adapter(FakeStructured("not json")), adapter(FakeStructured.of(DECISION))])
    app = create_app(fake_mode(test_settings), gateway_factory=adapters)
    async with serve(app) as client:
        session_id = await new_session(client)
        failed = parse_sse((await post_turn(client, session_id, "Ready.")).text)
        turn_id = failed[0].payload["turn_id"]
        retried = parse_sse(
            (
                await client.post(
                    f"/api/sessions/{session_id}/turns/{turn_id}/retry", headers=MUTATION
                )
            ).text
        )

    assert failed[-1].event == "error" and retried[-1].event == "turn_completed"
    assert retried[0].payload["data"]["attempt"] == 2
    assert await messages(sessionmaker, session_id) == [
        ("candidate", "Ready."),
        ("assistant", "Please restate it."),
    ]


async def test_a_retried_baseline_turn_runs_and_records_decision_first(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """Decided on 2026-12-02: a turn that failed under the M01 baseline is
    retried with the decision-first workflow, and its version says so."""
    adapters = Adapters([adapter(FakeStructured("not json")), adapter(FakeStructured.of(DECISION))])
    app = create_app(fake_mode(test_settings), gateway_factory=adapters)
    async with serve(app) as client:
        session_id = await new_session(client)
        failed = parse_sse((await post_turn(client, session_id, "Ready.")).text)
        turn_id = failed[0].payload["turn_id"]
        async with sessionmaker() as db, db.begin():
            await db.execute(
                update(Turn)
                .where(Turn.id == uuid.UUID(turn_id))
                .values(workflow_version="baseline-single-pass@1", phase_at_start=None)
            )
        retried = parse_sse(
            (
                await client.post(
                    f"/api/sessions/{session_id}/turns/{turn_id}/retry", headers=MUTATION
                )
            ).text
        )
    assert retried[1].event == "decision_started"
    (turn,) = await turns(sessionmaker, session_id)
    assert (turn.status, turn.workflow_version, turn.phase_at_start) == (
        "completed",
        "decision-first@6",
        "problem_introduction",
    )


async def test_a_disconnect_during_the_response_cancels_the_turn(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    slow = FakeStream((TextDelta(text="Hello"), FakePause(30), TextDelta(text="never")))
    adapters = Adapters([adapter(FakeStructured.of(DECISION, usage=USAGE), streams=[slow])])
    app = create_app(fake_mode(test_settings), gateway_factory=adapters)
    async with serve(app) as client:
        session_id = await new_session(client)
        received = await _stream_then_disconnect(
            app,
            f"/api/sessions/{session_id}/turns",
            {"client_turn_id": str(uuid.uuid4()), "content": "please wait"},
        )
    events = parse_sse(received.decode())
    assert [e.event for e in events][:4] == [
        "turn_started",
        "decision_started",
        "response_started",
        "message_delta",
    ]
    turn = await _wait_until_not_running(sessionmaker, events[0].payload["turn_id"])
    assert (turn.status, turn.error_code) == ("cancelled", "cancelled_by_client")
    for _ in range(100):
        stored = await rows(sessionmaker, session_id)
        if len(stored) == 2:
            break
        await asyncio.sleep(0.02)  # the cancelled attempt's record is shielded
    assert [(r.task, r.status) for r in stored] == [
        ("decision", "succeeded"),
        ("response", "cancelled"),
    ]
    assert await messages(sessionmaker, session_id) == [("candidate", "please wait")]


async def test_the_reference_design_never_reaches_a_prompt_or_an_event(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    adapters = Adapters([adapter(FakeStructured.of(DECISION))])
    app = create_app(fake_mode(test_settings), gateway_factory=adapters)
    async with serve(app) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id, "Ready.")).text)
    (used,) = adapters.used
    sent = [m.content for request, _ in used.structured_requests for m in request.messages]
    sent += [m.content for request in used.requests for m in request.messages]
    assert sent and all(CANARY_PATTERN.search(content) is None for content in sent)
    assert CANARY_PATTERN.search(" ".join(str(e.payload) for e in events)) is None


async def test_a_turn_writes_no_checkpoint(sessionmaker: Maker, test_settings: Settings) -> None:
    """D8: the turn graph has no checkpointer. The checkpoint tables exist since M06
    (A16: the report workflow's, created by ``migrate``), but a turn adds no row."""

    async def rows() -> dict[str, int]:
        async with sessionmaker() as db:
            return {
                # Fixed table names, no input.
                table: (await db.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()  # noqa: S608
                for table in ("checkpoints", "checkpoint_writes", "checkpoint_blobs")
            }

    before = await rows()
    adapters = Adapters([adapter(FakeStructured.of(DECISION))])
    app = create_app(fake_mode(test_settings), gateway_factory=adapters)
    async with serve(app) as client:
        session_id = await new_session(client)
        await post_turn(client, session_id, "Ready.")
    assert await rows() == before


async def test_fake_mode_without_a_fixture_runs_a_decision_first_turn(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """The running app in fake mode (Compose, browser E2E) answers with the demo
    decision and the demo answer."""
    app = create_app(fake_mode(test_settings))
    async with serve(app) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id, "Ready.")).text)
    assert [e.event for e in events][:3] == ["turn_started", "decision_started", "response_started"]
    assert events[-1].event == "turn_completed"
