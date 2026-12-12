"""The report job runner (M06 D7, D8, D14, A8, A11, A13; REA-64).

A report job runs as an ``asyncio`` task of this process, never as part of the HTTP
request that started it: closing the request, or an SSE stream, does not touch it.
The tasks are held in a registry (``app.state.report_runner``). Single process only.

* **Start.** After the request's transaction commits, ``start`` creates the task. The
  task moves the job ``pending -> running`` (compare-and-set) before its first call.
* **Resume.** The resume's compare-and-set already moved the job to ``running`` and
  counted the attempt. With a checkpoint for the job's thread, LangGraph continues
  from it: finished criteria are not asked again. Without one (the job never ran),
  the run starts again from the frozen evidence.
* **End.** Success: ``save_report`` completed the job in the report's transaction.
  Failure: ``failed`` with the error's code and a fixed message (A8). A cancellation
  is re-raised; the shutdown marks the job.
* **Checkpoint thread (REA-146).** After ``job.completed`` the task deletes the
  job's thread: the report never reads it again. A failed delete is logged with
  the error's type only and fails nothing; the next startup's checkpoint sweep
  deletes what is left (``service.threads_to_delete``). A ``failed`` or
  ``interrupted`` job keeps its thread for the resume.
* **Shutdown.** New jobs and resumes get 503 ``shutting_down``; the tasks are
  cancelled, given ``SHUTDOWN_GRACE_SECONDS`` to stop, then their jobs are marked
  ``interrupted`` under ``asyncio.shield``. A job whose task did not start is left
  ``pending`` and the next startup sweep marks it.

Each attempt gets its own ``parent_execution_id`` and gateway (A11). Nothing starts a
paid call on its own: only a request or a resume does.
"""

import asyncio
import uuid

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.llm.errors import LlmError
from app.llm.gateway import GatewayFactory
from app.reports import service
from app.reports.errors import ReportRunError, failure_message, failure_resumable
from app.reports.evaluation import report_recorder
from app.reports.events import JobEvents
from app.reports.graph import ReportGraph, delete_thread, has_checkpoint, job_deps, run_report
from app.reports.models import ReportJob
from app.reports.prompts import report_prompt_versions

logger = structlog.stdlib.get_logger(__name__)

type Sessionmaker = async_sessionmaker[AsyncSession]

# D14. Docker's default stop timeout is also 10 s; Compose gives the app 20 (REA-64).
SHUTDOWN_GRACE_SECONDS = 10.0


class ReportRunner:
    def __init__(
        self,
        sessionmaker: Sessionmaker,
        *,
        gateway_factory: GatewayFactory,
        graph: ReportGraph,
        events: JobEvents,
    ) -> None:
        """``graph`` is compiled with the app's PostgreSQL checkpointer."""
        self._sessionmaker = sessionmaker
        self._gateway_factory = gateway_factory
        self._graph = graph
        self._events = events
        self._tasks: dict[asyncio.Task[None], uuid.UUID] = {}
        self._shutting_down = False

    @property
    def shutting_down(self) -> bool:
        return self._shutting_down

    @property
    def graph(self) -> ReportGraph:
        """The compiled graph; the startup's checkpoint sweep deletes with its saver."""
        return self._graph

    def running_jobs(self) -> set[uuid.UUID]:
        return set(self._tasks.values())

    def ensure_accepting(self) -> None:
        """503 ``shutting_down`` once the shutdown has begun (D14)."""
        if self._shutting_down:
            raise service.ReportError("shutting_down")

    def start(self, job: ReportJob, *, resumed: bool) -> None:
        """Runs one attempt of ``job`` in its own task. Call it after the transaction
        that created or resumed the job has committed."""
        if self._shutting_down:
            # Between the route's check and here. The next startup sweep marks it.
            logger.warning("report_job_not_started", report_job_id=str(job.id))
            return
        task = asyncio.create_task(self._run(job, resumed=resumed), name=f"report-job:{job.id}")
        self._tasks[task] = job.id
        task.add_done_callback(self._forget)

    def _forget(self, task: asyncio.Task[None]) -> None:
        self._tasks.pop(task, None)

    async def _run(self, job: ReportJob, *, resumed: bool) -> None:
        # The task copied the request's context; the job's lines carry its own ids (A13).
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            report_job_id=str(job.id), session_id=str(job.session_id)
        )
        try:
            await self._attempt(job, resumed=resumed)
        except asyncio.CancelledError:
            logger.info("report_job_cancelled")
            raise
        except (LlmError, ReportRunError) as exc:
            await self._fail(job, exc.code)
        except Exception as exc:
            # The type only: the text could quote the database or the model.
            logger.error("report_job_crashed", error_type=type(exc).__name__)
            await self._fail(job, "internal_error")

    async def _attempt(self, job: ReportJob, *, resumed: bool) -> None:
        if resumed:
            logger.info("report_job_resumed", attempt=job.attempt)
            if job.prompt_versions != (current := report_prompt_versions()):
                # Decided for REA-64: continue with the current prompts. Each call's
                # ``llm_calls`` row records the version it actually used.
                logger.warning(
                    "report_prompt_versions_changed", frozen=job.prompt_versions, current=current
                )
        elif not await service.mark_running(self._sessionmaker, job.id):
            logger.warning("report_job_not_pending")
            return
        else:
            logger.info("report_job_started", attempt=job.attempt)

        model_config = await service.session_model_config(self._sessionmaker, job.session_id)
        gateway = self._gateway_factory(
            job.provider, model_config, report_recorder(self._sessionmaker), None
        )
        deps = job_deps(
            self._sessionmaker,
            job,
            gateway=gateway,
            events=self._events,
            parent_execution_id=uuid.uuid4(),
        )
        from_checkpoint = resumed and await has_checkpoint(self._graph, job.thread_id)
        report_id = await run_report(
            self._graph, deps, thread_id=job.thread_id, resume=from_checkpoint
        )
        logger.info("report_job_completed", report_id=str(report_id), attempt=job.attempt)
        self._events.publish(job.id, "job.completed", {"report_id": str(report_id)})
        await self._delete_thread(job.thread_id)

    async def _delete_thread(self, thread_id: str) -> None:
        """The report is stored: its thread is no longer recovery state (REA-146)."""
        try:
            await delete_thread(self._graph, thread_id)
        except Exception as exc:
            # The type only: the text could quote the DSN. The job stays completed.
            logger.error("report_checkpoint_delete_failed", error_type=type(exc).__name__)
            return
        logger.info("report_checkpoint_deleted")

    async def _fail(self, job: ReportJob, code: str) -> None:
        try:
            marked = await service.mark_failed(self._sessionmaker, job.id, code)
        except Exception as exc:
            # The job stays ``running`` until the next startup sweep marks it.
            logger.error("report_job_fail_not_stored", code=code, error_type=type(exc).__name__)
            return
        logger.warning("report_job_failed", code=code, marked=marked)
        if marked:
            self._events.publish(
                job.id,
                "job.failed",
                {
                    "code": code,
                    "message": failure_message(code),
                    "retryable": failure_resumable(code),
                },
            )

    async def shutdown(self) -> None:
        """Stops every job of this process (D14). Re-raises a cancellation, after the
        jobs are marked."""
        self._shutting_down = True
        tasks = dict(self._tasks)
        for task in tasks:
            task.cancel()
        try:
            if tasks:
                await asyncio.wait(tasks, timeout=SHUTDOWN_GRACE_SECONDS)
        finally:
            await asyncio.shield(self._interrupt(set(tasks.values())))

    async def _interrupt(self, job_ids: set[uuid.UUID]) -> None:
        if not job_ids:
            return
        try:
            marked = await service.interrupt_jobs(self._sessionmaker, job_ids)
        except Exception as exc:
            # The next startup sweep marks them instead.
            logger.error("report_shutdown_mark_failed", error_type=type(exc).__name__)
            return
        for job_id in marked:
            logger.info("report_job_interrupted", report_job_id=str(job_id))
