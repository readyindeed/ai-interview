"""``GET /api/report-jobs/{id}/events``: a report job's progress as SSE (M06 D9; REA-73).

Real PostgreSQL and the real app with its lifespan; a scripted fake model answers.
httpx's ``ASGITransport`` returns a stream's body once it has ended, which is enough
to check the order. The disconnect test drives the app as uvicorn does.
"""

import asyncio
import json
import uuid
from typing import Any

import httpx
from fastapi import FastAPI

from app.config import Settings
from app.llm.fake import FakeStructured
from app.reports import service
from tests.conftest import serve
from tests.integration.report_fixtures import Maker, finished_session
from tests.integration.test_report_runner import (
    LAST,
    Models,
    app_for,
    job_without_app,
    request,
    wait_for,
)
from tests.integration.test_turns_api import Sse, parse_sse
from tests.report_eval_fixtures import CRITERIA
from tests.report_graph_fixtures import ReportModel, criterion_answer, until


def events_path(job_id: uuid.UUID | str) -> str:
    return f"/api/report-jobs/{job_id}/events"


async def stream(client: httpx.AsyncClient, job_id: uuid.UUID | str) -> list[Sse]:
    response = await client.get(events_path(job_id))
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return parse_sse(response.text)


def check_envelopes(events: list[Sse], job_id: uuid.UUID | str) -> None:
    for number, event in enumerate(events, start=1):
        assert set(event.payload) == {"type", "seq", "job_id", "data"}
        assert (event.event, event.id) == (event.payload["type"], str(number))
        assert (event.payload["seq"], event.payload["job_id"]) == (number, str(job_id))


async def test_a_running_job_streams_its_snapshot_first_then_progress_then_one_end(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    models = Models(ReportModel(hold=(LAST,)))
    session_id = await finished_session(sessionmaker, test_settings)
    async with serve(app_for(test_settings, models)) as client:
        job_id = (await request(client, session_id)).json()["job"]["id"]
        await until(lambda: models.model.in_flight == {LAST})
        # Every other criterion is stored as done. Its live event may still be on
        # its way, so the stream can carry it after the snapshot: no assumption below.
        await until_stored_done(sessionmaker, job_id, len(CRITERIA) - 1)
        reading = asyncio.create_task(stream(client, job_id))
        await until(lambda: client_subscribed(client, job_id))
        models.model.release(LAST)
        async with asyncio.timeout(10):
            events = await reading
    check_envelopes(events, job_id)
    types = [e.event for e in events]
    assert types[0] == "job.status"
    snapshot = events[0].payload["data"]
    assert (snapshot["status"], snapshot["error"]) == ("running", None)
    # Then progress only, then exactly one terminal event, last.
    assert types[-1] == "job.completed"
    assert set(types[1:-1]) == {"job.progress"}
    progress = [e.payload["data"] for e in events[1:-1]]
    assert all(p["done"] >= snapshot["progress"]["done"] for p in progress)
    assert progress[-1] == {
        "criterion_id": LAST,
        "done": len(CRITERIA),
        "failed": 0,
        "total": len(CRITERIA),
    }
    report_id = await stored_report_id(sessionmaker, session_id)
    assert events[-1].payload["data"] == {"report_id": report_id}


async def until_stored_done(maker: Maker, job_id: str, done: int) -> None:
    async with asyncio.timeout(10):
        while (await service.get_job(maker, uuid.UUID(job_id))).progress["done"] < done:  # noqa: ASYNC110
            await asyncio.sleep(0.01)


def client_subscribed(client: httpx.AsyncClient, job_id: str) -> bool:
    app: FastAPI = client._transport.app  # type: ignore[attr-defined]
    count: int = app.state.report_events.subscriber_count(uuid.UUID(job_id))
    return count == 1


async def stored_report_id(maker: Maker, session_id: uuid.UUID) -> str:
    report, _ = await service.get_report(maker, session_id)
    return str(report.id)


async def test_a_completed_job_gives_its_snapshot_and_its_end_then_closes(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    models = Models()
    session_id = await finished_session(sessionmaker, test_settings)
    async with serve(app_for(test_settings, models)) as client:
        job_id = (await request(client, session_id)).json()["job"]["id"]
        await wait_for(sessionmaker, job_id, "completed")
        first = await stream(client, job_id)
        again = await stream(client, job_id)  # no replay: the same snapshot and end
    for events in (first, again):
        check_envelopes(events, job_id)
        assert [e.event for e in events] == ["job.status", "job.completed"]
        assert events[0].payload["data"]["progress"]["done"] == len(CRITERIA)
        assert events[1].payload["data"] == {
            "report_id": await stored_report_id(sessionmaker, session_id)
        }


async def test_a_failed_job_gives_its_snapshot_and_its_failure_then_closes(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    invalid = FakeStructured(json.dumps(criterion_answer(LAST, 3, "M99")))
    models = Models(ReportModel(entries={LAST: invalid}))
    session_id = await finished_session(sessionmaker, test_settings)
    async with serve(app_for(test_settings, models)) as client:
        job_id = (await request(client, session_id)).json()["job"]["id"]
        await wait_for(sessionmaker, job_id, "failed")
        events = await stream(client, job_id)
    check_envelopes(events, job_id)
    assert [e.event for e in events] == ["job.status", "job.failed"]
    error = {
        "code": "criterion_output_invalid",
        "message": events[1].payload["data"]["message"],
        "retryable": True,
    }
    assert events[0].payload["data"]["status"] == "failed"
    assert events[0].payload["data"]["error"] == error
    assert events[1].payload["data"] == error
    assert "Resume" in error["message"]


async def test_a_failure_resume_cannot_fix_is_not_retryable(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    left = await job_without_app(
        sessionmaker,
        test_settings,
        status="failed",
        error_code="decision_refused",
        error_message="The session's model could not evaluate this interview.",
    )
    async with serve(app_for(test_settings, Models())) as client:
        events = await stream(client, left.id)
        view = (await client.get(f"/api/report-jobs/{left.id}")).json()["job"]
    assert [e.event for e in events] == ["job.status", "job.failed"]
    assert events[1].payload["data"]["retryable"] is False
    # The job view says the same, so a reloaded page needs no stream to decide.
    assert view["error"] == events[1].payload["data"]


async def test_an_interrupted_job_gives_its_snapshot_only(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    left = await job_without_app(sessionmaker, test_settings, status="running")
    models = Models()
    async with serve(app_for(test_settings, models)) as client:  # the sweep interrupts it
        events = await stream(client, left.id)
    check_envelopes(events, left.id)
    assert [e.event for e in events] == ["job.status"]
    assert events[0].payload["data"]["status"] == "interrupted"
    assert models.total_calls() == 0  # reading the stream resumes nothing


async def test_an_unknown_job_is_a_json_404(sessionmaker: Maker, test_settings: Settings) -> None:
    async with serve(app_for(test_settings, Models())) as client:
        response = await client.get(events_path(uuid.uuid4()))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "report_job_not_found"


async def test_the_stream_needs_no_csrf_header(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """A GET is read-only: no ``X-App-Request`` (M00 D7). The client sends none."""
    left = await job_without_app(sessionmaker, test_settings, status="interrupted")
    async with serve(app_for(test_settings, Models())) as client:
        response = await client.get(events_path(left.id), headers={"Accept": "text/event-stream"})
    assert response.status_code == 200


# --- disconnect -------------------------------------------------------------------------------


async def _read_then_disconnect(app: FastAPI, path: str) -> bytes:
    """GET ``path`` as uvicorn would, and go away after the first event."""
    gone = asyncio.Event()
    received = bytearray()

    async def receive() -> dict[str, Any]:
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.body":
            received.extend(message.get("body", b""))
            if b"event: job.status" in received:
                gone.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"127.0.0.1:8000"), (b"accept", b"text/event-stream")],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
        "state": {},
    }
    await asyncio.wait_for(app(scope, receive, send), timeout=10)
    return bytes(received)


async def test_closing_the_stream_leaves_the_job_running(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    models = Models(ReportModel(hold=(LAST,)))
    session_id = await finished_session(sessionmaker, test_settings)
    app = app_for(test_settings, models)
    async with serve(app) as client:
        job_id = (await request(client, session_id)).json()["job"]["id"]
        await until(lambda: models.model.in_flight == {LAST})
        await until_stored_done(sessionmaker, job_id, len(CRITERIA) - 1)
        received = await _read_then_disconnect(app, events_path(job_id))
        got = [e.event for e in parse_sse(received.decode())]
        # The snapshot, then at most a late progress event of an earlier criterion.
        assert got[0] == "job.status"
        assert set(got[1:]) <= {"job.progress"}
        assert app.state.report_events.subscriber_count(uuid.UUID(job_id)) == 0
        assert (await wait_for(sessionmaker, job_id, "running")).status == "running"
        models.model.release(LAST)
        done = await wait_for(sessionmaker, job_id, "completed", "failed")
    assert done.status == "completed"
    assert models.model.calls[LAST] == 1


async def test_a_job_whose_stored_data_is_broken_is_refused_before_the_stream(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """Once the stream runs, its 200 is sent and an error can only end it silently.
    A completed job without its report is refused as JSON first (REA-73 review)."""
    left = await job_without_app(sessionmaker, test_settings, status="completed")
    async with serve(app_for(test_settings, Models())) as client:
        response = await client.get(events_path(left.id))
    assert response.status_code == 500
    assert response.headers["content-type"].startswith("application/json")
