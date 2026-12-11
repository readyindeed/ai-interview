"""The report workflow without a database (M06 D10, A8, A12, A18; REA-58). Keyless."""

import asyncio
import json
import uuid
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.llm.contracts import ModelConfig
from app.llm.errors import LlmError
from app.llm.fake import FakeStructured
from app.llm.gateway import LlmGateway
from app.reports.errors import ReportRunError
from app.reports.evaluation import report_correlation
from app.reports.events import JobEvents
from app.reports.evidence import ReportInput
from app.reports.graph import (
    FinishedReport,
    ReportDeps,
    Strategy,
    compile_report_graph,
    finished_criteria,
    run_report,
)
from app.reports.progress import ProgressTracker
from app.reports.schemas import JobProgress
from tests.report_eval_fixtures import CRITERIA, JOB_ID, SESSION_ID, report_input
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

REPORT_ID = uuid.UUID(int=9)
THREAD = f"report:{JOB_ID}"
N = len(CRITERIA)


class Run:
    """One job with its saver; ``start`` runs an attempt."""

    def __init__(self, model: ReportModel, strategy: Strategy = "parallel") -> None:
        self.model = model
        self.strategy: Strategy = strategy
        self.saver = InMemorySaver()
        self.graph = compile_report_graph(self.saver)
        self.saved: list[FinishedReport] = []
        self.progress: list[JobProgress] = []
        self.events = JobEvents()
        self.loads = 0
        self.load_error: Exception | None = None
        self.save_error: Exception | None = None
        self.progress_error: Exception | None = None

    async def _load(self) -> ReportInput:
        self.loads += 1
        if self.load_error is not None:
            raise self.load_error
        return report_input()

    async def _save(self, report: FinishedReport) -> uuid.UUID:
        if self.save_error is not None:
            raise self.save_error
        self.saved.append(report)
        return REPORT_ID

    async def _write(self, progress: JobProgress) -> None:
        if self.progress_error is not None:
            raise self.progress_error
        self.progress.append(progress)

    def deps(self) -> ReportDeps:
        return ReportDeps(
            gateway=LlmGateway("openai", self.model, model_config=ModelConfig.single("m")),
            load_input=self._load,
            save=self._save,
            progress=ProgressTracker(JOB_ID, N, write=self._write, events=self.events),
            correlation=report_correlation(
                session_id=SESSION_ID, job_id=JOB_ID, parent_execution_id=uuid.uuid4()
            ),
            strategy=self.strategy,
        )

    async def start(self, *, resume: bool = False) -> uuid.UUID:
        return await run_report(self.graph, self.deps(), thread_id=THREAD, resume=resume)

    async def kept(self) -> set[str]:
        return await finished_criteria(self.graph, THREAD)

    def stored_text(self) -> str:
        """Everything in the checkpointer, as text."""
        return (
            repr(dict(self.saver.storage))
            + repr(dict(self.saver.writes))
            + repr(dict(self.saver.blobs))
        )


def invalid(criterion_id: str) -> FakeStructured:
    """Matches the schema, cites a message that does not exist."""
    return FakeStructured(json.dumps(criterion_answer(criterion_id, 3, "M99")))


# --- a run that succeeds ----------------------------------------------------------------------


async def test_one_call_per_criterion_and_one_synthesis_at_most_three_at_once() -> None:
    run = Run(ReportModel(hold=tuple(CRITERIA)))
    task = asyncio.create_task(run.start())
    await hold_until_full(run.model, 3)
    assert await task == REPORT_ID
    assert run.model.calls == {**dict.fromkeys(CRITERIA, 1), "synthesis": 1}
    # Exactly 3: never more, and the calls really do run in parallel.
    assert run.model.peak == 3


async def test_the_report_holds_the_results_the_scores_and_the_synthesis() -> None:
    run = Run(ReportModel())
    await run.start()
    [report] = run.saved
    assert [e.result.criterion_id for e in report.evaluations] == CRITERIA
    assert {
        e.result.criterion_id: e.result.score if e.result.status == "scored" else e.result.status
        for e in report.evaluations
    } == EXAMPLE
    overall = report.scores.overall
    assert (overall.score, overall.evaluated_weight_ratio) == EXAMPLE_OVERALL
    phases = {p: s.model_dump(mode="json") for p, s in report.scores.phases.items()}
    assert phases == EXAMPLE_PHASES
    assert report.synthesis.model_dump(mode="json") == SYNTHESIS


async def test_a_single_pass_makes_one_evaluation_call_and_the_same_report() -> None:
    parallel, single = Run(ReportModel()), Run(ReportModel(), "single_pass")
    await parallel.start()
    await single.start()
    assert single.model.calls == {"single_pass": 1, "synthesis": 1}
    [one], [other] = parallel.saved, single.saved
    assert [e.result for e in one.evaluations] == [e.result for e in other.evaluations]
    assert (one.scores, one.synthesis) == (other.scores, other.synthesis)
    # Every result comes from the one evaluation call.
    assert len({e.llm_call_id for e in one.evaluations}) == N
    assert len({e.llm_call_id for e in other.evaluations}) == 1


async def test_the_evidence_is_checked_again_before_every_call() -> None:
    """D5: the loader re-hashes it. Once for every model call, at least."""
    run = Run(ReportModel())
    await run.start()
    assert run.loads >= N + 1


async def test_the_checkpoint_holds_no_interview_text() -> None:
    run = Run(ReportModel())
    await run.start()
    stored = run.stored_text()
    assert "About requirements." in stored  # not vacuous: the results are there
    for said in report_input().transcript:
        assert said.content not in stored


# --- a run that fails -------------------------------------------------------------------------


async def test_a_failed_criterion_fails_the_run_and_keeps_what_had_finished() -> None:
    first, second, failing, held, waiting, last = CRITERIA
    run = Run(ReportModel(entries={failing: invalid(failing)}, hold=(failing, held, waiting, last)))
    task = asyncio.create_task(run.start())
    await until(lambda: bool(run.progress) and run.progress[-1].done == 2)
    run.model.release(failing)
    with pytest.raises(ReportRunError) as raised:
        await task

    assert (raised.value.code, raised.value.retryable) == ("criterion_output_invalid", True)
    assert run.saved == []
    assert run.model.calls["synthesis"] == 0
    assert await run.kept() == {first, second}
    assert run.progress[-1] == JobProgress(total=N, done=2, failed=1)

    # Resume: only what had not finished is called again.
    run.model.release(held, waiting, last)
    before = run.model.calls.copy()
    assert await run.start(resume=True) == REPORT_ID
    again = run.model.calls - before
    assert again == {failing: 1, held: 1, waiting: 1, last: 1, "synthesis": 1}
    [report] = run.saved
    assert [e.result.criterion_id for e in report.evaluations] == CRITERIA
    assert run.progress[-1] == JobProgress(total=N, done=N, failed=0)
    assert max(p.done for p in run.progress) == N


async def test_a_criterion_whose_schema_fails_keeps_the_gateways_code() -> None:
    run = Run(ReportModel(entries={CRITERIA[0]: FakeStructured("{")}))
    with pytest.raises(LlmError) as raised:
        await run.start()
    assert (raised.value.code, raised.value.retryable) == ("decision_invalid", True)
    assert run.saved == []


async def test_a_refused_criterion_is_not_retryable() -> None:
    run = Run(ReportModel(entries={CRITERIA[0]: FakeStructured("", refused=True)}))
    with pytest.raises(LlmError) as raised:
        await run.start()
    assert (raised.value.code, raised.value.retryable) == ("decision_refused", False)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"overall_score": 100}, "decision_invalid"),
        (
            {
                "strengths": [
                    {"text": "t", "criterion_ids": ["capacity"], "evidence_refs": [], "score": 4}
                ]
            },
            "decision_invalid",
        ),
        (
            {"strengths": [{"text": "t", "criterion_ids": ["made-up"], "evidence_refs": []}]},
            "synthesis_output_invalid",
        ),
    ],
)
async def test_a_bad_synthesis_saves_nothing_and_resumes_without_evaluating_again(
    change: dict[str, Any], code: str
) -> None:
    bad = FakeStructured(json.dumps({**SYNTHESIS, **change}))
    run = Run(ReportModel(entries={"synthesis": bad}))
    with pytest.raises((LlmError, ReportRunError)) as raised:
        await run.start()
    assert getattr(raised.value, "code", None) == code
    assert run.saved == []

    assert await run.start(resume=True) == REPORT_ID
    assert run.model.calls == {**dict.fromkeys(CRITERIA, 1), "synthesis": 2}
    [report] = run.saved
    # The scores are the aggregate's, whatever the first synthesis said.
    overall = report.scores.overall
    assert (overall.score, overall.evaluated_weight_ratio) == EXAMPLE_OVERALL


async def test_changed_evidence_makes_no_call() -> None:
    run = Run(ReportModel())
    run.load_error = ReportRunError("evidence_integrity_failed")
    with pytest.raises(ReportRunError, match="evidence_integrity_failed"):
        await run.start()
    assert run.model.calls == {}


@pytest.mark.parametrize("where", ["load", "save"])
async def test_an_unexpected_error_leaves_no_text_behind(
    where: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """LangGraph stores the ``repr`` of an error in the checkpoint."""
    run = Run(ReportModel())
    setattr(run, f"{where}_error", ValueError("SECRET candidate text"))
    with pytest.raises(LlmError) as raised:
        await run.start()
    assert raised.value.code == "internal_error"
    captured = capsys.readouterr()
    for text in (str(raised.value), run.stored_text(), captured.out, captured.err):
        assert "SECRET" not in text


async def test_cancelling_the_run_keeps_what_had_finished() -> None:
    run = Run(ReportModel(hold=tuple(CRITERIA[1:])))
    task = asyncio.create_task(run.start())
    await until(lambda: bool(run.progress) and run.progress[-1].done == 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await run.kept() == {CRITERIA[0]}
    assert run.model.in_flight == set()
    # A cancelled criterion has not failed.
    assert run.progress[-1].failed == 0


# --- progress ---------------------------------------------------------------------------------


async def test_every_finished_criterion_is_one_progress_event() -> None:
    run = Run(ReportModel())
    with run.events.subscribe(JOB_ID) as queue:
        await run.start()
        got = [queue.get_nowait() for _ in range(queue.qsize())]
    assert {e["type"] for e in got} == {"job.progress"}
    assert sorted(e["data"]["criterion_id"] for e in got) == sorted(CRITERIA)
    assert [(e["data"]["done"], e["data"]["failed"], e["data"]["total"]) for e in got] == [
        (n, 0, N) for n in range(1, N + 1)
    ]
    assert run.progress[0] == JobProgress(total=N, done=0, failed=0)
    assert run.progress[-1] == JobProgress(total=N, done=N, failed=0)


async def test_a_failed_criterion_is_one_progress_event() -> None:
    run = Run(ReportModel(entries={CRITERIA[0]: invalid(CRITERIA[0])}, hold=tuple(CRITERIA)))
    run.model.release(CRITERIA[0])
    with run.events.subscribe(JOB_ID) as queue:
        with pytest.raises(ReportRunError):
            await run.start()
        [event] = [queue.get_nowait() for _ in range(queue.qsize())]
    assert event["data"] == {"criterion_id": CRITERIA[0], "done": 0, "failed": 1, "total": N}


async def test_a_resume_publishes_only_what_it_finishes() -> None:
    failing, *rest = CRITERIA[1:]  # the first one finishes
    run = Run(ReportModel(entries={failing: invalid(failing)}, hold=(failing, *rest)))
    task = asyncio.create_task(run.start())
    await until(lambda: bool(run.progress) and run.progress[-1].done == 1)
    run.model.release(failing)
    with pytest.raises(ReportRunError):
        await task
    run.model.release(*rest)
    run.progress.clear()
    with run.events.subscribe(JOB_ID) as queue:
        await run.start(resume=True)
        got = [queue.get_nowait()["data"]["criterion_id"] for _ in range(queue.qsize())]
    assert sorted(got) == sorted([failing, *rest])
    assert run.progress[0] == JobProgress(total=N, done=1, failed=0)


async def test_progress_that_cannot_be_written_does_not_fail_the_run() -> None:
    run = Run(ReportModel())
    run.progress_error = ValueError("the database is busy")
    assert await run.start() == REPORT_ID
