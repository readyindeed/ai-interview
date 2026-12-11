"""Writing a job's results (M06 D4, D6, D7; REA-58).

``save_report`` is the only writer of report rows.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.interview.service import app_version
from app.observability.models import LlmCall
from app.reports.errors import ReportRunError
from app.reports.evidence import ReportInput
from app.reports.models import CriterionResultRow, FeedbackReport, ReportJob
from app.reports.schemas import (
    REPORT_SCHEMA_VERSION,
    CriterionEvaluation,
    JobProgress,
    ReportCoverage,
    StoredScores,
    SynthesisOutput,
)

type Sessionmaker = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class FinishedReport:
    """Everything a report consists of. ``evaluations`` are in rubric order."""

    given: ReportInput
    evaluations: tuple[CriterionEvaluation, ...]
    scores: StoredScores
    synthesis: SynthesisOutput


async def save_report(
    sessionmaker: Sessionmaker, job_id: uuid.UUID, report: FinishedReport
) -> uuid.UUID:
    """Writes the report and its criterion results and completes the job, in one
    transaction. Returns the report's id.

    The job must be ``running``. If it already has its report (the process died after
    this commit and before the checkpoint), that one's id is returned and nothing is
    written. Any other state is ``invalid_job_state``, and nothing is written either.
    """
    async with sessionmaker() as db, db.begin():
        # Compare-and-set (D7). It also locks the job's row until the commit.
        completed = await db.execute(
            update(ReportJob)
            .where(ReportJob.id == job_id, ReportJob.status == "running")
            .values(
                status="completed",
                finished_at=func.now(),
                error_code=None,
                error_message=None,
            )
            .returning(ReportJob.session_id)
        )
        session_id = completed.scalar_one_or_none()
        if session_id is None:
            existing = await db.execute(
                select(FeedbackReport.id).where(FeedbackReport.job_id == job_id)
            )
            if (report_id := existing.scalar_one_or_none()) is not None:
                return report_id
            raise ReportRunError("invalid_job_state")

        report_id = uuid.uuid4()
        overall = report.scores.overall
        evidence = report.given.evidence
        db.add(
            FeedbackReport(
                id=report_id,
                job_id=job_id,
                session_id=session_id,
                overall_score=overall.score,
                overall_reason=overall.reason,
                evaluated_weight_ratio=overall.evaluated_weight_ratio,
                phase_scores=report.scores.model_dump(mode="json")["phases"],
                synthesis=report.synthesis.model_dump(mode="json"),
                coverage=ReportCoverage(
                    coverage=evidence.coverage, phase_transitions=evidence.phase_transitions
                ).model_dump(mode="json"),
                schema_version=REPORT_SCHEMA_VERSION,
                app_version=app_version(),
            )
        )
        await db.flush()  # the results refer to it
        recorded = await _recorded_calls(db, report.evaluations)
        criteria = {c.id: c for c in report.given.scenario.rubric.criteria}
        for evaluation in report.evaluations:
            result = evaluation.result
            criterion = criteria[result.criterion_id]
            db.add(
                CriterionResultRow(
                    report_id=report_id,
                    criterion_id=result.criterion_id,
                    phase=criterion.phase,
                    status=result.status,
                    score=result.score,
                    weight=criterion.weight,
                    rationale=result.rationale,
                    evidence_refs=[ref.model_dump(mode="json") for ref in result.evidence_refs],
                    llm_call_id=(
                        evaluation.llm_call_id if evaluation.llm_call_id in recorded else None
                    ),
                )
            )
    return report_id


async def _recorded_calls(
    db: AsyncSession, evaluations: tuple[CriterionEvaluation, ...]
) -> set[uuid.UUID]:
    """The calls that have a row. The gateway's recorder is best effort, and a missing
    row must not cost the report (``llm_call_id`` is a foreign key)."""
    wanted = {e.llm_call_id for e in evaluations}
    found = await db.execute(select(LlmCall.id).where(LlmCall.id.in_(wanted)))
    return set(found.scalars())


async def save_progress(
    sessionmaker: Sessionmaker, job_id: uuid.UUID, progress: JobProgress
) -> None:
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(ReportJob)
            .where(ReportJob.id == job_id)
            .values(progress=progress.model_dump(mode="json"))
        )
