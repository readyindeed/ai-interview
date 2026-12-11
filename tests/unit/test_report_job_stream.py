"""The progress stream of one report job (M06 D9, A12; REA-73).

The order is enforced by ``JobEventSequencer``: a ``job.status`` snapshot first,
then ``job.progress``, then at most one terminal event, and nothing after it.
``job_stream`` subscribes before it reads the snapshot, so a job that ends while
the snapshot is read still ends the stream exactly once.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable

import pytest
from pydantic import TypeAdapter

from app.reports.events import (
    JobCompletedData,
    JobErrorData,
    JobEvents,
    JobEventSequencer,
    JobProgressData,
    JobStatusData,
    JobStreamEvent,
    SequenceError,
)
from app.reports.schemas import JobProgress
from app.reports.stream import JobSnapshot, job_stream

JOB = uuid.UUID(int=7)
REPORT = uuid.UUID(int=8)
FAILED = JobErrorData(code="provider_timeout", message="Resume it.", retryable=True)


def status(state: str = "running", *, error: JobErrorData | None = None) -> JobStatusData:
    return JobStatusData(
        status=state,  # type: ignore[arg-type]
        progress=JobProgress(total=6, done=1, failed=0),
        attempt=1,
        error=error,
        repeat_billing_possible=False,
    )


def progress(criterion_id: str, done: int) -> JobProgressData:
    return JobProgressData(criterion_id=criterion_id, done=done, failed=0, total=6)


# --- the sequencer ---------------------------------------------------------------------------


def test_the_snapshot_comes_first_and_seq_counts_from_one() -> None:
    sequencer = JobEventSequencer(JOB)
    with pytest.raises(SequenceError):
        sequencer.progress(progress("capacity", 2))
    first = sequencer.status(status())
    second = sequencer.progress(progress("capacity", 2))
    third = sequencer.completed(JobCompletedData(report_id=REPORT))
    assert [(e.type, e.seq) for e in (first, second, third)] == [
        ("job.status", 1),
        ("job.progress", 2),
        ("job.completed", 3),
    ]
    assert first.job_id == JOB
    assert sequencer.ended


def test_only_one_snapshot() -> None:
    sequencer = JobEventSequencer(JOB)
    sequencer.status(status())
    with pytest.raises(SequenceError):
        sequencer.status(status())


@pytest.mark.parametrize("terminal", ["completed", "failed"])
def test_nothing_follows_a_terminal_event(terminal: str) -> None:
    sequencer = JobEventSequencer(JOB)
    sequencer.status(status())
    if terminal == "completed":
        sequencer.completed(JobCompletedData(report_id=REPORT))
    else:
        sequencer.failed(FAILED)
    for later in (
        lambda: sequencer.progress(progress("capacity", 2)),
        lambda: sequencer.completed(JobCompletedData(report_id=REPORT)),
        lambda: sequencer.failed(FAILED),
    ):
        with pytest.raises(SequenceError):
            later()


def test_an_event_parses_back_into_its_exact_class() -> None:
    sequencer = JobEventSequencer(JOB)
    events = [sequencer.status(status()), sequencer.failed(FAILED)]
    parsed = [TypeAdapter(JobStreamEvent).validate_json(e.model_dump_json()) for e in events]
    assert parsed == events
    assert events[1].model_dump(mode="json") == {
        "type": "job.failed",
        "seq": 2,
        "job_id": str(JOB),
        "data": {"code": "provider_timeout", "message": "Resume it.", "retryable": True},
    }


# --- the stream ------------------------------------------------------------------------------


def snapshot_of(
    data: JobStatusData, report_id: uuid.UUID | None = None
) -> Callable[[], Awaitable[JobSnapshot]]:
    async def load() -> JobSnapshot:
        return JobSnapshot(status=data, report_id=report_id)

    return load


async def collect(events: JobEvents, load: Callable[[], Awaitable[JobSnapshot]]) -> list[str]:
    async with asyncio.timeout(5):
        return [e.type async for e in job_stream(events, JOB, load)]


async def test_a_completed_job_gives_its_snapshot_and_its_terminal_event() -> None:
    events = JobEvents()
    got = [e async for e in job_stream(events, JOB, snapshot_of(status("completed"), REPORT))]
    assert [e.type for e in got] == ["job.status", "job.completed"]
    assert got[1].data == JobCompletedData(report_id=REPORT)
    assert events.subscriber_count(JOB) == 0


async def test_a_failed_job_gives_its_snapshot_and_its_failure() -> None:
    events = JobEvents()
    got = [e async for e in job_stream(events, JOB, snapshot_of(status("failed", error=FAILED)))]
    assert [e.type for e in got] == ["job.status", "job.failed"]
    assert got[1].data == FAILED


async def test_an_interrupted_job_gives_its_snapshot_only() -> None:
    """Interrupted is not terminal (D9): the client offers Resume, then opens a new stream."""
    events = JobEvents()
    assert await collect(events, snapshot_of(status("interrupted"))) == ["job.status"]
    assert events.subscriber_count(JOB) == 0


async def test_a_running_job_streams_its_progress_then_its_end() -> None:
    events = JobEvents()
    stream = job_stream(events, JOB, snapshot_of(status("running")))
    assert (await anext(stream)).type == "job.status"
    events.publish(JOB, "job.progress", progress("capacity", 2).model_dump())
    events.publish(JOB, "job.unknown", {})  # a type this stream does not know: skipped
    events.publish(JOB, "job.completed", {"report_id": str(REPORT)})
    events.publish(JOB, "job.progress", progress("scaling", 3).model_dump())  # after the end
    rest = [e async for e in stream]
    assert [(e.type, e.seq) for e in rest] == [("job.progress", 2), ("job.completed", 3)]
    assert events.subscriber_count(JOB) == 0


async def test_a_job_that_ends_while_the_snapshot_is_read_ends_the_stream_once() -> None:
    """The stream subscribed first, so the terminal event is queued and the snapshot
    already shows the end: exactly one terminal event, not zero and not two."""
    events = JobEvents()

    async def load() -> JobSnapshot:
        events.publish(JOB, "job.completed", {"report_id": str(REPORT)})
        return JobSnapshot(status=status("completed"), report_id=REPORT)

    assert await collect(events, load) == ["job.status", "job.completed"]


async def test_a_job_that_ends_just_after_a_running_snapshot_is_not_missed() -> None:
    events = JobEvents()

    async def load() -> JobSnapshot:
        snapshot = JobSnapshot(status=status("running"), report_id=None)
        events.publish(JOB, "job.failed", FAILED.model_dump())
        return snapshot

    assert await collect(events, load) == ["job.status", "job.failed"]


async def test_closing_the_stream_unsubscribes() -> None:
    events = JobEvents()
    stream = job_stream(events, JOB, snapshot_of(status("pending")))
    await anext(stream)
    assert events.subscriber_count(JOB) == 1
    await stream.aclose()
    assert events.subscriber_count(JOB) == 0


async def test_a_failed_snapshot_read_unsubscribes() -> None:
    events = JobEvents()

    async def load() -> JobSnapshot:
        raise LookupError("gone")

    with pytest.raises(LookupError):
        await collect(events, load)
    assert events.subscriber_count(JOB) == 0


# --- a job that ends without a live event (review of REA-73) ------------------------------------


def changing(*states: JobSnapshot) -> Callable[[], Awaitable[JobSnapshot]]:
    """Each read returns the next snapshot, then the last one again."""
    queue = list(states)

    async def load() -> JobSnapshot:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return load


@pytest.mark.parametrize(
    ("later", "expected"),
    [
        (JobSnapshot(status("interrupted"), None), ["job.status"]),
        (JobSnapshot(status("failed", error=FAILED), None), ["job.status", "job.failed"]),
        (JobSnapshot(status("completed"), REPORT), ["job.status", "job.completed"]),
    ],
)
async def test_a_job_that_ends_without_an_event_still_ends_the_stream(
    later: JobSnapshot, expected: list[str]
) -> None:
    """The runner publishes nothing when it cannot store a failure, when the job was no
    longer pending, or on a shutdown. The stream reads the job again while it waits."""
    events = JobEvents()
    load = changing(JobSnapshot(status("running"), None), later)
    async with asyncio.timeout(5):
        got = [e async for e in job_stream(events, JOB, load, recheck_seconds=0.01)]
    assert [e.type for e in got] == expected
    assert events.subscriber_count(JOB) == 0


async def test_a_job_still_running_keeps_the_stream_open() -> None:
    events = JobEvents()
    reads = 0

    async def load() -> JobSnapshot:
        nonlocal reads
        reads += 1
        return JobSnapshot(status("running"), None)

    stream = job_stream(events, JOB, load, recheck_seconds=0.01)
    assert (await anext(stream)).type == "job.status"
    waiting = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.1)
    assert not waiting.done()  # nothing sent: a re-read that changed nothing is silent
    assert reads > 2
    events.publish(JOB, "job.completed", {"report_id": str(REPORT)})
    assert (await waiting).type == "job.completed"
    await stream.aclose()
