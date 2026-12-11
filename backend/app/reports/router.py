"""Report routes (M06 D8, A22; REA-37).

* ``POST /sessions/{id}/report-jobs`` requests a report: 202 with the job.
* ``GET /report-jobs/{job_id}`` and ``GET /sessions/{id}/report-job`` return the
  job; the second is for a client that only knows the session, after a reload.
* ``GET /sessions/{id}/report`` returns the finished report.
* ``POST /report-jobs/{job_id}/resume`` resumes a failed or interrupted job (REA-64).

A request or a resume returns 202 once its transaction has committed; the job then
runs in its own task (``app.reports.runner``), never tied to this request.

The request body is empty on purpose: the server alone decides what the evidence
is. The job's evidence snapshot is never returned. POST is an unsafe method, so
``OriginMiddleware`` applies the M00 D7 checks first.
"""

import uuid
from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from app.api.errors import ErrorBody, error_response
from app.interview.service import StoredDataError
from app.observability.llm_calls import UsageTotals, report_job_usage_totals
from app.reports import service
from app.reports.models import CriterionResultRow, FeedbackReport, ReportJob
from app.reports.runner import ReportRunner
from app.reports.schemas import (
    CriterionStatus,
    EvidenceRefs,
    JobProgress,
    PhaseScores,
    ReportCoverage,
    SynthesisOutput,
)
from app.reports.service import ErrorCode, ReportError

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


class JobError(BaseModel):
    code: str
    message: str | None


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
    error: JobError | None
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
                error=None
                if row.error_code is None
                else JobError(code=row.error_code, message=row.error_message),
                created_at=row.created_at,
                started_at=row.started_at,
                finished_at=row.finished_at,
                interrupted_at=row.interrupted_at,
                usage_totals=totals,
                repeat_billing_possible=row.attempt > 1,
            )
        except ValidationError:
            raise StoredDataError("report_jobs failed validation") from None


class CriterionOut(BaseModel):
    criterion_id: str
    phase: str
    status: CriterionStatus
    score: int | None
    weight: int
    rationale: str
    evidence_refs: EvidenceRefs


class ReportOut(BaseModel):
    """The stored report. T07 adds the resolved quotations."""

    id: uuid.UUID
    job_id: uuid.UUID
    session_id: uuid.UUID
    # Decimals are JSON strings, so no digit is lost to a float.
    overall_score: Decimal | None
    overall_reason: str | None
    evaluated_weight_ratio: Decimal
    phase_scores: PhaseScores
    criteria: list[CriterionOut]
    synthesis: SynthesisOutput
    coverage: ReportCoverage
    app_version: str
    created_at: datetime

    @classmethod
    def from_rows(cls, report: FeedbackReport, criteria: list[CriterionResultRow]) -> ReportOut:
        try:
            return cls.model_validate(
                {
                    "id": report.id,
                    "job_id": report.job_id,
                    "session_id": report.session_id,
                    "overall_score": report.overall_score,
                    "overall_reason": report.overall_reason,
                    "evaluated_weight_ratio": report.evaluated_weight_ratio,
                    "phase_scores": report.phase_scores,
                    "criteria": [
                        {
                            "criterion_id": c.criterion_id,
                            "phase": c.phase,
                            "status": c.status,
                            "score": c.score,
                            "weight": c.weight,
                            "rationale": c.rationale,
                            "evidence_refs": c.evidence_refs,
                        }
                        for c in criteria
                    ],
                    "synthesis": report.synthesis,
                    "coverage": report.coverage,
                    "app_version": report.app_version,
                    "created_at": report.created_at,
                }
            )
        except ValidationError:
            raise StoredDataError("feedback_reports failed validation") from None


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


@router.get("/sessions/{session_id}/report-job", responses=_ERRORS)
async def get_session_job(session_id: uuid.UUID, request: Request) -> JSONResponse:
    row = await service.get_session_job(request.app.state.sessionmaker, session_id)
    return await _job(request, row)


@router.get("/sessions/{session_id}/report", responses=_ERRORS)
async def get_report(session_id: uuid.UUID, request: Request) -> JSONResponse:
    report, criteria = await service.get_report(request.app.state.sessionmaker, session_id)
    out = ReportOut.from_rows(report, criteria)
    return JSONResponse({"report": out.model_dump(mode="json")})


async def _report_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, ReportError):  # registered only for this type
        raise exc
    return error_response(_STATUS.get(exc.code, 409), exc.code, exc.message)


def install_error_handler(app: FastAPI) -> None:
    app.add_exception_handler(ReportError, _report_error_handler)
