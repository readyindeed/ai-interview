"""The job runner's own rules, without a database (M06 D14; REA-64). The behaviour
against PostgreSQL is in ``tests/integration/test_report_runner.py``."""

import asyncio
import uuid
from typing import Any

import pytest
import structlog.testing
from langgraph.checkpoint.memory import InMemorySaver

from app.llm.contracts import ModelConfig
from app.llm.errors import LlmError
from app.reports import runner as runner_module
from app.reports import service
from app.reports.events import JobEvents
from app.reports.graph import compile_report_graph
from app.reports.models import ReportJob
from app.reports.runner import ReportRunner
from tests.conftest import SENTINEL_SECRET


def job() -> ReportJob:
    return ReportJob(
        id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        thread_id="report:x",
        attempt=1,
        provider="openai",
        prompt_versions={},
    )


def runner() -> ReportRunner:
    def no_gateway(*args: Any) -> Any:
        raise AssertionError("no gateway in these tests")

    return ReportRunner(
        None,  # type: ignore[arg-type]  # every database step is replaced
        gateway_factory=no_gateway,
        graph=compile_report_graph(InMemorySaver()),
        events=JobEvents(),
    )


async def test_a_failure_that_cannot_be_stored_is_logged_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The database is down: the job stays ``running`` until the next startup sweep,
    and the task ends quietly instead of with an unretrieved exception."""

    async def running(*args: object) -> bool:
        raise LlmError("x", code="provider_timeout")

    async def fail(*args: object) -> bool:
        raise OSError(f"connection refused for {SENTINEL_SECRET}")

    monkeypatch.setattr(service, "mark_running", running)
    monkeypatch.setattr(service, "mark_failed", fail)
    reports = runner()
    with structlog.testing.capture_logs() as logs:
        reports.start(job(), resumed=False)
        [task] = list(reports._tasks)
        await asyncio.wait_for(task, 5)
    assert task.exception() is None
    [entry] = [e for e in logs if e["event"] == "report_job_fail_not_stored"]
    assert (entry["code"], entry["error_type"]) == ("provider_timeout", "OSError")
    assert SENTINEL_SECRET not in str(logs)


async def test_after_shutdown_began_nothing_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    async def interrupt(*args: object) -> list[uuid.UUID]:
        return []

    monkeypatch.setattr(service, "interrupt_jobs", interrupt)
    reports = runner()
    await reports.shutdown()
    assert reports.shutting_down
    with pytest.raises(service.ReportError) as refused:
        reports.ensure_accepting()
    assert refused.value.code == "shutting_down"
    reports.start(job(), resumed=False)
    assert reports.running_jobs() == set()


def test_the_grace_is_ten_seconds() -> None:
    assert runner_module.SHUTDOWN_GRACE_SECONDS == 10.0


# --- the checkpoint thread of a completed job (REA-146) ----------------------------------------


class Completed:
    """A runner whose job completes without a database or a model: every step around
    ``run_report`` is replaced, and the order of what follows it is recorded."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, delete_fails: bool = False) -> None:
        self.order: list[str] = []
        self.failed: list[str] = []
        self.report_id = uuid.uuid4()
        self.runner = ReportRunner(
            None,  # type: ignore[arg-type]  # every database step is replaced
            gateway_factory=lambda *args: object(),  # type: ignore[arg-type,return-value]
            graph=compile_report_graph(InMemorySaver()),
            events=JobEvents(),
        )

        async def running(*args: object) -> bool:
            return True

        async def model_config(*args: object) -> ModelConfig:
            return ModelConfig.single("m")

        async def run(*args: object, **kwargs: object) -> uuid.UUID:
            return self.report_id

        async def delete(graph: object, thread_id: str) -> None:
            self.order.append(f"delete {thread_id}")
            if delete_fails:
                raise OSError(f"could not delete for {SENTINEL_SECRET}")

        async def fail(sessionmaker: object, job_id: uuid.UUID, code: str) -> bool:
            self.failed.append(code)
            return True

        def publish(job_id: uuid.UUID, event_type: str, data: dict[str, Any]) -> None:
            self.order.append(event_type)

        monkeypatch.setattr(service, "mark_running", running)
        monkeypatch.setattr(service, "session_model_config", model_config)
        monkeypatch.setattr(service, "mark_failed", fail)
        monkeypatch.setattr(runner_module, "job_deps", lambda *args, **kwargs: None)
        monkeypatch.setattr(runner_module, "run_report", run)
        monkeypatch.setattr(runner_module, "delete_thread", delete)
        monkeypatch.setattr(self.runner._events, "publish", publish)

    async def run(self) -> asyncio.Task[None]:
        self.runner.start(job(), resumed=False)
        [task] = list(self.runner._tasks)
        await asyncio.wait_for(task, 5)
        return task


async def test_a_completed_job_deletes_its_thread_after_the_completed_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    completed = Completed(monkeypatch)
    with structlog.testing.capture_logs() as logs:
        await completed.run()
    assert completed.order == ["job.completed", "delete report:x"]
    assert "report_checkpoint_deleted" in [e["event"] for e in logs]


async def test_a_failed_delete_is_logged_and_the_job_stays_completed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The report is stored: a thread that cannot be deleted fails nothing. Only the
    error's type is logged, never its text, which could quote the DSN."""
    completed = Completed(monkeypatch, delete_fails=True)
    with structlog.testing.capture_logs() as logs:
        task = await completed.run()
    assert task.exception() is None
    assert completed.order == ["job.completed", "delete report:x"]
    assert completed.failed == []  # never marked failed
    [entry] = [e for e in logs if e["event"] == "report_checkpoint_delete_failed"]
    assert entry["error_type"] == "OSError"
    assert SENTINEL_SECRET not in str(logs)
