"""The report workflow against the real schema (M06 D4, D6, D7; REA-58). Keyless: fake
models, an in-memory checkpointer, and the job runner's part (T06) done by hand."""

import asyncio
import json
import uuid
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select, text, update

from app.config import Settings
from app.interview.service import app_version
from app.llm.contracts import AttemptRecord, ModelConfig
from app.llm.errors import AdapterError, LlmError
from app.llm.fake import FakeStructured
from app.llm.gateway import AttemptRecorder, LlmGateway
from app.observability.llm_calls import record_llm_call
from app.observability.models import LlmCall
from app.reports import service
from app.reports.errors import ReportRunError
from app.reports.evaluation import report_recorder
from app.reports.events import JobEvents
from app.reports.graph import compile_report_graph, finished_criteria, job_deps, run_report
from app.reports.models import CriterionResultRow, FeedbackReport, ReportJob
from app.reports.read import read_report
from app.settings.credentials import CredentialStore
from tests.integration.interview_fixtures import fake_mode
from tests.integration.report_fixtures import Maker, finished_session
from tests.report_eval_fixtures import CRITERIA
from tests.report_graph_fixtures import (
    EXAMPLE,
    EXAMPLE_OVERALL,
    EXAMPLE_PHASES,
    SYNTHESIS,
    ReportModel,
    criterion_answer,
    hold_until_full,
    until,
)

N = len(CRITERIA)
BUSY = AdapterError("busy", code="provider_rate_limited", transient=True)


async def no_wait(_: float) -> None:
    return None


class Job:
    """A finished interview with a running report job."""

    def __init__(self, maker: Maker, row: ReportJob) -> None:
        self.maker = maker
        self.row = row
        self.saver = InMemorySaver()
        self.graph = compile_report_graph(self.saver)

    async def start(
        self,
        model: ReportModel,
        *,
        resume: bool = False,
        recorder: AttemptRecorder | None = None,
    ) -> uuid.UUID:
        deps = job_deps(
            self.maker,
            self.row,
            gateway=LlmGateway(
                "openai",
                model,
                model_config=ModelConfig.single("m"),
                recorder=recorder or report_recorder(self.maker),
                sleep=no_wait,
            ),
            events=JobEvents(),
            parent_execution_id=uuid.uuid4(),
        )
        return await run_report(self.graph, deps, thread_id=self.row.thread_id, resume=resume)

    async def set(self, **values: Any) -> None:
        async with self.maker() as db, db.begin():
            await db.execute(update(ReportJob).where(ReportJob.id == self.row.id).values(**values))

    async def stored(self) -> ReportJob:
        return await service.get_job(self.maker, self.row.id)

    async def count(self, table: type[Any]) -> int:
        async with self.maker() as db:
            return (await db.execute(select(func.count()).select_from(table))).scalar_one()

    async def report(self) -> tuple[FeedbackReport, list[CriterionResultRow]]:
        return await service.get_report(self.maker, self.row.session_id)

    async def calls(self) -> dict[uuid.UUID, LlmCall]:
        async with self.maker() as db:
            return {c.id: c for c in (await db.execute(select(LlmCall))).scalars()}


@pytest.fixture
async def job(sessionmaker: Maker, test_settings: Settings) -> Job:
    session_id = await finished_session(sessionmaker, test_settings)
    row = await service.request_report(
        sessionmaker,
        settings=fake_mode(test_settings),
        credentials=CredentialStore({}),
        session_id=session_id,
    )
    job = Job(sessionmaker, row)
    await job.set(status="running")
    return job


def invalid(criterion_id: str) -> FakeStructured:
    return FakeStructured(json.dumps(criterion_answer(criterion_id, 3, "M99")))


# --- the report -------------------------------------------------------------------------------


async def test_a_run_makes_n_plus_one_calls_and_stores_the_whole_report(job: Job) -> None:
    model = ReportModel(hold=tuple(CRITERIA))
    task = asyncio.create_task(job.start(model))
    await hold_until_full(model, 3)
    report_id = await task
    assert model.calls == {**dict.fromkeys(CRITERIA, 1), "synthesis": 1}
    assert model.peak == 3

    report, criteria = await job.report()
    assert (report.id, report.job_id, report.session_id) == (
        report_id,
        job.row.id,
        job.row.session_id,
    )
    assert (report.overall_score, report.evaluated_weight_ratio) == EXAMPLE_OVERALL
    assert report.overall_reason is None
    assert report.phase_scores == EXAMPLE_PHASES
    assert report.synthesis == SYNTHESIS
    assert (report.schema_version, report.app_version) == ("report.v1", app_version())
    evidence = job.row.evidence_snapshot
    assert report.coverage == {k: evidence[k] for k in ("coverage", "phase_transitions")}

    assert {c.criterion_id: c.score if c.status == "scored" else c.status for c in criteria} == (
        EXAMPLE
    )
    by_id = {c.criterion_id: c for c in criteria}
    assert (by_id["scaling"].phase, by_id["scaling"].weight) == ("deep_dive", 3)
    assert by_id["requirements"].evidence_refs == [{"kind": "message", "alias": "M1"}]
    assert by_id["requirements"].rationale == "About requirements."
    await read_report(job.maker, job.row.session_id)  # what the API serves

    stored = await job.stored()
    assert stored.status == "completed"
    assert stored.finished_at is not None
    assert stored.error_code is None
    assert stored.progress == {"total": N, "done": N, "failed": 0}


async def test_a_single_pass_stores_the_same_report(job: Job) -> None:
    job.row.strategy = "single_pass"
    model = ReportModel()
    await job.start(model)
    assert model.calls == {"single_pass": 1, "synthesis": 1}
    report, criteria = await job.report()
    assert (report.overall_score, report.evaluated_weight_ratio) == EXAMPLE_OVERALL
    assert report.phase_scores == EXAMPLE_PHASES
    assert len(criteria) == N
    await read_report(job.maker, job.row.session_id)
    [call_id] = {c.llm_call_id for c in criteria}
    assert call_id is not None
    call = (await job.calls())[call_id]
    assert (call.task, call.status) == ("report_single_pass_eval", "succeeded")


async def test_the_report_outlives_its_checkpoint(job: Job) -> None:
    report_id = await job.start(ReportModel())
    await job.saver.adelete_thread(job.row.thread_id)
    assert await finished_criteria(job.graph, job.row.thread_id) == set()
    report, criteria = await job.report()
    assert report.id == report_id
    assert len(criteria) == N


# --- the call behind each result --------------------------------------------------------------


async def test_each_result_names_the_successful_call_of_its_criterion(job: Job) -> None:
    """``capacity`` fails once with a transient error, so it has two calls."""
    await job.start(ReportModel(entries={"capacity": BUSY}))
    calls = await job.calls()
    assert len(calls) == N + 2
    _, criteria = await job.report()
    named = {c.criterion_id: c.llm_call_id for c in criteria}
    assert len(set(named.values())) == N
    for call_id in named.values():
        assert call_id is not None
        assert (calls[call_id].task, calls[call_id].status) == (
            "report_criterion_eval",
            "succeeded",
        )
    capacity = named["capacity"]
    assert capacity is not None
    assert calls[capacity].attempt == 2
    assert {c.report_job_id for c in calls.values()} == {job.row.id}


async def test_a_call_that_was_not_recorded_does_not_cost_the_report(job: Job) -> None:
    async def record(attempt: AttemptRecord) -> None:
        raise RuntimeError("the recorder is down")

    await job.start(ReportModel(), recorder=record)
    _, criteria = await job.report()
    assert [c.llm_call_id for c in criteria] == [None] * N


# --- failures ---------------------------------------------------------------------------------


async def test_one_invalid_criterion_leaves_no_report_and_the_resume_completes_it(
    job: Job,
) -> None:
    first, second, failing, *rest = CRITERIA
    model = ReportModel(entries={failing: invalid(failing)}, hold=(failing, *rest))
    task = asyncio.create_task(job.start(model))
    await until(lambda: model.calls[rest[0]] + model.calls[rest[1]] == 2)
    model.release(failing)
    with pytest.raises(ReportRunError, match="criterion_output_invalid"):
        await task

    assert (await job.stored()).status == "running"  # T06 marks it failed
    assert await job.count(FeedbackReport) == await job.count(CriterionResultRow) == 0
    assert await finished_criteria(job.graph, job.row.thread_id) == {first, second}

    model.release(*rest)
    await job.start(model, resume=True)
    assert (model.calls[first], model.calls[second]) == (1, 1)
    report, criteria = await job.report()
    assert (report.overall_score, len(criteria)) == (EXAMPLE_OVERALL[0], N)
    # A finished result keeps the call that gave it, from the first attempt.
    calls = await job.calls()
    executions = {
        calls[c.llm_call_id].parent_execution_id for c in criteria if c.llm_call_id is not None
    }
    assert len(executions) == 2
    assert (await job.stored()).progress == {"total": N, "done": N, "failed": 0}


async def test_a_synthesis_with_scores_stores_nothing_and_never_changes_them(job: Job) -> None:
    bad = FakeStructured(json.dumps({**SYNTHESIS, "overall_score": 100}))
    model = ReportModel(entries={"synthesis": bad})
    with pytest.raises(LlmError) as raised:
        await job.start(model)
    assert raised.value.code == "decision_invalid"
    assert await job.count(FeedbackReport) == await job.count(CriterionResultRow) == 0

    await job.start(model, resume=True)
    assert model.calls == {**dict.fromkeys(CRITERIA, 1), "synthesis": 2}
    report, criteria = await job.report()
    assert (report.overall_score, report.evaluated_weight_ratio) == EXAMPLE_OVERALL
    assert report.phase_scores == EXAMPLE_PHASES
    assert {c.criterion_id: c.score if c.status == "scored" else c.status for c in criteria} == (
        EXAMPLE
    )


# --- persist is the only writer, once ---------------------------------------------------------


@pytest.mark.parametrize("status", ["pending", "interrupted", "failed"])
async def test_a_job_that_is_not_running_gets_no_report(job: Job, status: str) -> None:
    await job.set(status=status)
    with pytest.raises(ReportRunError) as raised:
        await job.start(ReportModel())
    assert (raised.value.code, raised.value.retryable) == ("invalid_job_state", False)
    assert await job.count(FeedbackReport) == await job.count(CriterionResultRow) == 0
    assert (await job.stored()).status == status


async def test_running_the_job_again_keeps_the_first_report(job: Job) -> None:
    """The process died after the commit and before the checkpoint."""
    first = await job.start(ReportModel())
    job.saver = InMemorySaver()
    job.graph = compile_report_graph(job.saver)
    other: dict[str, int | str] = dict.fromkeys(CRITERIA, 4)
    assert await job.start(ReportModel(values=other)) == first
    assert (await job.count(FeedbackReport), await job.count(CriterionResultRow)) == (1, N)
    report, _ = await job.report()
    assert report.overall_score == EXAMPLE_OVERALL[0]


async def test_a_report_is_written_whole_or_not_at_all(job: Job) -> None:
    """The last row breaks a constraint: the report and the job's state go back too."""
    async with job.maker() as db, db.begin():
        await db.execute(
            text(
                "ALTER TABLE criterion_results ADD CONSTRAINT ck_test"
                " CHECK (criterion_id <> 'trade-offs')"
            )
        )
    try:
        with pytest.raises(LlmError) as raised:
            await job.start(ReportModel())
        assert raised.value.code == "internal_error"
        assert raised.value.__cause__ is None
        assert await job.count(FeedbackReport) == await job.count(CriterionResultRow) == 0
        assert (await job.stored()).status == "running"
    finally:
        async with job.maker() as db, db.begin():
            await db.execute(text("ALTER TABLE criterion_results DROP CONSTRAINT ck_test"))


async def test_the_recorder_writes_each_call_once(job: Job) -> None:
    seen: list[AttemptRecord] = []

    async def record(attempt: AttemptRecord) -> None:
        seen.append(attempt)
        await record_llm_call(job.maker, attempt)

    await job.start(ReportModel(), recorder=record)
    assert len(seen) == len(await job.calls()) == N + 1
