"""Requesting a report and reading its job (M06 D7, D8, A2, A6, A22; REA-37).

Real PostgreSQL, no provider key. The request itself calls no model. Since REA-64 the
job then starts in its own task; here its model never answers, so no call completes
and the app's shutdown interrupts it (the runner is tested in ``test_report_runner``).
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, text

from app.canvas.repository import CanvasRevisionRow
from app.config import Settings
from app.factory import create_app
from app.interview.models import Message
from app.llm.contracts import ModelCapabilities, ModelConfig
from app.llm.fake import FakeStructured
from app.llm.gateway import AttemptRecorder, AttemptTracer, LlmGateway
from app.observability.models import LlmCall
from app.reports import service
from app.reports.evidence import load_evidence
from app.reports.models import ReportJob
from tests.conftest import serve
from tests.integration.interview_fixtures import fake_mode
from tests.integration.report_fixtures import (
    MUTATION,
    Maker,
    add_turn,
    draw,
    finish,
    finished_session,
    new_session,
    set_session,
)
from tests.integration.test_decision_first_api import Adapters, adapter
from tests.integration.test_migrations import CRITERION_INSERT, REPORT_INSERT, _criterion, _report
from tests.integration.test_turn_commit import MOVE_ON
from tests.integration.test_turns_api import post_turn
from tests.report_eval_fixtures import CRITERIA
from tests.report_graph_fixtures import ReportModel

FAKE_KEY = "sk-test-key-for-checks-only"


class NoGateways:
    """Fails the test when anything asks for a model."""

    calls = 0

    def __call__(self, *args: object) -> Any:
        self.calls += 1
        raise AssertionError("a report request must not build an LLM gateway")


class SilentGateways:
    """The job's gateways: their model never answers."""

    def __init__(self) -> None:
        self.model = ReportModel(hold=tuple(CRITERIA))

    def __call__(
        self,
        provider: str,
        model_config: ModelConfig,
        recorder: AttemptRecorder,
        tracer: AttemptTracer | None,
    ) -> LlmGateway:
        return LlmGateway(provider, self.model, model_config=model_config, recorder=recorder)


@pytest.fixture
async def client(sessionmaker: Maker, test_settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    gateways = SilentGateways()
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as c:
        yield c


async def post(client: httpx.AsyncClient, session_id: uuid.UUID) -> httpx.Response:
    return await client.post(f"/api/sessions/{session_id}/report-jobs", json={}, headers=MUTATION)


def refused(response: httpx.Response) -> tuple[int, str]:
    error = response.json()["error"]
    assert set(error) == {"code", "message"}
    return response.status_code, error["code"]


async def jobs(maker: Maker) -> list[ReportJob]:
    async with maker() as db:
        return list((await db.execute(select(ReportJob))).scalars())


async def count(maker: Maker, model: Any) -> int:
    async with maker() as db:
        return (await db.execute(select(func.count()).select_from(model))).scalar_one()


async def execute(maker: Maker, statement: str, **params: Any) -> None:
    async with maker() as db, db.begin():
        await db.execute(text(statement), params)


# --- the request ------------------------------------------------------------------------------


async def test_a_request_creates_one_pending_job(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await finished_session(sessionmaker, test_settings)
    response = await post(client, session_id)
    assert response.status_code == 202
    body = response.json()
    assert set(body) == {"job"}
    job = body["job"]
    assert job == {
        "id": job["id"],
        "session_id": str(session_id),
        "status": "pending",
        "strategy": "parallel",
        "attempt": 1,
        "provider": "openai",
        "quality_model": "gpt-5.4-mini",
        "workflow_version": "report@1",
        "prompt_versions": {
            "report_criterion_eval": "report_criterion_eval@1",
            "report_single_pass_eval": "report_single_pass_eval@1",
            "report_synthesis": "report_synthesis@1",
        },
        "rubric_version": 1,
        "progress": {"total": 6, "done": 0, "failed": 0},
        "error": None,
        "created_at": job["created_at"],
        "started_at": None,
        "finished_at": None,
        "interrupted_at": None,
        "usage_totals": {
            "input_tokens": 0,
            "output_tokens": 0,
            "cached_input_tokens": 0,
            "estimated_cost_usd": 0.0,
            "incomplete": False,
        },
        "repeat_billing_possible": False,
    }
    assert job["created_at"] is not None

    # The job's task starts it; nothing else about it changes.
    async with asyncio.timeout(10):
        while (  # noqa: ASYNC110 -- a test polls what no event announces
            by_id := await client.get(f"/api/report-jobs/{job['id']}")
        ).json()["job"]["status"] == "pending":
            await asyncio.sleep(0.01)
    by_session = await client.get(f"/api/sessions/{session_id}/report-job")
    assert (by_id.status_code, by_session.status_code) == (200, 200)
    started = by_id.json()["job"]["started_at"]
    assert started is not None
    assert (
        by_id.json()
        == by_session.json()
        == {"job": {**job, "status": "running", "started_at": started}}
    )

    [row] = await jobs(sessionmaker)
    assert row.thread_id == f"report:{row.id}"
    assert await count(sessionmaker, LlmCall) == 0


async def test_a_job_view_sums_its_own_calls(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await finished_session(sessionmaker, test_settings)
    job_id = (await post(client, session_id)).json()["job"]["id"]
    insert = (
        "INSERT INTO llm_calls (id, session_id, report_job_id, task, profile, provider, adapter,"
        " model_requested, prompt_id, prompt_version, params, attempt, status, started_at,"
        " finished_at, input_tokens, output_tokens, cached_input_tokens, estimated_cost_usd)"
        " VALUES (:id, :sid, :job, 't', 'quality', 'openai', 'fake', 'm', 'p', 'p@1', '{}', 1,"
        " 'succeeded', now(), now(), :tokens, 5, 0, 0.5)"
    )
    for job, tokens in ((job_id, 10), (job_id, None), (None, 1000)):
        await execute(
            sessionmaker,
            insert,
            id=uuid.uuid4(),
            sid=session_id,
            job=None if job is None else uuid.UUID(job),
            tokens=tokens,
        )
    view = (await client.get(f"/api/report-jobs/{job_id}")).json()["job"]
    assert view["usage_totals"] == {
        "input_tokens": 10,
        "output_tokens": 10,
        "cached_input_tokens": 0,
        "estimated_cost_usd": 1.0,
        "incomplete": True,
    }


# --- refusals ---------------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["active", "paused"])
async def test_an_unfinished_session_is_refused(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings, status: str
) -> None:
    session_id = await new_session(sessionmaker, test_settings)
    if status == "paused":
        await set_session(sessionmaker, session_id, status="paused", active_since=None)
    assert refused(await post(client, session_id)) == (409, "session_not_finished")
    assert await jobs(sessionmaker) == []
    assert await count(sessionmaker, CanvasRevisionRow) == 0  # nothing was frozen


@pytest.mark.parametrize("version", [1, 2, 3])
async def test_a_session_with_an_older_snapshot_is_refused(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings, version: int
) -> None:
    session_id = await finished_session(sessionmaker, test_settings)
    await set_session(sessionmaker, session_id, snapshot_schema_version=version)
    assert refused(await post(client, session_id)) == (409, "report_unsupported_snapshot")


@pytest.mark.parametrize("status", ["pending", "running", "interrupted", "failed"])
async def test_an_open_job_refuses_another(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings, status: str
) -> None:
    session_id = await finished_session(sessionmaker, test_settings)
    assert (await post(client, session_id)).status_code == 202
    await execute(sessionmaker, "UPDATE report_jobs SET status = :s", s=status)
    assert refused(await post(client, session_id)) == (409, "report_job_exists")
    assert len(await jobs(sessionmaker)) == 1


async def test_the_index_is_the_final_guard(
    client: httpx.AsyncClient,
    sessionmaker: Maker,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the check blind, the database refuses, and it is the same 409."""
    session_id = await finished_session(sessionmaker, test_settings)
    assert (await post(client, session_id)).status_code == 202

    async def blind(*args: object) -> bool:
        return False

    monkeypatch.setattr(service, "_has_open_job", blind)
    assert refused(await post(client, session_id)) == (409, "report_job_exists")
    assert len(await jobs(sessionmaker)) == 1


async def test_ten_parallel_requests_create_one_job(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await finished_session(sessionmaker, test_settings)
    responses = await asyncio.gather(*(post(client, session_id) for _ in range(10)))
    assert sorted(r.status_code for r in responses) == [202] + [409] * 9
    assert {refused(r) for r in responses if r.status_code == 409} == {(409, "report_job_exists")}
    assert len(await jobs(sessionmaker)) == 1


async def test_a_key_is_needed(sessionmaker: Maker, test_settings: Settings) -> None:
    session_id = await finished_session(sessionmaker, test_settings)
    settings = fake_mode(test_settings, llm_adapter="litellm")
    async with serve(create_app(settings, gateway_factory=NoGateways())) as client:
        assert refused(await post(client, session_id)) == (422, "provider_key_missing")
    assert await jobs(sessionmaker) == []


@pytest.mark.parametrize(
    # M07 A1 (was unsupported 422 / unknown 202 / supported 202): only
    # ``known_incompatible`` refuses; a map that says no is ``unknown``.
    ("status", "expected"),
    [("known_incompatible", 422), ("unknown", 202), ("unverified", 202), ("verified", 202)],
)
async def test_the_quality_model_must_support_structured_output(
    sessionmaker: Maker,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    expected: int,
) -> None:
    asked: list[str] = []

    def capabilities(provider: str, model: str, litellm_model: str) -> ModelCapabilities:
        asked.append(litellm_model)
        return ModelCapabilities(structured_output=status)  # type: ignore[arg-type]

    monkeypatch.setattr("app.llm.adapters.openai.model_capabilities", capabilities)
    session_id = await finished_session(sessionmaker, test_settings)
    await set_session(
        sessionmaker,
        session_id,
        model_config={"fast": "f", "balanced": "b", "quality": "gpt-5.4-mini"},
    )
    settings = fake_mode(test_settings, llm_adapter="litellm", openai_api_key=FAKE_KEY)
    async with serve(create_app(settings, gateway_factory=SilentGateways())) as client:
        response = await post(client, session_id)
    assert response.status_code == expected
    if expected == 422:
        assert refused(response) == (422, "model_capability_missing")
        assert await jobs(sessionmaker) == []
    assert len(asked) == 1
    assert asked[0].endswith("gpt-5.4-mini")  # the Quality model, not the others


async def test_csrf_and_origin_rules_apply(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await finished_session(sessionmaker, test_settings)
    url = f"/api/sessions/{session_id}/report-jobs"
    origin = {"Origin": MUTATION["Origin"]}
    assert refused(await client.post(url, json={}, headers=origin)) == (403, "csrf_rejected")
    foreign = {**MUTATION, "Origin": "http://evil.example"}
    assert refused(await client.post(url, json={}, headers=foreign)) == (403, "forbidden_origin")
    assert await jobs(sessionmaker) == []


async def test_the_body_takes_no_evidence_ids(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await finished_session(sessionmaker, test_settings)
    url = f"/api/sessions/{session_id}/report-jobs"
    for body in ({"message_ids": ["x"]}, [], "x"):
        response = await client.post(url, json=body, headers=MUTATION)
        assert refused(response) == (422, "validation_error")


async def test_unknown_ids(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings
) -> None:
    missing = uuid.uuid4()
    assert refused(await post(client, missing)) == (404, "session_not_found")
    for path, code in (
        (f"/api/sessions/{missing}/report-job", "session_not_found"),
        (f"/api/sessions/{missing}/report", "session_not_found"),
        (f"/api/report-jobs/{missing}", "report_job_not_found"),
    ):
        assert refused(await client.get(path)) == (404, code)
    session_id = await finished_session(sessionmaker, test_settings)
    for path, code in (
        (f"/api/sessions/{session_id}/report-job", "report_job_not_found"),
        (f"/api/sessions/{session_id}/report", "report_not_found"),
    ):
        assert refused(await client.get(path)) == (404, code)


# --- the report -------------------------------------------------------------------------------


async def test_a_stored_report_is_read_and_refuses_another_request(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await finished_session(sessionmaker, test_settings)
    job_id = uuid.UUID((await post(client, session_id)).json()["job"]["id"])
    report = _report(job_id, session_id)
    ref = [{"kind": "message", "alias": "M1"}]
    await execute(sessionmaker, "UPDATE report_jobs SET status = 'completed'")
    await execute(sessionmaker, REPORT_INSERT, **report)
    await execute(
        sessionmaker,
        "UPDATE feedback_reports SET phase_scores = CAST(:p AS jsonb),"
        " synthesis = CAST(:s AS jsonb), coverage = CAST(:c AS jsonb)",
        p=json.dumps(
            {"deep_dive": {"score": "75.00", "reason": None, "evaluated_weight_ratio": "1.0000"}}
        ),
        s=json.dumps({"strengths": [], "weaknesses": [], "recommendations": []}),
        c=json.dumps({"coverage": {}, "phase_transitions": []}),
    )
    await execute(sessionmaker, CRITERION_INSERT, **_criterion(report["id"]))
    await execute(
        sessionmaker,
        "UPDATE criterion_results SET evidence_refs = CAST(:r AS jsonb)",
        r=json.dumps(ref),
    )

    assert refused(await post(client, session_id)) == (409, "report_exists")
    response = await client.get(f"/api/sessions/{session_id}/report")
    assert response.status_code == 200
    body = response.json()["report"]
    assert body["job_id"] == str(job_id)
    assert (body["overall_score"], body["evaluated_weight_ratio"]) == ("55.56", "0.6429")
    assert body["phase_scores"]["deep_dive"]["score"] == "75.00"
    async with sessionmaker() as db:
        first = (
            await db.execute(
                select(Message).where(Message.session_id == session_id, Message.role == "candidate")
            )
        ).scalar_one()
    # Since REA-73 the alias is resolved to the stored message (D8).
    assert body["criteria"] == [
        {
            "criterion_id": "capacity",
            "title": "Capacity estimation",
            "phase": "capacity_estimation",
            "status": "scored",
            "score": 3,
            "weight": 2,
            "rationale": "r",
            "evidence": [
                {
                    "kind": "message",
                    "alias": "M1",
                    "message_id": str(first.id),
                    "role": "candidate",
                    "content": first.content,
                }
            ],
        }
    ]
    # The completed job is still found through its session.
    by_session = await client.get(f"/api/sessions/{session_id}/report-job")
    assert by_session.json()["job"]["status"] == "completed"


# --- finishing is not requesting --------------------------------------------------------------


async def test_an_early_finish_creates_no_job_and_calls_no_model(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await new_session(sessionmaker, test_settings)
    response = await client.post(
        f"/api/sessions/{session_id}/finish",
        json={"expected_state_version": 1, "confirm": True},
        headers=MUTATION,
    )
    assert response.status_code == 200
    assert await jobs(sessionmaker) == []
    assert await count(sessionmaker, LlmCall) == 0


async def test_a_full_finish_creates_no_job_and_adds_no_call(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """The last turn makes its own calls (A22); finishing adds none. A report can
    then be requested, and that calls no model either."""
    session_id = await new_session(sessionmaker, test_settings)
    await set_session(sessionmaker, session_id, current_phase="tradeoffs_wrapup")
    # One adapter in the queue: building a second gateway would fail.
    gateways = Adapters([adapter(FakeStructured.of(MOVE_ON))])
    async with serve(create_app(fake_mode(test_settings), gateway_factory=gateways)) as client:
        response = await post_turn(client, session_id, "That is all.")
        assert "turn_completed" in response.text
        view = (await client.get(f"/api/sessions/{session_id}/state")).json()
        assert (view["status"], view["completion_kind"]) == ("completed", "full")
        assert await jobs(sessionmaker) == []

        assert (await post(client, session_id)).status_code == 202
    [used] = gateways.used
    assert (len(used.structured_requests), len(used.requests)) == (1, 1)  # decision, response


# --- the freeze -------------------------------------------------------------------------------


async def test_later_canvas_edits_change_nothing(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await new_session(sessionmaker, test_settings)
    await add_turn(sessionmaker, session_id, "hello")
    await draw(sessionmaker, session_id, "API")
    await finish(sessionmaker, session_id)
    assert (await post(client, session_id)).status_code == 202
    [before] = await jobs(sessionmaker)
    revision_id = load_evidence(before).report_revision_id
    revision_url = f"/api/sessions/{session_id}/canvas/revisions/{revision_id}"
    frozen = (await client.get(revision_url)).json()
    assert frozen["reason"] == "report_request"
    assert frozen["semantic_graph"]["nodes"][0]["label"] == "API"

    response = await client.put(
        f"/api/sessions/{session_id}/canvas",
        json={
            "schema_version": 1,
            "semantic_graph": {"schema_version": 1, "nodes": [], "edges": []},
            "layout": {"nodes": {}, "edges": {}},
        },
        headers={**MUTATION, "If-Match": '"1"'},
    )
    assert refused(response) == (409, "session_completed")
    [after] = await jobs(sessionmaker)
    assert after.evidence_snapshot == before.evidence_snapshot
    assert (await client.get(revision_url)).json() == frozen


async def test_an_unchanged_canvas_reuses_the_last_revision(
    client: httpx.AsyncClient, sessionmaker: Maker, test_settings: Settings
) -> None:
    session_id = await finished_session(sessionmaker, test_settings)
    before = await count(sessionmaker, CanvasRevisionRow)
    assert (await post(client, session_id)).status_code == 202
    assert await count(sessionmaker, CanvasRevisionRow) == before


async def test_a_failure_while_freezing_leaves_nothing_behind(
    client: httpx.AsyncClient,
    sessionmaker: Maker,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = await new_session(sessionmaker, test_settings)
    await draw(sessionmaker, session_id, "API")
    await finish(sessionmaker, session_id)

    async def broken(*args: object, **kwargs: object) -> Any:
        raise RuntimeError("SECRET transcript text")

    monkeypatch.setattr(service, "build_evidence", broken)
    response = await post(client, session_id)
    assert refused(response) == (500, "internal_error")
    assert "SECRET" not in response.text
    assert await jobs(sessionmaker) == []
    assert await count(sessionmaker, CanvasRevisionRow) == 0


async def test_responses_and_logs_never_hold_interview_text(
    client: httpx.AsyncClient,
    sessionmaker: Maker,
    test_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sentinel = "SENTINEL-transcript-51c2"
    session_id = await finished_session(sessionmaker, test_settings, sentinel)
    caplog.clear()
    first = await post(client, session_id)
    second = await post(client, session_id)
    logs = [record.msg for record in caplog.records]
    assert (first.status_code, second.status_code) == (202, 409)
    assert "evidence" not in first.text
    for output in (first.text, second.text, str(logs)):
        assert sentinel not in output
        assert "REFDESIGN-CANARY" not in output
    [created] = [
        msg for msg in logs if isinstance(msg, dict) and msg.get("event") == "report_job_created"
    ]
    assert created["job_id"] == first.json()["job"]["id"]
