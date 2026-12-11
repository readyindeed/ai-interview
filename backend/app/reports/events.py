"""Live events of report jobs, inside this process (M06 D9, A12; REA-58).

The job publishes, an SSE stream (T07) subscribes. There is no replay: a client
reads the job's state from the database first, then follows the events.
Publishing never waits. A queue has no size limit, but a job publishes about one
event per criterion, so a subscriber that stops reading holds only a few.
"""

import asyncio
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.reports.schemas import JobProgress

# ``{type, seq, job_id, data}``. ``seq`` counts a subscriber's own events from 1;
# a progress stream numbers its own events again (``JobEventSequencer``).
type JobEvent = dict[str, Any]


class JobEvents:
    def __init__(self) -> None:
        self._subscribers: dict[uuid.UUID, list[_Subscriber]] = {}

    @contextmanager
    def subscribe(self, job_id: uuid.UUID) -> Iterator[asyncio.Queue[JobEvent]]:
        """The job's events from now on, until the ``with`` block ends."""
        subscriber = _Subscriber()
        self._subscribers.setdefault(job_id, []).append(subscriber)
        try:
            yield subscriber.queue
        finally:
            left = self._subscribers[job_id]
            left.remove(subscriber)
            if not left:
                del self._subscribers[job_id]

    def publish(self, job_id: uuid.UUID, event_type: str, data: dict[str, Any]) -> None:
        for subscriber in self._subscribers.get(job_id, ()):
            subscriber.seq += 1
            subscriber.queue.put_nowait(
                {"type": event_type, "seq": subscriber.seq, "job_id": str(job_id), "data": data}
            )

    def subscriber_count(self, job_id: uuid.UUID) -> int:
        return len(self._subscribers.get(job_id, ()))


class _Subscriber:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[JobEvent] = asyncio.Queue()
        self.seq = 0


# --- the typed events of one progress stream (M06 D9; REA-73) -----------------------------------
#
# What ``GET /report-jobs/{id}/events`` sends. The envelope is the turn events' one
# with ``job_id`` instead of ``turn_id``; the order is its own:
#
#     job.status -> job.progress* -> (job.completed | job.failed)?
#
# The status snapshot comes from the database. A stream ends after its terminal
# event, or right after the snapshot when the job is ``interrupted``: resuming it is
# the user's choice, and a new stream follows the resumed attempt.

type JobStatus = Literal["pending", "running", "completed", "failed", "interrupted"]


class _Data(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class JobErrorData(_Data):
    """A failed job's code, its fixed message, and whether Resume can help (A8, A22)."""

    code: str
    message: str
    retryable: bool


class JobStatusData(_Data):
    status: JobStatus
    progress: JobProgress
    attempt: int
    error: JobErrorData | None
    repeat_billing_possible: bool


class JobProgressData(_Data):
    criterion_id: str
    done: int
    failed: int
    total: int


class JobCompletedData(_Data):
    report_id: uuid.UUID


class _Envelope(_Data):
    seq: int
    job_id: uuid.UUID


class JobStatusEvent(_Envelope):
    type: Literal["job.status"] = "job.status"
    data: JobStatusData


class JobProgressEvent(_Envelope):
    type: Literal["job.progress"] = "job.progress"
    data: JobProgressData


class JobCompletedEvent(_Envelope):
    type: Literal["job.completed"] = "job.completed"
    data: JobCompletedData


class JobFailedEvent(_Envelope):
    type: Literal["job.failed"] = "job.failed"
    data: JobErrorData


JobStreamEvent = Annotated[
    JobStatusEvent | JobProgressEvent | JobCompletedEvent | JobFailedEvent,
    Field(discriminator="type"),
]


class SequenceError(RuntimeError):
    """An event out of the D9 order: a bug in the stream, never a client's fault."""


class JobEventSequencer:
    """Numbers one stream's events and refuses any out of order."""

    def __init__(self, job_id: uuid.UUID) -> None:
        self._job_id = job_id
        self._seq = 0
        self._started = False
        self.ended = False

    def _next(self) -> int:
        if self.ended:
            raise SequenceError("nothing follows a terminal event")
        self._seq += 1
        return self._seq

    def _after_snapshot(self) -> int:
        if not self._started:
            raise SequenceError("the status snapshot comes first")
        return self._next()

    def status(self, data: JobStatusData) -> JobStatusEvent:
        if self._started:
            raise SequenceError("one status snapshot per stream")
        self._started = True
        return JobStatusEvent(seq=self._next(), job_id=self._job_id, data=data)

    def progress(self, data: JobProgressData) -> JobProgressEvent:
        return JobProgressEvent(seq=self._after_snapshot(), job_id=self._job_id, data=data)

    def completed(self, data: JobCompletedData) -> JobCompletedEvent:
        event = JobCompletedEvent(seq=self._after_snapshot(), job_id=self._job_id, data=data)
        self.ended = True
        return event

    def failed(self, data: JobErrorData) -> JobFailedEvent:
        event = JobFailedEvent(seq=self._after_snapshot(), job_id=self._job_id, data=data)
        self.ended = True
        return event
