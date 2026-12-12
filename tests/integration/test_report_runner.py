"""The report job runner against the real schema and the PostgreSQL checkpointer
(M06 D7, D8, D13, D14, A8, A11, A13, A22; REA-64; checkpoint retention REA-146).

Keyless: a scripted fake model answers each report call from its request. The app
is the real one, with its lifespan: startup sweep, checkpointer pool, runner and
shutdown.
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import text, update

from app.config import Settings
from app.factory import create_app
from app.llm.contracts import LlmRequest, ModelConfig, StructuredOutput, StructuredResult
from app.llm.fake import FakeStructured
from app.llm.gateway import AttemptRecorder, AttemptTracer, LlmGateway
from app.reports import runner as runner_module
from app.reports import service
from app.reports.checkpointer import open_checkpointer
from app.reports.models import ReportJob
from app.reports.runner import ReportRunner
from app.reports.service import ReportError
from app.settings.credentials import CredentialStore
from tests.conftest import serve
from tests.integration.interview_fixtures import fake_mode
from tests.integration.report_fixtures import MUTATION, Maker, finished_session
from tests.report_eval_fixtures import CRITERIA
from tests.report_graph_fixtures import ReportModel, criterion_answer, until

LAST = CRITERIA[-1]
FAKE_KEY = "sk-SENTINEL-report-runner-key-91c2"  # not a real key


async def no_wait(_: float) -> None:
    return None


class Models:
    """The app's gateway factory: every job attempt gets a gateway on ``model``."""

    def __init__(self, model: ReportModel | None = None) -> None:
        self.model = model or ReportModel()
        self.built: list[tuple[str, ModelConfig]] = []

    def __call__(
        self,
        provider: str,
        model_config: ModelConfig,
        recorder: AttemptRecorder,
        tracer: AttemptTracer | None,
    ) -> LlmGateway:
        self.built.append((provider, model_config))
        return LlmGateway(
            provider, self.model, model_config=model_config, recorder=recorder, sleep=no_wait
        )

    def total_calls(self) -> int:
        return sum(self.model.calls.values())


class SlowToCancel(ReportModel):
    """A model whose calls take ``delay`` seconds to stop once cancelled, which keeps
    the app in its shutdown for that long."""

    def __init__(self, delay: float, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.delay = delay

    async def complete_structured(
        self, request: LlmRequest, output: StructuredOutput
    ) -> StructuredResult:
        try:
            return await super().complete_structured(request, output)
        except asyncio.CancelledError:
            await asyncio.shield(asyncio.sleep(self.delay))
            raise


def app_for(settings: Settings, models: Models, **overrides: object) -> FastAPI:
    return create_app(fake_mode(settings, **overrides), gateway_factory=models)


async def request(client: httpx.AsyncClient, session_id: uuid.UUID) -> httpx.Response:
    return await client.post(f"/api/sessions/{session_id}/report-jobs", json={}, headers=MUTATION)


async def resume(client: httpx.AsyncClient, job_id: uuid.UUID | str) -> httpx.Response:
    return await client.post(f"/api/report-jobs/{job_id}/resume", json={}, headers=MUTATION)


def refused(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


async def stored(maker: Maker, job_id: uuid.UUID | str) -> ReportJob:
    return await service.get_job(maker, uuid.UUID(str(job_id)))


async def wait_for(maker: Maker, job_id: uuid.UUID | str, *statuses: str) -> ReportJob:
    async with asyncio.timeout(10):
        while (job := await stored(maker, job_id)).status not in statuses:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
    return job


async def set_job(maker: Maker, job_id: uuid.UUID | str, **values: Any) -> None:
    async with maker() as db, db.begin():
        await db.execute(
            update(ReportJob).where(ReportJob.id == uuid.UUID(str(job_id))).values(**values)
        )


async def job_without_app(maker: Maker, settings: Settings, **values: Any) -> ReportJob:
    """A job created by an earlier process, left in the given state."""
    session_id = await finished_session(maker, settings)
    row = await service.request_report(
        maker,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        session_id=session_id,
    )
    if values:
        await set_job(maker, row.id, **values)
    return row


def runner_of(app: FastAPI) -> ReportRunner:
    runner: ReportRunner = app.state.report_runner
    return runner


async def settled(app: FastAPI) -> None:
    """Every job task of the app has ended: a completed job deletes its thread after
    its report is stored, so the job's status alone does not say the task is done."""
    await until(lambda: runner_of(app).running_jobs() == set())


async def checkpoint_rows(maker: Maker, thread_id: str) -> int:
    """The thread's rows in LangGraph's three checkpoint tables."""
    async with maker() as db:
        counts = [
            await db.scalar(text(query), {"thread_id": thread_id})
            for query in (
                "SELECT count(*) FROM checkpoints WHERE thread_id = :thread_id",
                "SELECT count(*) FROM checkpoint_blobs WHERE thread_id = :thread_id",
                "SELECT count(*) FROM checkpoint_writes WHERE thread_id = :thread_id",
            )
        ]
    return sum(c or 0 for c in counts)


async def seed_thread(settings: Settings, thread_id: str) -> None:
    """A checkpoint for ``thread_id``, as an earlier process would have left it."""
    async with open_checkpointer(settings) as saver:
        config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        await saver.aput(config, empty_checkpoint(), {}, {})  # type: ignore[arg-type]


# --- a job runs on its own ---------------------------------------------------------------------


async def test_a_requested_job_completes_end_to_end(
    sessionmaker: Maker, test_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    models = Models()
    session_id = await finished_session(sessionmaker, test_settings)
    app = app_for(test_settings, models)
    async with serve(app) as client:
        response = await request(client, session_id)
        assert response.status_code == 202
        job = response.json()["job"]
        assert (job["status"], job["attempt"], job["repeat_billing_possible"]) == (
            "pending",
            1,
            False,
        )
        done = await wait_for(sessionmaker, job["id"], "completed", "failed")
        assert (done.status, done.error_code) == ("completed", None)
        assert done.started_at is not None and done.finished_at is not None
        report = await client.get(f"/api/sessions/{session_id}/report")
        assert report.status_code == 200
        view = (await client.get(f"/api/report-jobs/{job['id']}")).json()["job"]
        assert (view["status"], view["progress"]) == (
            "completed",
            {"total": len(CRITERIA), "done": len(CRITERIA), "failed": 0},
        )
        await settled(app)
        # REA-146: the report is stored, so the job's checkpoint thread is gone.
        assert await checkpoint_rows(sessionmaker, done.thread_id) == 0
        assert (await client.get(f"/api/sessions/{session_id}/report")).status_code == 200
    assert models.model.calls == {**dict.fromkeys(CRITERIA, 1), "synthesis": 1}
    assert [provider for provider, _ in models.built] == ["openai"]
    # A13: the job's own log lines carry its id, which the job binds itself.
    events = {r.msg["event"]: r.msg for r in caplog.records if isinstance(r.msg, dict)}
    for name in ("report_job_started", "report_job_completed", "report_checkpoint_deleted"):
        assert events[name]["report_job_id"] == job["id"], name


async def test_closing_the_client_after_the_202_does_not_stop_the_job(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    models = Models(ReportModel(hold=(LAST,)))
    session_id = await finished_session(sessionmaker, test_settings)
    app = app_for(test_settings, models)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            job_id = (await request(c, session_id)).json()["job"]["id"]
        # The client is gone; the job is still waiting for its last criterion.
        await until(lambda: LAST in models.model.in_flight)
        assert (await stored(sessionmaker, job_id)).status == "running"
        models.model.release(LAST)
        done = await wait_for(sessionmaker, job_id, "completed", "failed")
    assert done.status == "completed"


# --- startup ------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["pending", "running"])
async def test_a_restart_marks_open_jobs_interrupted_and_calls_nothing(
    sessionmaker: Maker, test_settings: Settings, status: str
) -> None:
    left = await job_without_app(sessionmaker, test_settings, status=status)
    models = Models()
    async with serve(app_for(test_settings, models)) as client:
        job = await stored(sessionmaker, left.id)
        assert (job.status, job.interrupted_at is not None) == ("interrupted", True)
        await asyncio.sleep(0.2)  # nothing starts on its own
        view = (await client.get(f"/api/report-jobs/{left.id}")).json()["job"]
        assert view["status"] == "interrupted"
    assert (models.built, models.total_calls()) == ([], 0)


@pytest.mark.parametrize("status", ["completed", "failed", "interrupted"])
async def test_the_startup_sweep_leaves_other_states_alone(
    sessionmaker: Maker, test_settings: Settings, status: str
) -> None:
    left = await job_without_app(sessionmaker, test_settings, status=status)
    async with serve(app_for(test_settings, Models())):
        job = await stored(sessionmaker, left.id)
    assert (job.status, job.interrupted_at) == (status, None)


# --- resume -------------------------------------------------------------------------------------


async def test_after_a_partial_failure_resume_runs_only_the_failed_criterion(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    invalid = FakeStructured(json.dumps(criterion_answer(LAST, 3, "M99")))
    models = Models(ReportModel(hold=(LAST,), entries={LAST: invalid}))
    session_id = await finished_session(sessionmaker, test_settings)
    app = app_for(test_settings, models)
    async with serve(app) as client:
        job_id = (await request(client, session_id)).json()["job"]["id"]
        # Everything else has finished before the last criterion answers wrongly.
        await until(lambda: sum(models.model.calls[c] for c in CRITERIA[:-1]) == len(CRITERIA) - 1)
        await until(lambda: models.model.in_flight == {LAST})
        models.model.release(LAST)
        failed = await wait_for(sessionmaker, job_id, "failed", "completed")
        assert (failed.status, failed.error_code) == ("failed", "criterion_output_invalid")
        assert failed.error_message is not None and "M99" not in failed.error_message
        await settled(app)
        # A failed job keeps its thread: the resume continues from it.
        assert await checkpoint_rows(sessionmaker, failed.thread_id) > 0

        response = await resume(client, job_id)
        assert response.status_code == 202
        assert (response.json()["job"]["status"], response.json()["job"]["attempt"]) == (
            "running",
            2,
        )
        done = await wait_for(sessionmaker, job_id, "completed", "failed")
        assert done.status == "completed"
        view = (await client.get(f"/api/report-jobs/{job_id}")).json()["job"]
        assert (view["attempt"], view["repeat_billing_possible"], view["error"]) == (2, True, None)
        await settled(app)
        assert await checkpoint_rows(sessionmaker, done.thread_id) == 0
    assert models.model.calls == {**dict.fromkeys(CRITERIA, 1), LAST: 2, "synthesis": 1}
    assert len(models.built) == 2  # one gateway per attempt


async def test_resume_without_a_checkpoint_starts_from_the_frozen_evidence(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """A job that was ``pending`` when the process died never wrote a checkpoint."""
    left = await job_without_app(sessionmaker, test_settings)
    models = Models()
    async with serve(app_for(test_settings, models)) as client:
        assert (await stored(sessionmaker, left.id)).status == "interrupted"
        assert (await resume(client, left.id)).status_code == 202
        done = await wait_for(sessionmaker, left.id, "completed", "failed")
    assert (done.status, done.attempt) == ("completed", 2)
    assert models.model.calls == {**dict.fromkeys(CRITERIA, 1), "synthesis": 1}


async def test_two_resumes_at_once_start_one_attempt(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    left = await job_without_app(sessionmaker, test_settings, status="interrupted")
    models = Models()
    async with serve(app_for(test_settings, models)) as client:
        responses = await asyncio.gather(resume(client, left.id), resume(client, left.id))
        statuses = sorted(r.status_code for r in responses)
        assert statuses == [202, 409]
        [conflict] = [r for r in responses if r.status_code == 409]
        assert refused(conflict) == (409, "invalid_job_state")
        done = await wait_for(sessionmaker, left.id, "completed", "failed")
    assert (done.status, done.attempt) == ("completed", 2)
    assert len(models.built) == 1


@pytest.mark.parametrize("status", ["pending", "running", "completed"])
async def test_only_a_failed_or_interrupted_job_can_be_resumed(
    sessionmaker: Maker, test_settings: Settings, status: str
) -> None:
    models = Models()
    async with serve(app_for(test_settings, models)) as client:
        left = await job_without_app(sessionmaker, test_settings, status=status)
        assert refused(await resume(client, left.id)) == (409, "invalid_job_state")
        assert (await stored(sessionmaker, left.id)).status == status
    assert models.built == []


async def test_resuming_an_unknown_job_is_404(sessionmaker: Maker, test_settings: Settings) -> None:
    async with serve(app_for(test_settings, Models())) as client:
        assert refused(await resume(client, uuid.uuid4())) == (404, "report_job_not_found")


async def test_resume_needs_the_key_that_a_restart_cleared(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    left = await job_without_app(sessionmaker, test_settings, status="interrupted")
    models = Models()
    app = app_for(test_settings, models, llm_adapter="litellm")
    async with serve(app) as client:
        credentials: CredentialStore = app.state.credentials
        credentials.set_memory_key("openai", FAKE_KEY)
        credentials.delete_memory_key("openai")
        assert refused(await resume(client, left.id)) == (422, "provider_key_missing")
        await asyncio.sleep(0.1)
        job = await stored(sessionmaker, left.id)
    assert (job.status, job.attempt) == ("interrupted", 1)
    assert (models.built, models.total_calls()) == ([], 0)


@pytest.mark.parametrize(
    "code", ["decision_refused", "content_policy", "evidence_integrity_failed", "no_such_code"]
)
async def test_a_failure_that_cannot_be_retried_is_not_resumed(
    sessionmaker: Maker, test_settings: Settings, code: str
) -> None:
    left = await job_without_app(sessionmaker, test_settings, status="failed", error_code=code)
    models = Models()
    async with serve(app_for(test_settings, models)) as client:
        assert refused(await resume(client, left.id)) == (409, "job_not_retryable")
        job = await stored(sessionmaker, left.id)
    assert (job.status, job.attempt, job.error_code) == ("failed", 1, code)
    assert (models.built, models.total_calls()) == ([], 0)


@pytest.mark.parametrize(
    "code",
    [
        # The report's own checks (A8); neither is in the gateway's ERROR_TABLE.
        "criterion_output_invalid",
        "synthesis_output_invalid",
        # Retryable in ERROR_TABLE.
        "provider_timeout",
        # Not retryable, but the user can fix them (A22).
        "provider_key_missing",
        "provider_quota_exhausted",
    ],
)
async def test_a_retryable_or_fixable_failure_is_resumed(
    sessionmaker: Maker, test_settings: Settings, code: str
) -> None:
    left = await job_without_app(
        sessionmaker, test_settings, status="failed", error_code=code, error_message="x"
    )
    models = Models()
    async with serve(app_for(test_settings, models)) as client:
        assert (await resume(client, left.id)).status_code == 202
        done = await wait_for(sessionmaker, left.id, "completed", "failed")
    assert (done.status, done.attempt, done.error_code) == ("completed", 2, None)


# --- shutdown -----------------------------------------------------------------------------------


@asynccontextmanager
async def running_app(app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, Callable[[], Any]]]:
    """The app's lifespan, with a way to shut it down while the client still works."""
    lifespan = app.router.lifespan_context(app)
    await lifespan.__aenter__()
    stopped = False

    async def stop() -> None:
        nonlocal stopped
        stopped = True
        await lifespan.__aexit__(None, None, None)

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            yield c, stop
    finally:
        if not stopped:
            await lifespan.__aexit__(None, None, None)


async def test_shutdown_interrupts_a_running_job_and_refuses_new_work(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    models = Models(SlowToCancel(0.5, hold=tuple(CRITERIA)))
    session_id = await finished_session(sessionmaker, test_settings)
    other_session = await finished_session(sessionmaker, test_settings)
    other_job = await job_without_app(sessionmaker, test_settings, status="interrupted")
    app = app_for(test_settings, models)
    async with running_app(app) as (client, stop):
        job_id = (await request(client, session_id)).json()["job"]["id"]
        await until(lambda: len(models.model.in_flight) == 3)

        began = time.monotonic()
        shutdown = asyncio.create_task(stop())
        await until(lambda: runner_of(app).shutting_down)
        # The calls take 0.5 s to stop: the app is still shutting down.
        assert refused(await request(client, other_session)) == (503, "shutting_down")
        assert refused(await resume(client, other_job.id)) == (503, "shutting_down")
        await shutdown
        elapsed = time.monotonic() - began

    assert elapsed < runner_module.SHUTDOWN_GRACE_SECONDS
    job = await stored(sessionmaker, job_id)
    assert (job.status, job.interrupted_at is not None) == ("interrupted", True)
    assert (await stored(sessionmaker, other_job.id)).attempt == 1
    with pytest.raises(ReportError):  # the refused request created no job
        await service.get_session_job(sessionmaker, other_session)


async def test_shutdown_marks_a_job_that_will_not_stop_after_the_grace(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner_module, "SHUTDOWN_GRACE_SECONDS", 0.2)
    models = Models(SlowToCancel(1.0, hold=tuple(CRITERIA)))
    session_id = await finished_session(sessionmaker, test_settings)
    app = app_for(test_settings, models)
    async with running_app(app) as (client, stop):
        job_id = (await request(client, session_id)).json()["job"]["id"]
        await until(lambda: len(models.model.in_flight) == 3)
        began = time.monotonic()
        await stop()
        elapsed = time.monotonic() - began
    assert elapsed < 1.0  # it did not wait for the calls
    assert (await stored(sessionmaker, job_id)).status == "interrupted"
    await asyncio.sleep(1.0)  # let the cancelled calls end before the loop closes


async def test_resume_after_a_shutdown_keeps_the_finished_criteria(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """D14: cancelling the run keeps what had finished; only the rest runs again."""
    held = tuple(CRITERIA[2:])
    models = Models(ReportModel(hold=held))
    session_id = await finished_session(sessionmaker, test_settings)
    app = app_for(test_settings, models)
    async with running_app(app) as (client, stop):
        job_id = (await request(client, session_id)).json()["job"]["id"]
        # The first two have answered and their results are stored (progress counts a
        # result once the graph reports it written); three held ones are in flight.
        await until(lambda: models.model.in_flight == set(held[:3]))
        async with asyncio.timeout(10):
            while (await stored(sessionmaker, job_id)).progress["done"] < 2:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        await stop()
    interrupted = await stored(sessionmaker, job_id)
    assert interrupted.status == "interrupted"
    # An interrupted job keeps its thread, also across the restart's sweep below.
    assert await checkpoint_rows(sessionmaker, interrupted.thread_id) > 0
    first = dict(models.model.calls)

    models.model.release(*held)
    again_app = app_for(test_settings, models)
    async with serve(again_app) as client:
        assert await checkpoint_rows(sessionmaker, interrupted.thread_id) > 0
        assert (await resume(client, job_id)).status_code == 202
        done = await wait_for(sessionmaker, job_id, "completed", "failed")
        await settled(again_app)
    assert done.status == "completed"
    assert await checkpoint_rows(sessionmaker, done.thread_id) == 0
    again = {c: models.model.calls[c] - first.get(c, 0) for c in CRITERIA}
    assert again[CRITERIA[0]] == again[CRITERIA[1]] == 0
    assert all(again[c] == 1 for c in held)


# --- checkpoint retention (REA-146) -----------------------------------------------------------


async def test_a_failed_delete_leaves_the_job_completed_and_a_restart_deletes_the_thread(
    sessionmaker: Maker,
    test_settings: Settings,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = "delete-failed-SENTINEL-4e1a"

    async def failing(self: AsyncPostgresSaver, thread_id: str) -> None:
        raise OSError(f"{marker} {test_settings.database_url.get_secret_value()}")

    caplog.set_level(logging.INFO)
    session_id = await finished_session(sessionmaker, test_settings)
    with monkeypatch.context() as patched:
        patched.setattr(AsyncPostgresSaver, "adelete_thread", failing)
        app = app_for(test_settings, Models())
        async with serve(app) as client:
            job_id = (await request(client, session_id)).json()["job"]["id"]
            done = await wait_for(sessionmaker, job_id, "completed", "failed")
            await settled(app)
            assert (await client.get(f"/api/sessions/{session_id}/report")).status_code == 200
    job = await stored(sessionmaker, job_id)
    assert (job.status, job.error_code) == ("completed", None)
    assert await checkpoint_rows(sessionmaker, done.thread_id) > 0
    [entry] = [
        r.msg
        for r in caplog.records
        if isinstance(r.msg, dict) and r.msg.get("event") == "report_checkpoint_delete_failed"
    ]
    assert (entry["report_job_id"], entry["error_type"]) == (job_id, "OSError")
    assert marker not in caplog.text
    assert test_settings.database_url.get_secret_value() not in caplog.text

    # The next startup deletes what the failed delete left.
    caplog.clear()
    async with serve(app_for(test_settings, Models())):
        pass
    assert await checkpoint_rows(sessionmaker, done.thread_id) == 0
    assert "report_checkpoint_sweep_done" in caplog.text


@pytest.mark.parametrize(
    ("values", "deleted"),
    [
        ({"status": "completed"}, True),
        # Never resumable (409 job_not_retryable): the thread is of no use.
        ({"status": "failed", "error_code": "evidence_integrity_failed"}, True),
        ({"status": "failed", "error_code": "provider_timeout"}, False),  # retryable
        ({"status": "failed", "error_code": "provider_auth_failed"}, False),  # fixable (A22)
        ({"status": "interrupted"}, False),
    ],
    ids=["completed", "failed-not-resumable", "failed-retryable", "failed-fixable", "interrupted"],
)
async def test_the_startup_sweep_deletes_only_threads_no_resume_needs(
    sessionmaker: Maker, test_settings: Settings, values: dict[str, Any], deleted: bool
) -> None:
    left = await job_without_app(sessionmaker, test_settings, **values)
    other = await job_without_app(sessionmaker, test_settings, status="interrupted")
    for row in (left, other):
        await seed_thread(test_settings, row.thread_id)
        assert await checkpoint_rows(sessionmaker, row.thread_id) > 0
    async with serve(app_for(test_settings, Models())):
        pass
    assert (await checkpoint_rows(sessionmaker, left.thread_id) == 0) is deleted
    assert await checkpoint_rows(sessionmaker, other.thread_id) > 0
    assert (await stored(sessionmaker, left.id)).status == values["status"]
