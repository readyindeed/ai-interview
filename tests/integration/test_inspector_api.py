"""The Execution Inspector routes against real PostgreSQL, keyless (M07 D9, A7; REA-93).

The session comes from the eval session runner in fake mode (REA-149): every
phase, the tool turns, an explicit finish and an explicit report, through the
app's own services. The inspector is then read over HTTP and compared with the
rows the workflow persisted.
"""

import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import insert, select, text, update

from app.config import Settings
from app.content.loader import load_catalog
from app.context.summaries import PhaseSummaryRow
from app.factory import create_app
from app.interview.models import Turn
from app.observability.llm_calls import report_job_usage_totals, session_usage_totals
from app.observability.logging import REDACTED
from app.observability.models import DebugTrace, LlmCall, ToolExecution
from app.reports.models import ReportJob
from app.settings.credentials import CredentialStore
from evals.dataset import SessionCase, load_cases
from evals.experiment import EXPERIMENTS_DIR, REPO_ROOT, ComparisonExperiment, load_experiment
from evals.runners.session import run_session_case
from tests.conftest import serve
from tests.integration.interview_fixtures import fake_mode
from tests.integration.report_fixtures import MUTATION, Maker
from tests.integration.report_fixtures import new_session as stored_session
from tests.integration.test_debug_traces import (
    Gateways,
    completed_turn,
    fake_turn,
    set_tracing,
    trace_rows,
)
from tests.integration.test_turns_api import new_session

DEV = REPO_ROOT / "evals/datasets/session/smoke/dev/cases.jsonl"
EXPERIMENT = EXPERIMENTS_DIR / "m07_session_smoke.yaml"
TRACES_URL = "/api/debug-traces"
# Not real credentials: the shape of an OpenAI key, and a marker for hidden reasoning.
KEY_SENTINEL = "sk-proj-SENTINELINSPECTOR0000000000"
THINKING_SENTINEL = "SENTINEL-thinking-7f3e"
AUTH_SENTINEL = "SENTINEL-authorization-21bd"
DOMAIN_TABLES = (
    "interview_sessions",
    "turns",
    "messages",
    "llm_calls",
    "tool_executions",
    "phase_summaries",
    "phase_transitions",
    "session_constraints",
    "canvas_revisions",
    "report_jobs",
    "feedback_reports",
    "criterion_results",
)


async def smoke_session(sessionmaker: Maker, settings: Settings) -> uuid.UUID:
    """The fake ``url-shortener-smoke`` case: tool turns, finish and report."""
    (case,) = [c for c in load_cases(DEV, SessionCase) if c.id == "url-shortener-smoke"]
    experiment = load_experiment(EXPERIMENT)
    assert isinstance(experiment, ComparisonExperiment)
    run = await run_session_case(
        sessionmaker,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        experiment=experiment,
        case=case,
        arm=experiment.arms[0],
    )
    assert run.report.outcome == "completed"
    return run.session_id


@pytest.fixture
async def client(test_settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    async with serve(create_app(fake_mode(test_settings))) as c:
        yield c


async def tree_of(client: httpx.AsyncClient, session_id: uuid.UUID) -> dict[str, Any]:
    response = await client.get(f"/api/inspector/sessions/{session_id}/executions")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def rows[T](sessionmaker: Maker, model: type[T], *where: Any) -> list[T]:
    async with sessionmaker() as db:
        return list((await db.execute(select(model).where(*where))).scalars())


def tree_calls(tree: dict[str, Any]) -> list[dict[str, Any]]:
    calls = [c for t in tree["turns"] for c in t["calls"]]
    calls += [c for j in tree["report_jobs"] for a in j["attempts"] for c in a["calls"]]
    return calls + tree["other_calls"]


# --- AC1: the tree matches the persisted rows ------------------------------------------


async def test_the_tree_matches_the_persisted_rows_of_a_session_with_tools_and_a_report(
    sessionmaker: Maker, test_settings: Settings, client: httpx.AsyncClient
) -> None:
    session_id = await smoke_session(sessionmaker, test_settings)
    tree = await tree_of(client, session_id)

    calls = await rows(sessionmaker, LlmCall, LlmCall.session_id == session_id)
    tools = await rows(sessionmaker, ToolExecution, ToolExecution.session_id == session_id)
    summaries = await rows(sessionmaker, PhaseSummaryRow, PhaseSummaryRow.session_id == session_id)
    jobs = await rows(sessionmaker, ReportJob, ReportJob.session_id == session_id)
    turns = await rows(sessionmaker, Turn, Turn.session_id == session_id)
    assert tools and summaries and jobs  # the case exercises all of them

    # Every call exactly once, where its row says it belongs.
    listed = tree_calls(tree)
    assert sorted(c["id"] for c in listed) == sorted(str(c.id) for c in calls)
    assert tree["call_count"] == len(calls)
    by_id = {str(c.id): c for c in calls}
    for turn in tree["turns"]:
        for call in turn["calls"]:
            assert str(by_id[call["id"]].turn_id) == turn["id"]
            assert by_id[call["id"]].report_job_id is None
    assert tree["other_calls"] == []
    assert [t["id"] for t in tree["turns"]] == [
        str(t.id) for t in sorted(turns, key=lambda t: t.seq)
    ]

    # Report calls under their job (report_job_id), grouped per job attempt.
    (job,) = jobs
    (job_node,) = tree["report_jobs"]
    assert job_node["id"] == str(job.id) and job_node["status"] == job.status
    job_calls = [c for c in calls if c.report_job_id == job.id]
    assert job_node["call_count"] == len(job_calls) > 0
    for attempt in job_node["attempts"]:
        for call in attempt["calls"]:
            assert by_id[call["id"]].report_job_id == job.id
            assert call["parent_execution_id"] == attempt["parent_execution_id"]
    report_tasks = {c["task"] for a in job_node["attempts"] for c in a["calls"]}
    assert report_tasks == {"report_criterion_eval", "report_synthesis"}

    # Tool executions under the call that requested them.
    listed_tools = {t["id"]: c["id"] for c in listed for t in c["tool_executions"]}
    assert listed_tools == {str(t.id): str(t.llm_call_id) for t in tools}
    assert {t["tool_name"] for c in listed for t in c["tool_executions"]} >= {
        "estimate_capacity",
        "inspect_canvas",
        "add_constraint",
    }

    assert sorted(s["id"] for s in tree["phase_summaries"]) == sorted(str(s.id) for s in summaries)
    for node in tree["phase_summaries"]:
        assert node["llm_call_id"] in by_id

    # Field values as stored; totals as the session view computes them.
    for call in listed:
        row = by_id[call["id"]]
        assert call["input_tokens"] == row.input_tokens
        assert call["latency_ms"] == row.latency_ms
        assert call["prompt_version"] == row.prompt_version
        assert "params" not in call
    usage = await session_usage_totals(sessionmaker, session_id)
    assert tree["usage_totals"] == usage.model_dump()

    # The report job view: the same calls, the job's own usage.
    detail = (await client.get(f"/api/inspector/report-jobs/{job.id}")).json()
    assert detail["job"] == job_node
    assert (
        detail["usage_totals"] == (await report_job_usage_totals(sessionmaker, job.id)).model_dump()
    )
    assert "error_message" not in detail["job"]


async def test_execution_detail_links_the_committed_decision_only_to_its_deciding_call(
    sessionmaker: Maker, test_settings: Settings, client: httpx.AsyncClient
) -> None:
    session_id = await smoke_session(sessionmaker, test_settings)
    tree = await tree_of(client, session_id)
    tool_turn = next(t for t in tree["turns"] if any(c["tool_executions"] for c in t["calls"]))
    decisions = [c for c in tool_turn["calls"] if c["task"] == "decision"]
    assert len(decisions) >= 2  # a tool step, then the decision
    details = [(await client.get(f"/api/inspector/executions/{c['id']}")).json() for c in decisions]

    async with sessionmaker() as db:
        turn = await db.get(Turn, uuid.UUID(tool_turn["id"]))
    assert turn is not None and turn.decision is not None
    assert tool_turn["committed_decision"] == turn.decision
    linked = [d for d in details if d["committed_turn_decision"] is not None]
    assert len(linked) == 1
    assert linked[0]["committed_turn_decision"] == turn.decision
    assert linked[0]["call"]["id"] == decisions[-1]["id"]
    # The tool step's detail carries its tool executions, the decision does not.
    assert details[0]["call"]["tool_executions"] == decisions[0]["tool_executions"] != []
    assert details[0]["context_meta"] is not None

    # A report call: no traces, and the detail says why.
    report_call = tree["report_jobs"][0]["attempts"][0]["calls"][0]
    report = (await client.get(f"/api/inspector/executions/{report_call['id']}")).json()
    assert report["traces"] == [] and report["traces_note"]
    assert report["committed_turn_decision"] is None


async def test_a_failed_decision_call_never_carries_the_committed_decision(
    sessionmaker: Maker, test_settings: Settings, client: httpx.AsyncClient
) -> None:
    session_id = await smoke_session(sessionmaker, test_settings)
    tree = await tree_of(client, session_id)
    turn = tree["turns"][0]
    deciding = [c for c in turn["calls"] if c["task"] == "decision"][-1]
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(LlmCall)
            .where(LlmCall.id == uuid.UUID(deciding["id"]))
            .values(status="failed", error_code="provider_unavailable")
        )
    detail = (await client.get(f"/api/inspector/executions/{deciding['id']}")).json()
    assert detail["committed_turn_decision"] is None


async def test_unknown_values_are_null_never_zero(
    sessionmaker: Maker, test_settings: Settings, client: httpx.AsyncClient
) -> None:
    session_id = await stored_session(sessionmaker, test_settings)
    call_id = uuid.uuid4()
    async with sessionmaker() as db, db.begin():
        await db.execute(
            insert(LlmCall).values(
                id=call_id,
                session_id=session_id,
                task="decision",
                profile="fast",
                provider="openai",
                adapter="fake",
                model_requested="gpt-test",
                prompt_id="decision",
                prompt_version="1",
                params={},
                attempt=1,
                status="failed",
                error_code="provider_unavailable",
                started_at=text("now()"),
                finished_at=text("now()"),
            )
        )
    tree = await tree_of(client, session_id)
    (call,) = tree["other_calls"]
    for field in (
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
        "reasoning_tokens",
        "total_tokens",
        "estimated_cost_usd",
        "ttft_ms",
        "latency_ms",
        "model_reported",
    ):
        assert call[field] is None, field
    assert tree["usage_totals"]["incomplete"] is True


@pytest.mark.parametrize(
    "path",
    [
        "/api/inspector/sessions/{id}/executions",
        "/api/inspector/executions/{id}",
        "/api/inspector/report-jobs/{id}",
    ],
)
async def test_unknown_ids_are_404_not_found(client: httpx.AsyncClient, path: str) -> None:
    response = await client.get(path.format(id=uuid.uuid4()))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    malformed = await client.get(path.format(id="not-a-uuid"))
    assert malformed.status_code == 422


async def test_the_inspector_is_read_only(client: httpx.AsyncClient) -> None:
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        response = await client.request(
            method, f"/api/inspector/executions/{uuid.uuid4()}", headers=MUTATION
        )
        assert response.status_code == 405, method


# --- AC2: sentinel keys and thinking are never shown -----------------------------------


async def test_sentinel_keys_and_thinking_are_absent_from_every_response(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await smoke_session(sessionmaker, test_settings)
    planted = {
        "authorization": f"Bearer {AUTH_SENTINEL}",
        "api_key": KEY_SENTINEL,
        "reasoning": THINKING_SENTINEL,
        "thinking_blocks": [THINKING_SENTINEL],
        "text": f"<thinking>{THINKING_SENTINEL}</thinking>Answer with {KEY_SENTINEL}.",
        # A secret in a key, nested.
        "headers": {KEY_SENTINEL: "value", "nested": [{KEY_SENTINEL: 1}]},
    }
    # Provider-controlled flat strings.
    flat = f"{KEY_SENTINEL}<think>{THINKING_SENTINEL}</think>"
    async with sessionmaker() as db, db.begin():
        calls = list(
            (await db.execute(select(LlmCall).where(LlmCall.session_id == session_id))).scalars()
        )
        for call in calls:
            # Rows written around the write-time redaction: the read side must hold.
            await db.execute(
                insert(DebugTrace).values(
                    session_id=session_id,
                    turn_id=call.turn_id,
                    report_job_id=call.report_job_id,
                    llm_call_id=call.id,
                    execution_id=uuid.uuid4(),
                    kind="llm_response",
                    payload=planted,
                    payload_bytes=1,
                    truncated=False,
                    redaction_version="1",
                )
            )
            meta = call.context_meta or {}
            await db.execute(
                update(LlmCall)
                .where(LlmCall.id == call.id)
                .values(
                    context_meta={**meta, "thinking": THINKING_SENTINEL, KEY_SENTINEL: 1},
                    model_reported=flat,
                    model_requested=flat,
                    pricing_source=flat,
                    error_code=flat,
                )
            )
        turns = list(
            (await db.execute(select(Turn).where(Turn.session_id == session_id))).scalars()
        )
        for turn in turns:
            if turn.decision is not None:
                await db.execute(
                    update(Turn)
                    .where(Turn.id == turn.id)
                    .values(
                        decision={
                            **turn.decision,
                            "reasoning": THINKING_SENTINEL,
                            KEY_SENTINEL: {"inner": KEY_SENTINEL},
                        }
                    )
                )
        await db.execute(
            update(ToolExecution)
            .where(ToolExecution.session_id == session_id)
            .values(
                tool_name=KEY_SENTINEL,  # the column holds at most 64 characters
                result_meta={
                    "thinking": THINKING_SENTINEL,
                    "note": KEY_SENTINEL,
                    KEY_SENTINEL: [{KEY_SENTINEL: 2}],
                },
            )
        )
        jobs = list(
            (
                await db.execute(select(ReportJob.id).where(ReportJob.session_id == session_id))
            ).scalars()
        )

    app = create_app(fake_mode(test_settings))
    async with serve(app) as client:
        put = await client.put(
            "/api/settings/providers/openai/key", json={"api_key": KEY_SENTINEL}, headers=MUTATION
        )
        assert put.status_code == 204
        bodies = [(await client.get(f"/api/inspector/sessions/{session_id}/executions")).text]
        bodies += [
            (await client.get(f"/api/inspector/executions/{call.id}")).text for call in calls
        ]
        bodies += [(await client.get(f"/api/inspector/report-jobs/{job}")).text for job in jobs]

    assert len(bodies) == 1 + len(calls) + len(jobs)
    for body in bodies:
        json.loads(body)
        for secret in (KEY_SENTINEL, THINKING_SENTINEL, AUTH_SENTINEL):
            assert secret not in body
    # The traces are still there, redacted.
    assert REDACTED in bodies[1]
    tree = json.loads(bodies[0])
    tool = next(t for c in tree_calls(tree) for t in c["tool_executions"])
    assert tool["tool_name"] == REDACTED
    assert REDACTED in tool["result_meta"]
    assert tree_calls(tree)[0]["model_reported"] == REDACTED


# --- Session scope: a foreign ID never pulls in another session ------------------------


async def test_children_of_another_session_never_join_a_response(
    sessionmaker: Maker, test_settings: Settings, client: httpx.AsyncClient
) -> None:
    """Rows of session B that store IDs of session A's call, turn or job stay out
    of every view of A (the foreign keys do not check that the sessions match)."""
    a = await smoke_session(sessionmaker, test_settings)
    b = await stored_session(sessionmaker, test_settings)
    tree = await tree_of(client, a)
    turn = next(t for t in tree["turns"] if any(c["tool_executions"] for c in t["calls"]))
    tool_call = next(c for c in turn["calls"] if c["tool_executions"])
    deciding = [c for c in turn["calls"] if c["task"] == "decision"][-1]
    job_id = tree["report_jobs"][0]["id"]
    before = {
        "tree": tree,
        "tool": (await client.get(f"/api/inspector/executions/{tool_call['id']}")).json(),
        "deciding": (await client.get(f"/api/inspector/executions/{deciding['id']}")).json(),
        "job": (await client.get(f"/api/inspector/report-jobs/{job_id}")).json(),
    }
    foreign_call = uuid.uuid4()
    async with sessionmaker() as db, db.begin():
        await db.execute(
            insert(LlmCall).values(
                id=foreign_call,
                session_id=b,
                turn_id=uuid.UUID(turn["id"]),
                report_job_id=uuid.UUID(job_id),
                task="decision",
                profile="fast",
                provider="openai",
                adapter="fake",
                model_requested="gpt-foreign",
                prompt_id="decision",
                prompt_version="1",
                params={},
                attempt=9,
                status="succeeded",
                input_tokens=1000,
                output_tokens=1000,
                cached_input_tokens=0,
                estimated_cost_usd=5,
                started_at=text("now() + interval '1 hour'"),
                finished_at=text("now() + interval '1 hour'"),
            )
        )
        await db.execute(
            insert(ToolExecution).values(
                session_id=b,
                turn_id=uuid.UUID(turn["id"]),
                turn_attempt=1,
                llm_call_id=uuid.UUID(tool_call["id"]),
                iteration=4,
                sequence=99,
                tool_name="foreign_tool",
                provider_tool_call_id="foreign",
                phase="deep_dive",
                status="succeeded",
                result_meta={},
            )
        )
        await db.execute(
            insert(DebugTrace).values(
                session_id=b,
                llm_call_id=uuid.UUID(tool_call["id"]),
                execution_id=uuid.uuid4(),
                kind="llm_response",
                payload={"text": "foreign"},
                payload_bytes=1,
                truncated=False,
                redaction_version="1",
            )
        )
    after = {
        "tree": await tree_of(client, a),
        "tool": (await client.get(f"/api/inspector/executions/{tool_call['id']}")).json(),
        "deciding": (await client.get(f"/api/inspector/executions/{deciding['id']}")).json(),
        "job": (await client.get(f"/api/inspector/report-jobs/{job_id}")).json(),
    }
    assert after == before
    assert before["deciding"]["committed_turn_decision"] is not None
    # The foreign call itself is B's: it shows no child of A, and no decision of A.
    foreign = (await client.get(f"/api/inspector/executions/{foreign_call}")).json()
    assert foreign["committed_turn_decision"] is None
    assert foreign["call"]["tool_executions"] == [] and foreign["traces"] == []


# --- AC3: deleting traces leaves the domain data ---------------------------------------


async def table_counts(sessionmaker: Maker) -> dict[str, int]:
    counts: dict[str, int] = {}
    async with sessionmaker() as db:
        for table in (*DOMAIN_TABLES, "debug_traces"):
            # A fixed list of table names, never input.
            query = text(f"SELECT count(*) FROM {table}")  # noqa: S608
            counts[table] = (await db.execute(query)).scalar_one()
    return counts


async def plant_trace(sessionmaker: Maker, session_id: uuid.UUID) -> None:
    async with sessionmaker() as db, db.begin():
        await db.execute(
            insert(DebugTrace).values(
                session_id=session_id,
                execution_id=uuid.uuid4(),
                kind="prompt_rendered",
                payload={"task": "decision"},
                payload_bytes=1,
                truncated=False,
                redaction_version="1",
            )
        )


async def test_deleting_traces_per_session_and_all_leaves_every_domain_row(
    sessionmaker: Maker, test_settings: Settings, client: httpx.AsyncClient
) -> None:
    first = await smoke_session(sessionmaker, test_settings)
    second = await stored_session(sessionmaker, test_settings)
    for session_id in (first, first, second):
        await plant_trace(sessionmaker, session_id)
    before = await table_counts(sessionmaker)
    tree_before = await tree_of(client, first)
    assert before["debug_traces"] == 3 and before["feedback_reports"] == 1
    assert before["canvas_revisions"] > 0 and before["messages"] > 0

    one = await client.delete(TRACES_URL, params={"session_id": str(first)}, headers=MUTATION)
    assert one.status_code == 204
    assert await trace_rows(sessionmaker, first) == []
    assert len(await trace_rows(sessionmaker, second)) == 1
    after_one = await table_counts(sessionmaker)
    assert {t: after_one[t] for t in DOMAIN_TABLES} == {t: before[t] for t in DOMAIN_TABLES}
    assert await tree_of(client, first) == tree_before

    everything = await client.delete(TRACES_URL, headers=MUTATION)
    assert everything.status_code == 204
    after_all = await table_counts(sessionmaker)
    assert after_all["debug_traces"] == 0
    assert {t: after_all[t] for t in DOMAIN_TABLES} == {t: before[t] for t in DOMAIN_TABLES}


# --- AC4: tracing applies to later executions only and adds no call --------------------


@dataclass
class Started:
    client: httpx.AsyncClient
    gateways: Gateways
    app: FastAPI


@pytest.fixture
async def started(test_settings: Settings) -> AsyncIterator[Started]:
    gateways = Gateways([])
    app = create_app(fake_mode(test_settings), gateway_factory=gateways)
    async with serve(app) as c:
        yield Started(c, gateways, app)


async def test_tracing_on_affects_only_later_executions_and_adds_no_llm_call(
    sessionmaker: Maker, started: Started
) -> None:
    client, gateways = started.client, started.gateways
    gateways.queue.extend([fake_turn(), fake_turn()])
    session_id = await new_session(client)
    await completed_turn(client, session_id, "Ready.")
    await set_tracing(client, enabled=True)
    await completed_turn(client, session_id, "I would start with the requirements.")
    await set_tracing(client, enabled=False)

    tree = await tree_of(client, session_id)
    untraced, traced = tree["turns"]
    # Same calls per turn (decision then response); tracing added none.
    assert [c["task"] for c in untraced["calls"]] == ["decision", "response"]
    assert [c["task"] for c in traced["calls"]] == ["decision", "response"]
    async with sessionmaker() as db:
        stored = (
            await db.execute(
                text("SELECT count(*) FROM llm_calls WHERE session_id = :s"), {"s": session_id}
            )
        ).scalar_one()
    assert tree["call_count"] == stored == 4

    for call in untraced["calls"]:
        detail = (await client.get(f"/api/inspector/executions/{call['id']}")).json()
        assert detail["traces"] == []
    for call in traced["calls"]:
        detail = (await client.get(f"/api/inspector/executions/{call['id']}")).json()
        assert {t["kind"] for t in detail["traces"]} >= {"llm_request", "llm_response"}
