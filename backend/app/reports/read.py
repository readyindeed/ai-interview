"""Reading a finished report, with its evidence resolved (M06 D8, A4; REA-73).

A model cites evidence by alias (``M3``, ``R2``). The read turns every alias into
what it names, from stored rows only:

* a message: ``{message_id, role, content}``, the content read from ``messages``;
* a canvas revision: ``{revision_id, revision_no, node_ids, edge_ids}``.

So a quotation the UI shows is always a stored message. A rationale or a synthesis
text is model output; it is returned as such and never as a quotation.

The aliases resolve through the job's own frozen snapshot, and the rows are read
within the report's session only, so no reference reaches another session. A row
that is missing is stored data gone wrong (``StoredDataError``), never dropped.

The report also carries what produced it (rubric, prompt, workflow and app
versions, provider and Quality model), its job's usage totals (unknown values are
``null``, M01), and the checklist labels that explain its coverage section.

**Phase timing (REA-144).** Each phase exit also carries ``active_ms``, the phase's
active time. It is read from ``phase_transitions``, not from the frozen evidence:
a report exists only for a completed session, whose transition rows never change
afterwards, so the value is the one the session ended with. A row written before
``0010_phase_active_time`` has ``null`` ("unknown"). Timing is shown beside
coverage and is never part of a score or a prompt.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.canvas.repository import CanvasRevisionRow
from app.content.projection import ReportProjection
from app.content.schemas import INTERVIEW_PHASES
from app.interview.models import InterviewSession, Message, PhaseTransition
from app.interview.service import StoredDataError
from app.observability.llm_calls import UsageTotals, report_job_usage_totals
from app.reports import service
from app.reports.evidence import load_evidence, load_scenario
from app.reports.models import CriterionResultRow, FeedbackReport, ReportJob
from app.reports.schemas import (
    CanvasRevisionRef,
    CriterionStatus,
    EvidenceRef,
    EvidenceRefs,
    EvidenceSnapshot,
    MessageRef,
    PhaseExit,
    PhaseScores,
    ReportCoverage,
    SynthesisItem,
    SynthesisOutput,
)
from app.reports.schemas import Coverage as CoverageMap

type Sessionmaker = async_sessionmaker[AsyncSession]


class MessageEvidence(BaseModel):
    kind: Literal["message"] = "message"
    alias: str
    message_id: uuid.UUID
    role: str
    # Read from ``messages``: the only text the UI shows as a quotation.
    content: str


class CanvasEvidence(BaseModel):
    kind: Literal["canvas_revision"] = "canvas_revision"
    alias: str
    revision_id: uuid.UUID
    revision_no: int
    node_ids: list[str] | None
    edge_ids: list[str] | None


type Evidence = MessageEvidence | CanvasEvidence


class CriterionOut(BaseModel):
    criterion_id: str
    title: str
    phase: str
    status: CriterionStatus
    score: int | None
    weight: int
    # Model output: shown as the evaluator's words, never as a quotation.
    rationale: str
    evidence: list[Evidence]


class SynthesisItemOut(BaseModel):
    text: str
    criterion_ids: list[str]
    evidence: list[Evidence]


class SynthesisOut(BaseModel):
    strengths: list[SynthesisItemOut]
    weaknesses: list[SynthesisItemOut]
    recommendations: list[SynthesisItemOut]


class PhaseExitOut(PhaseExit):
    """A stored phase exit and the ended phase's active time (REA-144);
    ``null`` when it was not recorded."""

    active_ms: int | None


class CoverageOut(BaseModel):
    """Never part of a score (D5)."""

    coverage: CoverageMap
    phase_transitions: list[PhaseExitOut]
    checklist_labels: dict[str, str]


class VersionsOut(BaseModel):
    rubric_version: int
    prompt_versions: dict[str, str]
    workflow_version: str
    provider: str
    quality_model: str
    app_version: str


class ReportOut(BaseModel):
    id: uuid.UUID
    job_id: uuid.UUID
    session_id: uuid.UUID
    # Decimals are JSON strings, so no digit is lost to a float.
    overall_score: Decimal | None
    overall_reason: str | None
    evaluated_weight_ratio: Decimal
    phase_scores: PhaseScores
    criteria: list[CriterionOut]
    synthesis: SynthesisOut
    coverage: CoverageOut
    versions: VersionsOut
    usage_totals: UsageTotals
    app_version: str
    created_at: datetime


@dataclass(frozen=True)
class _Rows:
    report: FeedbackReport
    criteria: list[CriterionResultRow]
    job: ReportJob
    scenario: ReportProjection
    evidence: EvidenceSnapshot
    messages: dict[uuid.UUID, Message]
    revisions: dict[uuid.UUID, CanvasRevisionRow]
    # ``phase_transitions.active_ms`` by ``from_phase``: phases are linear, so a
    # session leaves each phase at most once.
    active_ms: dict[str, int | None]


async def read_report(sessionmaker: Sessionmaker, session_id: uuid.UUID) -> ReportOut:
    """The session's report. ``ReportError`` 404s as ``get_report``."""
    report, criteria = await service.get_report(sessionmaker, session_id)
    async with sessionmaker() as db:
        rows = await _load(db, session_id, report, criteria)
    totals = await report_job_usage_totals(sessionmaker, report.job_id)
    try:
        return _build(rows, totals)
    except ValidationError:
        raise StoredDataError("feedback_reports failed validation") from None


async def _load(
    db: AsyncSession,
    session_id: uuid.UUID,
    report: FeedbackReport,
    criteria: list[CriterionResultRow],
) -> _Rows:
    job = await db.get(ReportJob, report.job_id)
    session = await db.get(InterviewSession, session_id)
    if job is None or session is None or job.session_id != session_id:
        raise StoredDataError("a report's job or session is missing")
    evidence = load_evidence(job)
    message_ids = [m.message_id for m in evidence.messages]
    revision_ids = [r.revision_id for r in evidence.canvas_revisions]
    messages = (
        await db.execute(
            select(Message).where(Message.session_id == session_id, Message.id.in_(message_ids))
        )
    ).scalars()
    revisions = (
        await db.execute(
            select(CanvasRevisionRow).where(
                CanvasRevisionRow.session_id == session_id,
                CanvasRevisionRow.id.in_(revision_ids),
            )
        )
    ).scalars()
    timings = await db.execute(
        select(PhaseTransition.from_phase, PhaseTransition.active_ms).where(
            PhaseTransition.session_id == session_id
        )
    )
    return _Rows(
        report=report,
        criteria=criteria,
        job=job,
        scenario=load_scenario(session),
        evidence=evidence,
        messages={m.id: m for m in messages},
        revisions={r.id: r for r in revisions},
        active_ms={from_phase: ms for from_phase, ms in timings},
    )


def _build(rows: _Rows, totals: UsageTotals) -> ReportOut:
    report, job = rows.report, rows.job
    titles = {c.id: c.title for c in rows.scenario.rubric.criteria}
    synthesis = SynthesisOutput.model_validate(report.synthesis)
    stored_coverage = _coverage(report)
    labels = {
        item.id: item.label
        for phase in INTERVIEW_PHASES
        for item in rows.scenario.phases.for_phase(phase).checklist
    }
    return ReportOut(
        id=report.id,
        job_id=report.job_id,
        session_id=report.session_id,
        overall_score=report.overall_score,
        overall_reason=report.overall_reason,
        evaluated_weight_ratio=report.evaluated_weight_ratio,
        phase_scores=PhaseScores.model_validate(report.phase_scores),
        criteria=[_criterion(rows, row, titles) for row in rows.criteria],
        synthesis=SynthesisOut(
            strengths=[_item(rows, i) for i in synthesis.strengths],
            weaknesses=[_item(rows, i) for i in synthesis.weaknesses],
            recommendations=[_item(rows, i) for i in synthesis.recommendations],
        ),
        coverage=CoverageOut(
            coverage=stored_coverage.coverage,
            phase_transitions=[_timed(rows, e) for e in stored_coverage.phase_transitions],
            checklist_labels=labels,
        ),
        versions=VersionsOut(
            rubric_version=job.rubric_version,
            prompt_versions=job.prompt_versions,
            workflow_version=job.workflow_version,
            provider=job.provider,
            quality_model=job.quality_model,
            app_version=report.app_version,
        ),
        usage_totals=totals,
        app_version=report.app_version,
        created_at=report.created_at,
    )


def _timed(rows: _Rows, phase_exit: PhaseExit) -> PhaseExitOut:
    """The exit with its phase's active time. Only a ``NULL`` value is "unknown";
    a stored exit without its ``phase_transitions`` row is stored data gone wrong."""
    if phase_exit.from_phase not in rows.active_ms:
        raise StoredDataError("a report's phase exit has no phase_transitions row")
    return PhaseExitOut(**phase_exit.model_dump(), active_ms=rows.active_ms[phase_exit.from_phase])


def _coverage(report: FeedbackReport) -> ReportCoverage:
    return ReportCoverage.model_validate(report.coverage)


def _criterion(rows: _Rows, row: CriterionResultRow, titles: dict[str, str]) -> CriterionOut:
    refs = _refs(row.evidence_refs)
    return CriterionOut(
        criterion_id=row.criterion_id,
        title=titles.get(row.criterion_id, row.criterion_id),
        phase=row.phase,
        status=row.status,  # type: ignore[arg-type]  # validated by the model
        score=row.score,
        weight=row.weight,
        rationale=row.rationale,
        evidence=[_resolve(rows, ref) for ref in refs],
    )


def _item(rows: _Rows, item: SynthesisItem) -> SynthesisItemOut:
    return SynthesisItemOut(
        text=item.text,
        criterion_ids=list(item.criterion_ids),
        evidence=[_resolve(rows, ref) for ref in item.evidence_refs],
    )


def _refs(stored: object) -> tuple[EvidenceRef, ...]:
    return _StoredRefs.model_validate({"refs": stored}).refs


class _StoredRefs(BaseModel):
    refs: EvidenceRefs


def _resolve(rows: _Rows, ref: EvidenceRef) -> Evidence:
    if isinstance(ref, MessageRef):
        frozen = next((m for m in rows.evidence.messages if m.alias == ref.alias), None)
        message = rows.messages.get(frozen.message_id) if frozen is not None else None
        if frozen is None or message is None:
            raise StoredDataError("a report cites a message that is not stored")
        return MessageEvidence(
            alias=ref.alias, message_id=message.id, role=message.role, content=message.content
        )
    return _resolve_revision(rows, ref)


def _resolve_revision(rows: _Rows, ref: CanvasRevisionRef) -> CanvasEvidence:
    frozen_revision = next(
        (r for r in rows.evidence.canvas_revisions if r.alias == ref.alias), None
    )
    revision = (
        rows.revisions.get(frozen_revision.revision_id) if frozen_revision is not None else None
    )
    if revision is None:
        raise StoredDataError("a report cites a canvas revision that is not stored")
    return CanvasEvidence(
        alias=ref.alias,
        revision_id=revision.id,
        revision_no=revision.revision_no,
        node_ids=None if ref.node_ids is None else list(ref.node_ids),
        edge_ids=None if ref.edge_ids is None else list(ref.edge_ids),
    )
