"""How many criteria of a running job are done (M06 D9, A12; REA-58).

One tracker belongs to one attempt of a job. It remembers which criteria
finished, not just how many, so a criterion is never counted twice. A resume
starts from what the checkpoint already holds, with ``failed`` back at 0.

Progress is only information: if it cannot be written, that is logged and the
job goes on, because the answers it counts are already paid for.
"""

import uuid
from collections.abc import Awaitable, Callable, Iterable

import structlog

from app.reports.events import JobEvents
from app.reports.schemas import JobProgress

logger = structlog.stdlib.get_logger(__name__)


class ProgressTracker:
    def __init__(
        self,
        job_id: uuid.UUID,
        total: int,
        *,
        write: Callable[[JobProgress], Awaitable[None]],
        events: JobEvents,
    ) -> None:
        self._job_id = job_id
        self._total = total
        self._write = write
        self._events = events
        self._done: set[str] = set()
        self._failed: set[str] = set()

    async def begin(self, done: Iterable[str]) -> None:
        """The attempt starts, with ``done`` finished by an earlier one."""
        self._done = set(done)
        self._failed = set()
        await self._save()

    async def finished(self, criterion_id: str) -> None:
        if criterion_id not in self._done:
            self._done.add(criterion_id)
            await self._changed(criterion_id)

    async def failed(self, criterion_id: str) -> None:
        if criterion_id not in self._failed:
            self._failed.add(criterion_id)
            await self._changed(criterion_id)

    def _now(self) -> JobProgress:
        return JobProgress(total=self._total, done=len(self._done), failed=len(self._failed))

    async def _changed(self, criterion_id: str) -> None:
        await self._save()
        data = {"criterion_id": criterion_id, **self._now().model_dump()}
        self._events.publish(self._job_id, "job.progress", data)

    async def _save(self) -> None:
        try:
            await self._write(self._now())
        except Exception as exc:
            # The type only: a database error can quote the statement's values.
            logger.warning(
                "report_progress_write_failed",
                report_job_id=str(self._job_id),
                error_type=type(exc).__name__,
            )
