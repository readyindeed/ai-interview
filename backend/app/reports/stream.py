"""The progress stream of one report job (M06 D9, A12; REA-73).

``job_stream`` yields the typed events that ``GET /report-jobs/{id}/events`` sends:

1. It **subscribes first**, then reads the job's snapshot from the database. A job
   that ends between the two is therefore never missed: its terminal event is
   already queued.
2. ``job.status`` with the snapshot.
3. A ``completed`` or ``failed`` snapshot is followed by its terminal event, and the
   stream ends. An ``interrupted`` one ends the stream at once: only the user can
   resume it, and a resumed attempt gets a new stream.
4. Otherwise the job's live events follow, until its terminal event. While it
   waits, the stream reads the job again every ``RECHECK_SECONDS``: the runner
   publishes no event when it cannot store a failure or on a shutdown, and a
   stream must not wait for an end that never comes.

The snapshot can show the end and the queue can hold its event too; the sequencer
lets exactly one terminal event through. There is no replay: a reconnecting client
gets a fresh snapshot.

Leaving the stream (the client went away, or the server cancels it) only
unsubscribes. The job runs in its own task and never notices (D9).
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

from pydantic import ValidationError

from app.reports.events import (
    JobCompletedData,
    JobErrorData,
    JobEvents,
    JobEventSequencer,
    JobProgressData,
    JobStatusData,
    JobStreamEvent,
)


@dataclass(frozen=True)
class JobSnapshot:
    """The job as stored. ``report_id`` is set for a completed job only."""

    status: JobStatusData
    report_id: uuid.UUID | None


# How often a waiting stream reads its job again (see ``job_stream``).
RECHECK_SECONDS = 5.0


async def job_stream(
    events: JobEvents,
    job_id: uuid.UUID,
    load: Callable[[], Awaitable[JobSnapshot]],
    *,
    recheck_seconds: float = RECHECK_SECONDS,
) -> AsyncIterator[JobStreamEvent]:
    with events.subscribe(job_id) as queue:
        sequencer = JobEventSequencer(job_id)
        snapshot = await load()
        yield sequencer.status(snapshot.status)
        live, ending = _ending(sequencer, snapshot)
        if not live:
            if ending is not None:
                yield ending
            return
        while not sequencer.ended:
            try:
                async with asyncio.timeout(recheck_seconds):
                    published = await queue.get()
            except TimeoutError:
                # The runner publishes nothing when it cannot store a failure, when
                # the job was no longer pending, or on a shutdown: the database
                # says whether the job is still live.
                live, ending = _ending(sequencer, await load())
                if live:
                    continue
                if ending is not None:
                    yield ending
                return
            try:
                event = _typed(sequencer, published["type"], published["data"])
            except ValidationError:
                continue  # the publisher's bug; the next event or the end still comes
            if event is not None:
                yield event


def _ending(
    sequencer: JobEventSequencer, snapshot: JobSnapshot
) -> tuple[bool, JobStreamEvent | None]:
    """Whether a stored job is still live and, if not, the terminal event that ends
    its stream (``None`` for ``interrupted``: no terminal event)."""
    state = snapshot.status
    if state.status in ("pending", "running"):
        return True, None
    if state.status == "completed" and snapshot.report_id is not None:
        return False, sequencer.completed(JobCompletedData(report_id=snapshot.report_id))
    if state.status == "failed" and state.error is not None:
        return False, sequencer.failed(state.error)
    return False, None


def _typed(
    sequencer: JobEventSequencer, event_type: str, data: dict[str, object]
) -> JobStreamEvent | None:
    match event_type:
        case "job.progress":
            return sequencer.progress(JobProgressData.model_validate(data))
        case "job.completed":
            return sequencer.completed(JobCompletedData.model_validate(data))
        case "job.failed":
            return sequencer.failed(JobErrorData.model_validate(data))
        case _:
            return None  # a type this stream does not send
