"""Report requests and reads (M06 D7, D8, A2, A6, A22; REA-37).

``request_report`` creates the one job of a finished session and freezes the
evidence it will be judged on. It makes no model call. Everything happens in
one transaction, so a refusal or a failure leaves nothing behind:

1. lock the session row (``FOR UPDATE``), then the draft (inside ``freeze``):
   the same lock order as a turn. Parallel requests run one after the other;
2. the checks, in the order of ``request_report``;
3. freeze the canvas, build the evidence, insert the job.

The session lock already stops a second job; the partial unique index
``uq_report_jobs_open`` is the database's own guarantee on top of it, and its
violation is the same ``report_job_exists``.

The structured-output check runs before the transaction: its first call imports
LiteLLM, which takes seconds, and no row may stay locked that long. What it reads
(the session's provider and models) never changes.
"""

import asyncio
import uuid
from collections.abc import Iterable, Sequence
from typing import Literal, cast

import structlog
from pydantic import ValidationError
from sqlalchemy import column, exists, func, or_, select, table, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.canvas import service as canvas_service
from app.config import Settings
from app.interview.model_config import parse_model_config
from app.interview.models import InterviewSession
from app.interview.service import StoredDataError
from app.llm.capabilities import Eligibility, check_eligibility, required_for_profile
from app.llm.contracts import ModelConfig
from app.llm.gateway import model_capabilities
from app.reports.errors import failure_message, failure_resumable
from app.reports.events import JobStatus
from app.reports.evidence import build_evidence, load_scenario
from app.reports.models import (
    ONE_OPEN_JOB_INDEX,
    OPEN_STATUSES,
    CriterionResultRow,
    FeedbackReport,
    ReportJob,
)
from app.reports.prompts import report_prompt_versions
from app.reports.schemas import JobProgress
from app.settings.credentials import CredentialStore

logger = structlog.stdlib.get_logger(__name__)

type Sessionmaker = async_sessionmaker[AsyncSession]

# The report workflow a job runs (A22): ``app.reports.graph``.
WORKFLOW_VERSION = "report@1"
# The first scenario snapshot with a rubric a report can score (A2).
MIN_SNAPSHOT_SCHEMA_VERSION = 4

type ErrorCode = Literal[
    "session_not_found",
    "session_not_finished",
    "report_unsupported_snapshot",
    "report_exists",
    "report_job_exists",
    "provider_key_missing",
    "model_capability_missing",
    "report_job_not_found",
    "report_not_found",
    "invalid_job_state",
    "job_not_retryable",
    "shutting_down",
]

_MESSAGES: dict[ErrorCode, str] = {
    "session_not_found": "Session not found.",
    "session_not_finished": "Finish the interview before requesting a report.",
    "report_unsupported_snapshot": "This session was created by an older version and cannot "
    "get a report.",
    "report_exists": "This session already has a report.",
    "report_job_exists": "A report was already requested for this session.",
    "provider_key_missing": "No API key is configured for this provider.",
    "model_capability_missing": "The session's model cannot produce a report.",
    "report_job_not_found": "Report job not found.",
    "report_not_found": "This session has no report yet.",
    "invalid_job_state": "This report job cannot be resumed in its current state.",
    "job_not_retryable": "This report job failed in a way that resuming cannot fix.",
    "shutting_down": "The app is shutting down. Try again after it restarts.",
}


class ReportError(Exception):
    """A refusal the client can act on. The message is fixed text."""

    def __init__(self, code: ErrorCode) -> None:
        super().__init__(_MESSAGES[code])
        self.code: ErrorCode = code
        self.message = _MESSAGES[code]


# --- the request ---------------------------------------------------------------------------


async def request_report(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    session_id: uuid.UUID,
) -> ReportJob:
    """Creates the session's report job (``pending``) with its frozen evidence."""
    eligibility = await _quality_model_eligibility(sessionmaker, settings, credentials, session_id)
    try:
        async with sessionmaker() as db, db.begin():
            session = await _get_session(db, session_id, lock=True)
            if session.status != "completed":
                raise ReportError("session_not_finished")
            if session.snapshot_schema_version < MIN_SNAPSHOT_SCHEMA_VERSION:
                raise ReportError("report_unsupported_snapshot")
            if await _find_report(db, session_id) is not None:
                raise ReportError("report_exists")
            if await _has_open_job(db, session_id):
                raise ReportError("report_job_exists")
            if _key_missing(settings, credentials, session.provider):
                raise ReportError("provider_key_missing")
            if eligibility == "incompatible":
                raise ReportError("model_capability_missing")

            scenario = load_scenario(session)
            quality_model = _quality_model(session)
            frozen = await canvas_service.freeze(db, session_id, "report_request")
            prompt_versions = report_prompt_versions()
            evidence = await build_evidence(
                db,
                session,
                scenario=scenario,
                report_revision_id=frozen.revision_id,
                quality_model=quality_model,
                workflow_version=WORKFLOW_VERSION,
                prompt_versions=prompt_versions,
            )
            job_id = uuid.uuid4()
            job = ReportJob(
                id=job_id,
                session_id=session_id,
                status="pending",
                strategy="parallel",
                thread_id=f"report:{job_id}",
                attempt=1,
                provider=session.provider,
                quality_model=quality_model,
                workflow_version=WORKFLOW_VERSION,
                prompt_versions=prompt_versions,
                rubric_version=scenario.rubric_version,
                evidence_snapshot=evidence.model_dump(mode="json"),
                evidence_schema_version=evidence.schema_version,
                progress=JobProgress(
                    total=len(scenario.rubric.criteria), done=0, failed=0
                ).model_dump(),
            )
            db.add(job)
            await db.flush()
    except IntegrityError as exc:
        if _is_open_job_violation(exc):
            raise ReportError("report_job_exists") from None
        raise
    logger.info(
        "canvas_revision_frozen",
        session_id=str(session_id),
        revision_id=str(frozen.revision_id),
        revision_no=frozen.revision_no,
        reused=frozen.reused,
    )
    logger.info("report_job_created", session_id=str(session_id), job_id=str(job.id))
    return job


async def _quality_model_eligibility(
    sessionmaker: Sessionmaker,
    settings: Settings,
    credentials: CredentialStore,
    session_id: uuid.UUID,
) -> Eligibility | None:
    """Whether the session's Quality model may write a report (M07 D5, A1): only a
    ``known_incompatible`` structured output refuses. Local records and LiteLLM's
    map, no network. ``None`` when there is nothing to check: in fake mode, or
    without a key, which is refused anyway. The model is never switched (D7)."""
    async with sessionmaker() as db:
        session = await _get_session(db, session_id)
    if settings.llm_adapter == "fake" or _key_missing(settings, credentials, session.provider):
        return None
    capabilities = await asyncio.to_thread(
        model_capabilities, settings, session.provider, _quality_model(session)
    )
    if capabilities is None:
        return None
    return check_eligibility(capabilities, required_for_profile("quality")).verdict


def _key_missing(settings: Settings, credentials: CredentialStore, provider: str) -> bool:
    return settings.llm_adapter != "fake" and credentials.key(provider) is None


def _quality_model(session: InterviewSession) -> str:
    try:
        return parse_model_config(session.model_config)[0].model_for("quality")
    except ValidationError:
        raise StoredDataError("interview_sessions.model_config failed validation") from None


async def _get_session(
    db: AsyncSession, session_id: uuid.UUID, *, lock: bool = False
) -> InterviewSession:
    query = select(InterviewSession).where(InterviewSession.id == session_id)
    if lock:
        query = query.with_for_update()
    session = (await db.execute(query)).scalar_one_or_none()
    if session is None:
        raise ReportError("session_not_found")
    return session


async def _has_open_job(db: AsyncSession, session_id: uuid.UUID) -> bool:
    found = await db.execute(
        select(ReportJob.id).where(
            ReportJob.session_id == session_id, ReportJob.status.in_(OPEN_STATUSES)
        )
    )
    return found.first() is not None


async def _find_report(db: AsyncSession, session_id: uuid.UUID) -> FeedbackReport | None:
    query = select(FeedbackReport).where(FeedbackReport.session_id == session_id)
    return (await db.execute(query)).scalar_one_or_none()


def _is_open_job_violation(exc: IntegrityError) -> bool:
    """asyncpg's exception (the DBAPI error's cause) names the violated index."""
    cause = getattr(exc.orig, "__cause__", None)
    return getattr(cause, "constraint_name", None) == ONE_OPEN_JOB_INDEX


# --- the job's states (D7, D14; REA-64) -------------------------------------------------------

# The states a user resume starts from (D7).
RESUMABLE_STATUSES = ("failed", "interrupted")
# The states that need a task of this process (D14): none survives a restart.
LIVE_STATUSES = ("pending", "running")


async def interrupt_jobs(
    sessionmaker: Sessionmaker, job_ids: Iterable[uuid.UUID] | None = None
) -> list[uuid.UUID]:
    """``pending | running -> interrupted``. Without ``job_ids``: every such job, the
    startup sweep (D14). Returns the jobs it changed."""
    query = (
        update(ReportJob)
        .where(ReportJob.status.in_(LIVE_STATUSES))
        .values(status="interrupted", interrupted_at=func.now())
        .returning(ReportJob.id)
    )
    if job_ids is not None:
        query = query.where(ReportJob.id.in_(list(job_ids)))
    async with sessionmaker() as db, db.begin():
        return list((await db.execute(query)).scalars())


# LangGraph's checkpoint tables (``setup_checkpointer``), read only to find threads
# that still have rows. Every one of them is keyed by ``thread_id``.
_CHECKPOINT_TABLES = tuple(
    table(name, column("thread_id"))
    for name in ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
)


async def threads_to_delete(sessionmaker: Sessionmaker) -> list[str]:
    """The checkpoint threads that still have rows but that no resume can use (REA-146).

    Those of ``completed`` jobs, whose report is stored, and of ``failed`` jobs whose
    code is not resumable (``job_not_retryable``). A thread is normally deleted when
    its job completes; this finds what a failed delete, a shutdown during the delete
    or an earlier version left behind. Threads of ``interrupted`` and resumable
    ``failed`` jobs stay: a resume continues from them.
    """
    has_rows = or_(
        *(
            exists().where(checkpoints.c.thread_id == ReportJob.thread_id)
            for checkpoints in _CHECKPOINT_TABLES
        )
    )
    query = select(ReportJob.thread_id, ReportJob.status, ReportJob.error_code).where(
        ReportJob.status.in_(("completed", "failed")), has_rows
    )
    async with sessionmaker() as db:
        rows = (await db.execute(query)).all()
    return [
        thread_id
        for thread_id, status, code in rows
        if status == "completed" or not failure_resumable(code)
    ]


async def mark_running(sessionmaker: Sessionmaker, job_id: uuid.UUID) -> bool:
    """``pending -> running`` before the first call of a new job. False if the job
    is no longer ``pending``."""
    async with sessionmaker() as db, db.begin():
        changed = await db.execute(
            update(ReportJob)
            .where(ReportJob.id == job_id, ReportJob.status == "pending")
            .values(status="running", started_at=func.now())
            .returning(ReportJob.id)
        )
        return changed.first() is not None


async def mark_failed(sessionmaker: Sessionmaker, job_id: uuid.UUID, code: str) -> bool:
    """``running -> failed`` with ``code`` and its fixed message. False if the job is
    no longer ``running`` (a shutdown interrupted it meanwhile)."""
    async with sessionmaker() as db, db.begin():
        changed = await db.execute(
            update(ReportJob)
            .where(ReportJob.id == job_id, ReportJob.status == "running")
            .values(
                status="failed",
                error_code=code,
                error_message=failure_message(code),
                finished_at=func.now(),
            )
            .returning(ReportJob.id)
        )
        return changed.first() is not None


async def resume_job(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    job_id: uuid.UUID,
) -> ReportJob:
    """``failed | interrupted -> running`` for a user resume (D7, D8, A8, A22).

    The checks read the job; the compare-and-set decides. Of two resumes at once,
    the second waits for the first's row lock, then finds ``running``: 409.
    """
    async with sessionmaker() as db, db.begin():
        job = await db.get(ReportJob, job_id)
        if job is None:
            raise ReportError("report_job_not_found")
        if job.status not in RESUMABLE_STATUSES:
            raise ReportError("invalid_job_state")
        if job.status == "failed" and not failure_resumable(job.error_code):
            raise ReportError("job_not_retryable")
        if _key_missing(settings, credentials, job.provider):
            raise ReportError("provider_key_missing")
        changed = await db.execute(
            update(ReportJob)
            .where(ReportJob.id == job_id, ReportJob.status.in_(RESUMABLE_STATUSES))
            .values(
                status="running",
                attempt=ReportJob.attempt + 1,
                started_at=func.now(),
                finished_at=None,
                error_code=None,
                error_message=None,
            )
            .returning(ReportJob.id)
        )
        if changed.first() is None:
            raise ReportError("invalid_job_state")
        resumed = await db.get(ReportJob, job_id, populate_existing=True)
    if resumed is None:  # the update above found it
        raise ReportError("report_job_not_found")
    return resumed


async def session_model_config(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> ModelConfig:
    """The session's frozen models, for a job's gateway (the same provider and models)."""
    async with sessionmaker() as db:
        session = await _get_session(db, session_id)
    try:
        return parse_model_config(session.model_config)[0]
    except ValidationError:
        raise StoredDataError("interview_sessions.model_config failed validation") from None


# --- reads ---------------------------------------------------------------------------------


async def get_job(sessionmaker: Sessionmaker, job_id: uuid.UUID) -> ReportJob:
    async with sessionmaker() as db:
        job = await db.get(ReportJob, job_id)
    if job is None:
        raise ReportError("report_job_not_found")
    return job


async def get_job_and_report_id(
    sessionmaker: Sessionmaker, job_id: uuid.UUID
) -> tuple[ReportJob, uuid.UUID | None]:
    """The job and, once it is completed, its report's id: a progress snapshot (D9)."""
    async with sessionmaker() as db:
        job = await db.get(ReportJob, job_id)
        if job is None:
            raise ReportError("report_job_not_found")
        report_id = (
            await db.execute(select(FeedbackReport.id).where(FeedbackReport.job_id == job_id))
        ).scalar_one_or_none()
    if job.status == "completed" and report_id is None:
        raise StoredDataError("a completed report job has no report")
    return job, report_id


async def get_session_job(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> ReportJob:
    """The session's job (A22): how a client that only knows the session finds it.

    A session has at most one: a new one needs the old one to be completed, and
    then the report exists. Newest first all the same.
    """
    async with sessionmaker() as db:
        await _get_session(db, session_id)
        job = (
            await db.execute(
                select(ReportJob)
                .where(ReportJob.session_id == session_id)
                .order_by(ReportJob.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    if job is None:
        raise ReportError("report_job_not_found")
    return job


async def get_report(
    sessionmaker: Sessionmaker, session_id: uuid.UUID
) -> tuple[FeedbackReport, list[CriterionResultRow]]:
    """The session's report and its criterion results."""
    async with sessionmaker() as db:
        await _get_session(db, session_id)
        report = await _find_report(db, session_id)
        if report is None:
            raise ReportError("report_not_found")
        criteria = (
            await db.execute(
                select(CriterionResultRow)
                .where(CriterionResultRow.report_id == report.id)
                .order_by(CriterionResultRow.criterion_id)
            )
        ).scalars()
        return report, list(criteria)


async def list_reports(
    sessionmaker: Sessionmaker, scenario_id: str
) -> list[tuple[FeedbackReport, InterviewSession]]:
    """The reports of a scenario's sessions, newest first (D8). SQL only: history is
    shown to the user and never given to a model (D15)."""
    async with sessionmaker() as db:
        rows = await db.execute(
            select(FeedbackReport, InterviewSession)
            .join(InterviewSession, InterviewSession.id == FeedbackReport.session_id)
            .where(InterviewSession.scenario_id == scenario_id)
            .order_by(FeedbackReport.created_at.desc(), FeedbackReport.id.desc())
        )
        return [(report, session) for report, session in rows]


async def latest_job_statuses(
    sessionmaker: Sessionmaker, session_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, JobStatus]:
    """The status of each session's newest report job, for the session history list
    (REA-88). A session without a job is absent. SQL only, never given to a model (D15)."""
    if not session_ids:
        return {}
    async with sessionmaker() as db:
        rows = await db.execute(
            select(ReportJob.session_id, ReportJob.status)
            .where(ReportJob.session_id.in_(session_ids))
            .ext(distinct_on(ReportJob.session_id))
            .order_by(ReportJob.session_id, ReportJob.created_at.desc(), ReportJob.id.desc())
        )
        return {session_id: cast(JobStatus, status) for session_id, status in rows}
