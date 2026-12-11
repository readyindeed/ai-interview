"""The in-process job events (M06 D9, A12; REA-58)."""

import asyncio
import uuid

from app.reports.events import JobEvents

JOB, OTHER = uuid.UUID(int=1), uuid.UUID(int=2)


def drain(queue: asyncio.Queue[dict[str, object]]) -> list[dict[str, object]]:
    return [queue.get_nowait() for _ in range(queue.qsize())]


async def test_every_subscriber_of_a_job_gets_its_events_in_order() -> None:
    events = JobEvents()
    with events.subscribe(JOB) as first, events.subscribe(JOB) as second:
        events.publish(JOB, "job.progress", {"done": 1})
        events.publish(JOB, "job.progress", {"done": 2})
        got = drain(first)
        assert got == drain(second)
    assert got == [
        {"type": "job.progress", "seq": 1, "job_id": str(JOB), "data": {"done": 1}},
        {"type": "job.progress", "seq": 2, "job_id": str(JOB), "data": {"done": 2}},
    ]


async def test_a_subscriber_gets_no_event_of_another_job() -> None:
    events = JobEvents()
    with events.subscribe(JOB) as queue:
        events.publish(OTHER, "job.progress", {})
        assert queue.empty()


async def test_publishing_without_a_subscriber_does_nothing() -> None:
    events = JobEvents()
    events.publish(JOB, "job.progress", {})
    with events.subscribe(JOB) as queue:
        assert queue.empty()  # no replay


async def test_a_left_subscriber_is_forgotten() -> None:
    events = JobEvents()
    try:
        with events.subscribe(JOB) as queue:
            raise RuntimeError("the client went away")
    except RuntimeError:
        pass
    events.publish(JOB, "job.progress", {})
    assert queue.empty()
    assert events.subscriber_count(JOB) == 0


async def test_a_subscriber_that_never_reads_does_not_block_the_job() -> None:
    events = JobEvents()
    with events.subscribe(JOB) as queue:
        for _ in range(1000):
            events.publish(JOB, "job.progress", {})
        assert queue.qsize() == 1000
