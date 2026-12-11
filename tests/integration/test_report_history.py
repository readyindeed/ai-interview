"""Report history, read from SQL only, and never part of any prompt (M06 D8, D15; REA-73)."""

import copy
import json
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import update

from app.config import Settings
from app.factory import create_app
from app.llm.contracts import ModelConfig
from app.llm.fake import FakeLlmAdapter, FakeStructured
from app.llm.gateway import AttemptRecorder, AttemptTracer, LlmGateway
from app.reports.models import FeedbackReport
from tests.conftest import serve
from tests.integration.interview_fixtures import fake_mode
from tests.integration.report_fixtures import Maker, finished_session
from tests.integration.test_decision_first_api import adapter
from tests.integration.test_report_runner import Models, app_for, no_wait, request, wait_for
from tests.integration.test_turn_commit import decision
from tests.integration.test_turns_api import new_session, post_turn
from tests.report_eval_fixtures import SCENARIO
from tests.report_graph_fixtures import SYNTHESIS, ReportModel, criterion_answer

SENTINEL = "SENTINEL-report-history-7d41"


async def report_for(client: httpx.AsyncClient, maker: Maker, session_id: uuid.UUID) -> str:
    job_id = (await request(client, session_id)).json()["job"]["id"]
    assert (await wait_for(maker, job_id, "completed", "failed")).status == "completed"
    body = (await client.get(f"/api/sessions/{session_id}/report")).json()["report"]
    report_id: str = body["id"]
    return report_id


async def test_two_sessions_two_reports_are_listed_newest_first(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    first_session = await finished_session(sessionmaker, test_settings)
    second_session = await finished_session(sessionmaker, test_settings)
    async with serve(app_for(test_settings, Models())) as client:
        first = await report_for(client, sessionmaker, first_session)
        second = await report_for(client, sessionmaker, second_session)
        # The second is newer by construction; make the order independent of clock ties.
        async with sessionmaker() as db, db.begin():
            await db.execute(
                update(FeedbackReport)
                .where(FeedbackReport.id == uuid.UUID(first))
                .values(created_at=FeedbackReport.created_at - timedelta(minutes=1))
            )
        listed = await client.get("/api/reports", params={"scenario_id": SCENARIO.scenario_id})
        other = await client.get("/api/reports", params={"scenario_id": "no-such-scenario"})
        missing = await client.get("/api/reports")
    assert listed.status_code == 200
    rows = listed.json()
    assert [(r["report_id"], r["session_id"]) for r in rows] == [
        (second, str(second_session)),
        (first, str(first_session)),
    ]
    for row in rows:
        assert set(row) == {"report_id", "session_id", "scenario_id", "created_at", "overall_score"}
        assert row["scenario_id"] == SCENARIO.scenario_id
        assert row["overall_score"] == "55.56"  # the worked example, as a JSON string
    assert (other.status_code, other.json()) == (200, [])
    assert missing.status_code == 422


# --- no report data in any later prompt ---------------------------------------------------------


@dataclass
class Queue:
    """A gateway factory: each job attempt or turn attempt gets the next adapter."""

    adapters: list[FakeLlmAdapter]
    used: list[FakeLlmAdapter] = field(default_factory=list)

    def __call__(
        self,
        provider: str,
        model_config: ModelConfig,
        recorder: AttemptRecorder,
        tracer: AttemptTracer | None,
    ) -> LlmGateway:
        model = self.adapters.pop(0)
        self.used.append(model)
        return LlmGateway(
            provider, model, model_config=model_config, recorder=recorder, sleep=no_wait
        )


def marked_report_model() -> ReportModel:
    """Its rationale and its synthesis carry ``SENTINEL``."""
    answer = criterion_answer("requirements", 3)
    answer["rationale"] = f"{SENTINEL} rationale."
    synthesis: dict[str, Any] = copy.deepcopy(SYNTHESIS)
    synthesis["strengths"][0]["text"] = f"{SENTINEL} strength."
    return ReportModel(
        entries={
            "requirements": FakeStructured(json.dumps(answer)),
            "synthesis": FakeStructured(json.dumps(synthesis)),
        }
    )


def prompts_of(model: FakeLlmAdapter) -> str:
    sent = [r.model_dump_json() for r in model.requests]
    sent += [r.model_dump_json() for r, _ in model.structured_requests]
    assert sent, "the check would prove nothing"
    return "\n".join(sent)


async def test_no_report_data_enters_a_later_interview_or_report_prompt(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    reported = await finished_session(sessionmaker, test_settings)
    later_report = await finished_session(sessionmaker, test_settings)
    turn_model = adapter(FakeStructured.of(decision()))
    next_report_model = ReportModel()
    queue = Queue([marked_report_model(), turn_model, next_report_model])
    app = create_app(fake_mode(test_settings), gateway_factory=queue)
    async with serve(app) as client:
        await report_for(client, sessionmaker, reported)
        stored = (await client.get(f"/api/sessions/{reported}/report")).text
        assert SENTINEL in stored  # the report really holds it

        # A new interview turn in the same scenario.
        session_id = await new_session(client)
        turn = await post_turn(client, session_id)
        assert turn.status_code == 200 and "turn_completed" in turn.text
        # A report of another session in the same scenario.
        await report_for(client, sessionmaker, later_report)
    assert queue.used == [queue.used[0], turn_model, next_report_model]
    assert SENTINEL not in prompts_of(turn_model)
    assert SENTINEL not in prompts_of(next_report_model)
