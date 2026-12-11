"""The job runner's own rules, without a database (M06 D14; REA-64). The behaviour
against PostgreSQL is in ``tests/integration/test_report_runner.py``."""

import asyncio
import uuid
from typing import Any

import pytest
import structlog.testing
from langgraph.checkpoint.memory import InMemorySaver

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
