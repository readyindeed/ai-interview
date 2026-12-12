"""Execution metadata of every provider attempt (REA-74, M01 D5, D8, D13), keyless.

Each turn runs through the HTTP API in fake mode with a fixture from
``tests/fixtures/llm_streams/``. The tests check the ``llm_calls`` rows, the
``usage_updated`` events, the ``usage_totals`` of ``GET /api/sessions/{id}`` and
the ``llm_call_finished`` log line. Unknown is ``null``, never 0.

Since M02 (REA-19) every turn first makes a structured decision call. Here it
always reports the same measured usage (``DECISION_USAGE``), priced with the
fixture's prices, so its row is known and the M01 expectations for the streamed
response stay as they were: each test checks the decision row on its own, and
the totals are the response's plus the decision's (``with_decision``).
"""

import asyncio
import io
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.content.prompts import default_registry
from app.factory import create_app
from app.interview.workflow.prompts import PROMPTS_DIR
from app.interview.workflow.turn_graph import MAX_OUTPUT_TOKENS
from app.llm.contracts import ModelConfig, ModelPricing, TextDelta, Usage, UsageReport
from app.llm.fake import (
    DEMO_DECISION_JSON,
    FakeLlmAdapter,
    FakePause,
    FakeStream,
    FakeStructured,
    StreamFixture,
    load_fixture,
)
from app.llm.gateway import LlmGateway
from app.observability.logging import configure_logging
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
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "llm_streams"
REQUEST_ID = "req-rea-74-test"
KEY_SENTINEL = "sk-SENTINELKEY000000000000000000000"
CANDIDATE_SENTINEL = "CANDIDATE-SENTINEL-7f3a I would shard by hash."


async def _no_sleep(_: float) -> None:
    return None


# What every turn's decision call reports here (M02): measured, with nothing cached.
DECISION_USAGE = Usage(input_tokens=100, output_tokens=20, cached_input_tokens=0, total_tokens=120)


def measured_decision() -> FakeStructured:
    return FakeStructured(DEMO_DECISION_JSON, usage=DECISION_USAGE)


def decision_cost(pricing: ModelPricing | None) -> Decimal | None:
    """The decision's cost at the fixture's prices (D13): unknown when unpriced."""
    if pricing is None:
        return None
    assert DECISION_USAGE.input_tokens is not None and DECISION_USAGE.output_tokens is not None
    return (
        pricing.input_per_token * DECISION_USAGE.input_tokens
        + pricing.output_per_token * DECISION_USAGE.output_tokens
    )


def with_decision(
    totals: dict[str, Any], pricing: ModelPricing | None, turns: int = 1
) -> dict[str, Any]:
    """M01 session totals plus ``turns`` decision calls."""
    cost = decision_cost(pricing)
    return {
        "input_tokens": totals["input_tokens"] + 100 * turns,
        "output_tokens": totals["output_tokens"] + 20 * turns,
        "cached_input_tokens": totals["cached_input_tokens"],
        "estimated_cost_usd": pytest.approx(
            totals["estimated_cost_usd"] + float(cost or 0) * turns
        ),
        "incomplete": totals["incomplete"] or cost is None,
    }


def split(rows: list[LlmCall]) -> tuple[LlmCall, list[LlmCall]]:
    """The turn's decision row, then its response rows."""
    decision, *responses = rows
    assert decision.task == "decision"
    assert all(row.task == "response" for row in responses)
    return decision, responses


@dataclass
class FixtureGateways:
    """Each turn attempt plays the next fixture, with its pricing, and retries at once.
    Its decision call reports ``DECISION_USAGE``."""

    fixtures: list[StreamFixture]
    adapters: list[FakeLlmAdapter] = field(default_factory=list)

    def __call__(
        self, provider: str, model_config: ModelConfig, recorder: Any, tracer: Any = None
    ) -> LlmGateway:
        fixture = self.fixtures.pop(0)
        adapter = FakeLlmAdapter(
            provider,
            script=fixture.script,
            pricing=fixture.pricing,
            structured=[measured_decision()],
        )
        self.adapters.append(adapter)
        return LlmGateway(
            provider, adapter, model_config=model_config, recorder=recorder, sleep=_no_sleep
        )


def fixture(name: str) -> StreamFixture:
    return load_fixture(FIXTURES / f"{name}.yaml")


def scripted(*streams: FakeStream) -> StreamFixture:
    return StreamFixture(script=list(streams), pricing=None)


def app_with(settings: Settings, gateways: FixtureGateways) -> tuple[FastAPI, io.StringIO]:
    """The app plus a buffer that receives its JSON log lines."""
    app = create_app(settings, gateway_factory=gateways)
    logs = io.StringIO()
    configure_logging(settings, stream=logs)
    return app, logs


async def post_turn(
    client: httpx.AsyncClient, session_id: uuid.UUID, content: str = "Let's start."
) -> httpx.Response:
    return await client.post(
        f"/api/sessions/{session_id}/turns",
        json={"client_turn_id": str(uuid.uuid4()), "content": content},
        headers={**MUTATION, "X-Request-ID": REQUEST_ID},
    )


async def rows_of(sessionmaker: Maker, session_id: uuid.UUID) -> list[LlmCall]:
    async with sessionmaker() as db:
        result = await db.execute(
            select(LlmCall)
            .where(LlmCall.session_id == session_id)
            .order_by(LlmCall.started_at, LlmCall.attempt)
        )
        return list(result.scalars().all())


def log_events(logs: io.StringIO, name: str) -> list[dict[str, Any]]:
    lines = [json.loads(line) for line in logs.getvalue().splitlines() if line.startswith("{")]
    return [line for line in lines if line.get("event") == name]


# --- Fixture-driven rows, events and totals -------------------------------------------

PRICED = "fake-fixture"


@dataclass(frozen=True)
class Expected:
    # (attempt, status, error_code, input, output, cached, reasoning, total, cost, source)
    rows: list[tuple[Any, ...]]
    totals: dict[str, Any]


CASES: dict[str, Expected] = {
    "full_usage": Expected(
        rows=[(1, "succeeded", None, 1000, 200, 0, None, 1200, Decimal("0.001650"), PRICED)],
        totals={
            "input_tokens": 1000,
            "output_tokens": 200,
            "cached_input_tokens": 0,
            "estimated_cost_usd": 0.00165,
            "incomplete": False,
        },
    ),
    "missing_usage": Expected(
        rows=[(1, "succeeded", None, None, None, None, None, None, None, None)],
        totals={
            "input_tokens": 0,
            "output_tokens": 0,
            "cached_input_tokens": 0,
            "estimated_cost_usd": 0.0,
            "incomplete": True,
        },
    ),
    "unpriced_model": Expected(
        rows=[(1, "succeeded", None, 1000, 200, 0, None, 1200, None, None)],
        totals={
            "input_tokens": 1000,
            "output_tokens": 200,
            "cached_input_tokens": 0,
            "estimated_cost_usd": 0.0,
            "incomplete": True,
        },
    ),
    "cached_tokens": Expected(
        rows=[(1, "succeeded", None, 1000, 200, 400, 50, 1200, Decimal("0.001380"), PRICED)],
        totals={
            "input_tokens": 1000,
            "output_tokens": 200,
            "cached_input_tokens": 400,
            "estimated_cost_usd": 0.00138,
            "incomplete": False,
        },
    ),
    "retried_three_attempts": Expected(
        rows=[
            (1, "failed", "provider_rate_limited", *[None] * 7),
            (2, "failed", "provider_unavailable", *[None] * 7),
            (3, "succeeded", None, 1000, 200, 0, None, 1200, Decimal("0.001650"), PRICED),
        ],
        # The failed attempts reported no usage: unknown, so the totals are incomplete.
        totals={
            "input_tokens": 1000,
            "output_tokens": 200,
            "cached_input_tokens": 0,
            "estimated_cost_usd": 0.00165,
            "incomplete": True,
        },
    ),
}


def _row_tuple(row: LlmCall) -> tuple[Any, ...]:
    return (
        row.attempt,
        row.status,
        row.error_code,
        row.input_tokens,
        row.output_tokens,
        row.cached_input_tokens,
        row.reasoning_tokens,
        row.total_tokens,
        row.estimated_cost_usd,
        row.pricing_source,
    )


@pytest.mark.parametrize("name", sorted(CASES))
async def test_fixture_rows_events_and_totals(
    name: str, sessionmaker: Maker, test_settings: Settings
) -> None:
    expected = CASES[name]
    pricing = fixture(name).pricing
    app, _ = app_with(fake_mode(test_settings), FixtureGateways([fixture(name)]))
    async with serve(app) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id)).text)
        view = (await client.get(f"/api/sessions/{session_id}")).json()

    assert events[-1].event == "turn_completed"
    rows = await rows_of(sessionmaker, session_id)
    decision, responses = split(rows)
    cost = decision_cost(pricing)
    assert _row_tuple(decision) == (
        1,
        "succeeded",
        None,
        100,
        20,
        0,
        None,
        120,
        None if cost is None else cost.quantize(Decimal("0.000001")),
        None if cost is None else PRICED,
    )
    assert [_row_tuple(row) for row in responses] == expected.rows

    usage_events = [e.payload["data"] for e in events if e.event == "usage_updated"]
    assert len(usage_events) == len(rows)
    for row, data in zip(rows, usage_events, strict=True):
        assert data["call"] == {
            "llm_call_id": str(row.id),
            "input_tokens": row.input_tokens,
            "output_tokens": row.output_tokens,
            "cached_input_tokens": row.cached_input_tokens,
            "reasoning_tokens": row.reasoning_tokens,
            "estimated_cost_usd": (
                None if row.estimated_cost_usd is None else float(row.estimated_cost_usd)
            ),
            "ttft_ms": row.ttft_ms,
            "latency_ms": row.latency_ms,
        }
    assert usage_events[-1]["session_totals"] == with_decision(expected.totals, pricing)
    assert view["usage_totals"] == with_decision(expected.totals, pricing)


async def test_totals_after_each_row_are_the_totals_at_that_point(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    app, _ = app_with(
        fake_mode(test_settings), FixtureGateways([fixture("retried_three_attempts")])
    )
    async with serve(app) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id)).text)
    totals = [e.payload["data"]["session_totals"] for e in events if e.event == "usage_updated"]
    # The decision first (measured and priced), then the three response attempts.
    assert [(t["input_tokens"], t["incomplete"]) for t in totals] == [
        (100, False),
        (100, True),
        (100, True),
        (1100, True),
    ]


async def test_totals_add_up_across_turns_and_a_new_session_starts_at_zero(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    gateways = FixtureGateways([fixture("full_usage"), fixture("cached_tokens")])
    app, _ = app_with(fake_mode(test_settings), gateways)
    async with serve(app) as client:
        session_id = await new_session(client)
        await post_turn(client, session_id)
        await post_turn(client, session_id)
        totals = (await client.get(f"/api/sessions/{session_id}")).json()["usage_totals"]
        fresh = await new_session(client)
        empty = (await client.get(f"/api/sessions/{fresh}")).json()["usage_totals"]

    m01_totals = {
        "input_tokens": 2000,
        "output_tokens": 400,
        "cached_input_tokens": 400,
        "estimated_cost_usd": 0.00303,
        "incomplete": False,
    }
    assert totals == with_decision(m01_totals, fixture("full_usage").pricing, turns=2)
    assert empty == {
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_input_tokens": 0,
        "estimated_cost_usd": 0.0,
        "incomplete": False,
    }


# --- Identity and correlation --------------------------------------------------------


async def test_a_row_carries_versions_identity_and_correlation(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    app, _ = app_with(fake_mode(test_settings), FixtureGateways([fixture("full_usage")]))
    async with serve(app) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id)).text)

    decision, (row,) = split(await rows_of(sessionmaker, session_id))
    for call in (decision, row):
        assert call.session_id == session_id
        assert str(call.turn_id) == events[0].payload["turn_id"]
        assert call.request_id == REQUEST_ID
        assert call.parent_execution_id is None
        assert (call.provider, call.adapter) == ("openai", "fake")
        assert call.model_requested == "gpt-5.4-mini"
        assert call.started_at <= call.finished_at

    # M03 A2 (REA-18): ``<task>@<N>`` from the manifest, and the digest of the
    # exact template the call used (the phase's files, joined).
    assert (row.prompt_id, row.prompt_version) == ("response", "response@5")
    assert row.prompt_sha256 == default_registry().source("response", "problem_introduction").sha256
    assert (row.task, row.profile) == ("response", "balanced")
    assert row.model_reported == "fake-model-2026-01-01"
    assert row.params == {
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "stream": True,
        "response_format": "text",
        "first_chunk_timeout_s": 45,
        "idle_timeout_s": 30,
        "total_timeout_s": 120,
    }
    assert row.ttft_ms is not None and row.latency_ms is not None
    assert row.latency_ms >= row.ttft_ms >= 0

    assert (decision.prompt_id, decision.prompt_version) == ("decision", "decision@6")
    assert decision.prompt_sha256 == (
        default_registry().source("decision", "problem_introduction").sha256
    )
    # M03 D13 (REA-31): how each call's context was built, and the estimate
    # against the reported input tokens (null when the provider reported none).
    for call, policy in ((decision, "decision-context@5"), (row, "response-context@4")):
        meta = call.context_meta
        assert meta is not None and meta["policy_version"] == policy
        expected = meta["estimated_input_tokens"] / call.input_tokens if call.input_tokens else None
        assert meta["estimate_error_ratio"] == expected
    assert row.input_tokens is not None and row.context_meta["estimate_error_ratio"] is not None  # type: ignore[index]
    assert (decision.task, decision.profile) == ("decision", "fast")
    assert decision.model_reported == "fake-model"
    assert decision.params == {
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "stream": False,
        "response_format": "json_schema",
        "first_chunk_timeout_s": None,
        "idle_timeout_s": None,
        "total_timeout_s": 45,
        # M05 (REA-80): the decision is a decision step; a tool-less phase
        # offers no tools, and the checked capabilities are recorded.
        "tools_offered": 0,
        # M07 A1 (approved for REA-77): one D4 status per capability.
        "capabilities": {
            "structured_output": "verified",
            "tool_calling": "verified",
            "tools_with_structured_output": "verified",
            "streaming": "verified",
            "streaming_usage": "verified",
            "cost_known": "verified",
            "parallel_tool_calls": "verified",
            "warnings": [],
        },
    }
    assert decision.ttft_ms is None, "nothing streams: there is no first token"
    assert decision.latency_ms is not None


# --- Failed and cancelled turns -------------------------------------------------------


async def test_a_failed_turn_keeps_its_rows(sessionmaker: Maker, test_settings: Settings) -> None:
    app, _ = app_with(fake_mode(test_settings), FixtureGateways([fixture("interrupted")]))
    async with serve(app) as client:
        session_id = await new_session(client)
        events = parse_sse((await post_turn(client, session_id)).text)
        view = (await client.get(f"/api/sessions/{session_id}")).json()

    assert events[-1].payload["data"]["code"] == "stream_interrupted"
    assert view["turns"][0]["status"] == "failed"
    decision, (row,) = split(await rows_of(sessionmaker, session_id))
    assert decision.status == "succeeded"
    assert (row.status, row.error_code, row.input_tokens, row.estimated_cost_usd) == (
        "failed",
        "stream_interrupted",
        None,
        None,
    )
    assert view["usage_totals"]["incomplete"] is True


@dataclass
class KeyDeletedGateways:
    """REA-113: the first turn plays a fully measured fixture; later turns use the real
    OpenAI adapter, which reads the app's credential store on every call. No network:
    with the key deleted, the adapter refuses before LiteLLM is called."""

    app: FastAPI | None = None
    built: int = 0

    def __call__(
        self, provider: str, model_config: ModelConfig, recorder: Any, tracer: Any = None
    ) -> LlmGateway:
        from app.llm.adapters.openai import OpenAIAdapter

        self.built += 1
        adapter: Any
        if self.built == 1:
            measured = fixture("full_usage")
            adapter = FakeLlmAdapter(
                provider,
                script=measured.script,
                pricing=measured.pricing,
                structured=[measured_decision()],
            )
        else:
            assert self.app is not None
            adapter = OpenAIAdapter(key_provider=self.app.state.credentials.key_provider(provider))
        return LlmGateway(
            provider, adapter, model_config=model_config, recorder=recorder, sleep=_no_sleep
        )


async def test_a_deleted_key_writes_no_row_and_keeps_the_totals_complete(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """REA-113, decision 1a: a refusal before any call is not a provider attempt (D5)."""
    settings = Settings(
        database_url=test_settings.database_url, llm_adapter="litellm", openai_api_key=None
    )
    gateways = KeyDeletedGateways()
    app, logs = app_with(settings, gateways)
    gateways.app = app
    key_url = "/api/settings/providers/openai/key"
    async with serve(app) as client:
        assert (
            await client.put(key_url, json={"api_key": KEY_SENTINEL}, headers=MUTATION)
        ).status_code == 204
        session_id = await new_session(client)
        first = parse_sse((await post_turn(client, session_id)).text)
        assert (await client.delete(key_url, headers=MUTATION)).status_code == 204
        second = parse_sse((await post_turn(client, session_id)).text)
        view = (await client.get(f"/api/sessions/{session_id}")).json()

    assert first[-1].event == "turn_completed"
    assert second[-1].event == "error"
    assert second[-1].payload["data"]["code"] == "provider_key_missing"
    assert second[-1].payload["data"]["user_action"] == "configure_key"
    assert [e.event for e in second if e.event == "usage_updated"] == []
    assert [t["status"] for t in view["turns"]] == ["completed", "failed"]
    assert view["turns"][1]["error_code"] == "provider_key_missing"

    # Only the first turn's two measured calls; the refused decision call left no row.
    rows = await rows_of(sessionmaker, session_id)
    assert [(r.task, r.status, r.adapter) for r in rows] == [
        ("decision", "succeeded", "fake"),
        ("response", "succeeded", "fake"),
    ]
    assert view["usage_totals"]["incomplete"] is False
    assert view["usage_totals"]["input_tokens"] == 1100

    (refused,) = log_events(logs, "llm_call_refused")
    assert refused["error_code"] == "provider_key_missing"
    assert refused["session_id"] == str(session_id)
    assert refused["turn_id"] == view["turns"][1]["id"]
    assert KEY_SENTINEL not in logs.getvalue()


async def test_a_cancelled_turn_keeps_its_row_with_the_usage_that_arrived(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    usage = Usage(input_tokens=300, output_tokens=2, cached_input_tokens=0)
    slow = FakeStream(
        (TextDelta(text="Hello"), UsageReport(usage=usage), FakePause(30), TextDelta(text="never"))
    )
    app, _ = app_with(fake_mode(test_settings), FixtureGateways([scripted(slow)]))
    async with serve(app) as client:
        session_id = await new_session(client)
        received = await _stream_then_disconnect(
            app,
            f"/api/sessions/{session_id}/turns",
            {"client_turn_id": str(uuid.uuid4()), "content": "please wait"},
        )
    turn_id = parse_sse(received.decode())[0].payload["turn_id"]
    turn = await _wait_until_not_running(sessionmaker, turn_id)
    assert turn.status == "cancelled"

    rows: list[LlmCall] = []
    for _ in range(100):  # the record write is shielded and may land just after
        rows = await rows_of(sessionmaker, session_id)
        if len(rows) == 2:
            break
        await asyncio.sleep(0.02)
    decision, (row,) = split(rows)
    assert decision.status == "succeeded"
    assert (row.status, row.error_code) == ("cancelled", None)
    assert (row.input_tokens, row.output_tokens) == (300, 2)
    assert row.estimated_cost_usd is None  # the fake model is unpriced here


# --- Privacy ------------------------------------------------------------------------


def _prompt_lines() -> list[str]:
    """Every line of every prompt file (the M01 baseline and the M02 prompts)."""
    return [
        line.strip()
        for path in sorted(PROMPTS_DIR.rglob("*.md"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if len(line.strip()) >= 20 and "{" not in line
    ]


async def test_no_key_prompt_or_candidate_text_in_rows_or_the_log(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    # Limit: fake mode never reads the key, so the key check guards the settings
    # path only. That no key reaches a row is structural: ``AttemptRecord`` has no
    # field that could hold one, and rows are built from it alone.
    settings = fake_mode(test_settings, openai_api_key=KEY_SENTINEL)
    gateways = FixtureGateways([fixture("full_usage"), fixture("interrupted")])
    app, logs = app_with(settings, gateways)
    async with serve(app) as client:
        session_id = await new_session(client)
        await post_turn(client, session_id, CANDIDATE_SENTINEL)
        await post_turn(client, session_id, CANDIDATE_SENTINEL + " again")

    rows = await rows_of(sessionmaker, session_id)
    assert len(rows) == 4  # a decision and a response per turn
    stored = json.dumps(
        [{c.key: getattr(row, c.key) for c in LlmCall.__table__.columns} for row in rows],
        default=str,
    )
    finished = log_events(logs, "llm_call_finished")
    assert len(finished) == 4
    logged = json.dumps(finished)
    for text in (stored, logged):
        assert KEY_SENTINEL not in text
        assert "CANDIDATE-SENTINEL" not in text
        for line in _prompt_lines():
            assert line not in text


async def test_the_log_line_has_ids_and_readable_usage(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    app, logs = app_with(fake_mode(test_settings), FixtureGateways([fixture("cached_tokens")]))
    async with serve(app) as client:
        session_id = await new_session(client)
        await post_turn(client, session_id)

    _, (row,) = split(await rows_of(sessionmaker, session_id))
    (line,) = [e for e in log_events(logs, "llm_call_finished") if e["task"] == "response"]
    assert line["llm_call_id"] == str(row.id)
    assert line["session_id"] == str(session_id)
    assert line["turn_id"] == str(row.turn_id)
    assert line["request_id"] == REQUEST_ID
    assert (line["status"], line["attempt"], line["adapter"]) == ("succeeded", 1, "fake")
    # Not under *_tokens keys: the redaction pattern would mask them (REA-10).
    assert line["usage"] == {
        "input": 1000,
        "output": 200,
        "cached_input": 400,
        "reasoning": 50,
        "total": 1200,
    }
    assert line["estimated_cost_usd"] == pytest.approx(0.00138)
    assert line["pricing_source"] == PRICED
    assert line["ttft_ms"] == row.ttft_ms
    assert line["latency_ms"] == row.latency_ms


# --- Schema ----------------------------------------------------------------------------


def _row(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "task": "baseline_response",
        "profile": "balanced",
        "provider": "openai",
        "adapter": "fake",
        "model_requested": "gpt-5.4-mini",
        "prompt_id": "baseline/interviewer",
        "prompt_version": "1",
        "params": {},
        "attempt": 1,
        "status": "succeeded",
        "latency_ms": 1.0,
        "started_at": datetime.now(UTC),
        "finished_at": datetime.now(UTC),
    }
    values.update(overrides)
    return values


async def test_a_row_without_a_session_is_allowed(sessionmaker: Maker) -> None:
    async with sessionmaker() as db, db.begin():
        db.add(LlmCall(**_row()))


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "running"},
        {"adapter": "openai"},
        {"attempt": 0},
        {"session_id": uuid.uuid4()},
        {"turn_id": uuid.uuid4()},
        {"prompt_sha256": "not-a-digest"},
        {"prompt_sha256": "A" * 64},
    ],
)
async def test_the_schema_refuses_invalid_rows(
    sessionmaker: Maker, overrides: dict[str, Any]
) -> None:
    with pytest.raises(IntegrityError):
        async with sessionmaker() as db, db.begin():
            db.add(LlmCall(**_row(**overrides)))
