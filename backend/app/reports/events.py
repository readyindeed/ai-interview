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
from typing import Any

# ``{type, seq, job_id, data}``. ``seq`` counts a subscriber's own events from 1.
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
