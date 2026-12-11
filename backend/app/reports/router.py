"""Report routes (M06 D8, A22; REA-37).

* ``POST /sessions/{id}/report-jobs`` requests a report: 202 with the job.
* ``GET /report-jobs/{job_id}`` and ``GET /sessions/{id}/report-job`` return the
  job; the second is for a client that only knows the session, after a reload.
* ``GET /sessions/{id}/report`` returns the finished report, its evidence resolved
  to stored rows (``app.reports.read``, REA-73).
* ``POST /report-jobs/{job_id}/resume`` resumes a failed or interrupted job (REA-64).
* ``GET /reports?scenario_id=`` lists a scenario's reports, newest first (REA-73).
* ``GET /report-jobs/{job_id}/events`` streams the job's progress as SSE (D9, REA-73):
  see ``app.reports.stream``. It is read-only, so it needs no CSRF header, and
  closing it never touches the job.

A request or a resume returns 202 once its transaction has committed; the job then
runs in its own task (``app.reports.runner``), never tied to this request.

The request body is empty on purpose: the server alone decides what the evidence
is. The job's evidence snapshot is never returned. POST is an unsafe method, so
``OriginMiddleware`` applies the M00 D7 checks first.
"""

import uuid
from collections.abc import AsyncIterable
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.errors import ErrorBody, error_response
from app.interview.service import StoredDataError
from app.observability.llm_calls import UsageTotals, report_job_usage_totals
from app.reports import service
from app.reports.errors import failure_message, failure_resumable
from app.reports.events import JobErrorData, JobStatusData
from app.reports.models import ReportJob
from app.reports.read import read_report
from app.reports.runner import ReportRunner
from app.reports.schemas import JobProgress
from app.reports.service import ErrorCode, ReportError
from app.reports.stream import JobSnapshot, job_stream

router = APIRouter(tags=["reports"])

_STATUS: dict[ErrorCode, int] = {
    "session_not_found": 404,
    "report_job_not_found": 404,
    "report_not_found": 404,
    "provider_key_missing": 422,
    "model_capability_missing": 422,
    "shutting_down": 503,
    # Everything else is 409.
}

_ERRORS: dict[int | str, dict[str, object]] = {
    status: {"model": ErrorBody} for status in (404, 409, 422, 503)
}


class RequestReportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResumeJobBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _job_error(row: ReportJob) -> JobErrorData | None:
    """A failed job's error, and whether Resume can help (A8, A22). The message is the
    stored fixed text, or the code's fixed text if none was stored."""
    if row.error_code is None:
        return None
    return JobErrorData(
        code=row.error_code,
        message=row.error_message or failure_message(row.error_code),
        retryable=failure_resumable(row.error_code),
    )


class JobOut(BaseModel):
    id: uuid.UUID
    session_id: uuid.UUID
    status: str
    strategy: str
    attempt: int
    provider: str
    quality_model: str
    workflow_version: str
    prompt_versions: dict[str, str]
    rubric_version: int
    progress: JobProgress
    error: JobErrorData | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    interrupted_at: datetime | None
    usage_totals: UsageTotals
    # After a resume, a call made before a crash can have been made, and billed,
    # again: checkpoints do not give exactly-once billing (D14). The UI says so.
    repeat_billing_possible: bool

    @classmethod
    def from_row(cls, row: ReportJob, totals: UsageTotals) -> JobOut:
        try:
            return cls(
                id=row.id,
                session_id=row.session_id,
                status=row.status,
                strategy=row.strategy,
                attempt=row.attempt,
                provider=row.provider,
                quality_model=row.quality_model,
                workflow_version=row.workflow_version,
                prompt_versions=row.prompt_versions,
                rubric_version=row.rubric_version,
                progress=JobProgress.model_validate(row.progress),
                error=_job_error(row),
                created_at=row.created_at,
                started_at=row.started_at,
                finished_at=row.finished_at,
                interrupted_at=row.interrupted_at,
                usage_totals=totals,
                repeat_billing_possible=row.attempt > 1,
            )
        except ValidationError:
            raise StoredDataError("report_jobs failed validation") from None


async def _job(request: Request, row: ReportJob, status_code: int = 200) -> JSONResponse:
    totals = await report_job_usage_totals(request.app.state.sessionmaker, row.id)
    job = JobOut.from_row(row, totals)
    return JSONResponse({"job": job.model_dump(mode="json")}, status_code=status_code)


@router.post("/sessions/{session_id}/report-jobs", status_code=202, responses=_ERRORS)
async def request_report(
    session_id: uuid.UUID, body: RequestReportBody, request: Request
) -> JSONResponse:
    state = request.app.state
    runner: ReportRunner = state.report_runner
    runner.ensure_accepting()
    row = await service.request_report(
        state.sessionmaker,
        settings=state.settings,
        credentials=state.credentials,
        session_id=session_id,
    )
    runner.start(row, resumed=False)
    return await _job(request, row, status_code=202)


@router.post("/report-jobs/{job_id}/resume", status_code=202, responses=_ERRORS)
async def resume_job(job_id: uuid.UUID, body: ResumeJobBody, request: Request) -> JSONResponse:
    state = request.app.state
    runner: ReportRunner = state.report_runner
    runner.ensure_accepting()
    row = await service.resume_job(
        state.sessionmaker,
        settings=state.settings,
        credentials=state.credentials,
        job_id=job_id,
    )
    runner.start(row, resumed=True)
    return await _job(request, row, status_code=202)


@router.get("/report-jobs/{job_id}", responses=_ERRORS)
async def get_job(job_id: uuid.UUID, request: Request) -> JSONResponse:
    return await _job(request, await service.get_job(request.app.state.sessionmaker, job_id))


async def _snapshot(
    sessionmaker: async_sessionmaker[AsyncSession], job_id: uuid.UUID
) -> JobSnapshot:
    row, report_id = await service.get_job_and_report_id(sessionmaker, job_id)
    try:
        status = JobStatusData.model_validate(
            {
                "status": row.status,
                "progress": row.progress,
                "attempt": row.attempt,
                "error": _job_error(row),
                "repeat_billing_possible": row.attempt > 1,
            }
        )
    except ValidationError:
        raise StoredDataError("report_jobs failed validation") from None
    if status.status == "failed" and status.error is None:
        raise StoredDataError("a failed report job has no error code")
    return JobSnapshot(status=status, report_id=report_id)


async def _existing_job(job_id: uuid.UUID, request: Request) -> uuid.UUID:
    """Refuses an unknown job (404) or one whose stored data is broken (500) as
    JSON, before the stream starts: once it runs, the 200 is already sent."""
    await _snapshot(request.app.state.sessionmaker, job_id)
    return job_id


@router.get("/report-jobs/{job_id}/events", response_class=EventSourceResponse, responses=_ERRORS)
async def job_events(
    job_id: Annotated[uuid.UUID, Depends(_existing_job)], request: Request
) -> AsyncIterable[ServerSentEvent]:
    sessionmaker = request.app.state.sessionmaker

    async def load() -> JobSnapshot:
        return await _snapshot(sessionmaker, job_id)

    async for event in job_stream(request.app.state.report_events, job_id, load):
        # As the turn routes: SSE ``event`` = type, ``id`` = seq, data = the envelope.
        yield ServerSentEvent(raw_data=event.model_dump_json(), event=event.type, id=str(event.seq))


@router.get("/sessions/{session_id}/report-job", responses=_ERRORS)
async def get_session_job(session_id: uuid.UUID, request: Request) -> JSONResponse:
    row = await service.get_session_job(request.app.state.sessionmaker, session_id)
    return await _job(request, row)


@router.get("/sessions/{session_id}/report", responses=_ERRORS)
async def get_report(session_id: uuid.UUID, request: Request) -> JSONResponse:
    out = await read_report(request.app.state.sessionmaker, session_id)
    return JSONResponse({"report": out.model_dump(mode="json")})


class ReportListItem(BaseModel):
    report_id: uuid.UUID
    session_id: uuid.UUID
    scenario_id: str
    created_at: datetime
    overall_score: Decimal | None


@router.get("/reports")
async def list_reports(
    request: Request, scenario_id: Annotated[str, Query(min_length=1)]
) -> list[ReportListItem]:
    rows = await service.list_reports(request.app.state.sessionmaker, scenario_id)
    return [
        ReportListItem(
            report_id=report.id,
            session_id=report.session_id,
            scenario_id=session.scenario_id,
            created_at=report.created_at,
            overall_score=report.overall_score,
        )
        for report, session in rows
    ]


async def _report_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, ReportError):  # registered only for this type
        raise exc
    return error_response(_STATUS.get(exc.code, 409), exc.code, exc.message)


def install_error_handler(app: FastAPI) -> None:
    app.add_exception_handler(ReportError, _report_error_handler)
