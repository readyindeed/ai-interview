"""Frozen evidence and evidence references (M06 D5, A5, A22; REA-37).

**Freezing.** ``build_evidence`` runs inside the report request's transaction and
lists what the report will be judged on: ids and hashes, never text. The rows it
points at do not change any more (the session is completed, messages and
revisions are immutable), and the hashes let a later step notice if one did.

Only **completed** turns count: their messages and their canvas revisions. What
the candidate wrote or drew in a failed or cancelled turn was never answered, so
it is not evidence. The canvas at report time always is.

**Aliases.** A model copies ``M3`` reliably and a UUID not at all, so it sees
short aliases: ``M1..Mn`` for the messages in transcript order, ``R<revision_no>``
for canvas revisions. The numbering is deterministic and stored with the job.

**References.** ``validate_ref`` checks a reference a model returned: the alias
must be in this job's snapshot, and for a canvas the nodes and edges must exist
in that revision. A bad reference is an ``EvidenceRefError``; it is never dropped
or repaired. An alias only ever resolves within its own job, so no reference
can reach another session.
"""

import hashlib
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.canvas.evidence import (
    CanvasEvidenceError,
    CanvasEvidenceRef,
    EvidenceErrorCode,
    validate_canvas_evidence,
)
from app.canvas.repository import CanvasRevisionRow
from app.content.projection import ReportProjection
from app.interview.domain.state import DomainState
from app.interview.models import (
    InterviewSession,
    Message,
    PhaseTransition,
    SessionConstraint,
    Turn,
)
from app.interview.service import PRE_M02_PHASE, StoredDataError
from app.reports.models import ReportJob
from app.reports.schemas import EvidenceRef, EvidenceSnapshot, MessageRef

type RefErrorCode = Literal["unknown_alias"] | EvidenceErrorCode


class EvidenceRefError(ValueError):
    """A reference that does not hold. The text is the code only: the alias and
    the ids come from a model and may quote the candidate."""

    def __init__(self, code: RefErrorCode) -> None:
        super().__init__(code)
        self.code: RefErrorCode = code


@dataclass(frozen=True)
class ResolvedMessage:
    message_id: uuid.UUID


@dataclass(frozen=True)
class ResolvedRevision:
    revision_id: uuid.UUID
    revision_no: int


# --- freezing ------------------------------------------------------------------------------


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def build_evidence(
    db: AsyncSession,
    session: InterviewSession,
    *,
    scenario: ReportProjection,
    report_revision_id: uuid.UUID,
    quality_model: str,
    workflow_version: str,
    prompt_versions: dict[str, str],
) -> EvidenceSnapshot:
    """The evidence of a completed ``session``, read inside the caller's transaction."""
    phase = func.coalesce(Turn.phase_at_start, PRE_M02_PHASE)
    completed = (Turn.session_id == session.id, Turn.status == "completed")

    turns = (
        await db.execute(
            select(Turn.id, Turn.seq, phase, Turn.canvas_revision_id)
            .where(*completed)
            .order_by(Turn.seq)
        )
    ).all()
    messages = (
        await db.execute(
            select(Message.id, Message.role, Message.content, Turn.id, phase)
            .join(Turn, Message.turn_id == Turn.id)
            .where(*completed)
            # Within a turn, the candidate before the assistant.
            .order_by(Turn.seq, case((Message.role == "candidate", 0), else_=1))
        )
    ).all()
    revision_ids = {report_revision_id, *(r for *_, r in turns if r is not None)}
    revisions = (
        await db.execute(
            select(CanvasRevisionRow.id, CanvasRevisionRow.revision_no)
            .where(
                CanvasRevisionRow.session_id == session.id,
                CanvasRevisionRow.id.in_(revision_ids),
            )
            .order_by(CanvasRevisionRow.revision_no)
        )
    ).all()
    transitions = (
        await db.execute(
            select(PhaseTransition)
            .where(PhaseTransition.session_id == session.id)
            .order_by(PhaseTransition.created_at, PhaseTransition.id)
        )
    ).scalars()
    constraints = (
        await db.execute(
            select(SessionConstraint)
            .where(SessionConstraint.session_id == session.id)
            .order_by(SessionConstraint.created_at, SessionConstraint.id)
        )
    ).scalars()

    try:
        state = DomainState.model_validate(session.domain_state)
        return EvidenceSnapshot.model_validate(
            {
                "session_id": session.id,
                "completion_kind": session.completion_kind,
                "turns": [
                    {"turn_id": turn, "seq": seq, "phase": turn_phase, "canvas_revision_id": rev}
                    for turn, seq, turn_phase, rev in turns
                ],
                "messages": [
                    {
                        "alias": f"M{number}",
                        "message_id": message,
                        "turn_id": turn,
                        "role": role,
                        "phase": message_phase,
                        "sha256": sha256(content),
                    }
                    for number, (message, role, content, turn, message_phase) in enumerate(
                        messages, start=1
                    )
                ],
                "canvas_revisions": [
                    {"alias": f"R{number}", "revision_id": revision, "revision_no": number}
                    for revision, number in revisions
                ],
                "report_revision_id": report_revision_id,
                "coverage": state.coverage,
                "hints_used": state.hints_used,
                "constraints": [
                    {
                        "constraint_id": c.constraint_id,
                        "turn_id": c.activated_turn_id,
                        "phase": c.phase,
                    }
                    for c in constraints
                ],
                "phase_transitions": [
                    {
                        "from_phase": t.from_phase,
                        "to_phase": t.to_phase,
                        "exit_reason": t.exit_reason,
                        "unmet_item_ids": t.unmet_item_ids,
                    }
                    for t in transitions
                ],
                "scenario_content_hash": session.scenario_content_hash,
                "rubric_version": scenario.rubric_version,
                "reference_design_sha256": sha256(scenario.reference_design_markdown),
                "provider": session.provider,
                "quality_model": quality_model,
                "workflow_version": workflow_version,
                "prompt_versions": prompt_versions,
            }
        )
    except ValidationError:
        raise StoredDataError("the session's report evidence failed validation") from None


def load_evidence(job: ReportJob) -> EvidenceSnapshot:
    """The job's stored snapshot, validated. ``StoredDataError`` if it is not valid."""
    try:
        return EvidenceSnapshot.model_validate(job.evidence_snapshot)
    except ValidationError:
        raise StoredDataError("report_jobs.evidence_snapshot failed validation") from None


# --- references ----------------------------------------------------------------------------


def resolve_alias(job: ReportJob, alias: str) -> ResolvedMessage | ResolvedRevision:
    """What ``alias`` names in this job. ``EvidenceRefError("unknown_alias")`` otherwise."""
    evidence = load_evidence(job)
    for message in evidence.messages:
        if message.alias == alias:
            return ResolvedMessage(message.message_id)
    for revision in evidence.canvas_revisions:
        if revision.alias == alias:
            return ResolvedRevision(revision.revision_id, revision.revision_no)
    raise EvidenceRefError("unknown_alias")


async def validate_ref(
    db: AsyncSession, job: ReportJob, ref: EvidenceRef
) -> ResolvedMessage | ResolvedRevision:
    """Resolves a model's reference, or raises ``EvidenceRefError``."""
    resolved = resolve_alias(job, ref.alias)
    if isinstance(ref, MessageRef):
        if not isinstance(resolved, ResolvedMessage):
            raise EvidenceRefError("unknown_alias")
        return resolved
    if not isinstance(resolved, ResolvedRevision):
        raise EvidenceRefError("unknown_alias")

    values: dict[str, Any] = {
        "kind": "canvas_revision",
        "revision_id": resolved.revision_id,
        "node_ids": ref.node_ids,
        "edge_ids": ref.edge_ids,
    }
    try:
        await validate_canvas_evidence(db, job.session_id, CanvasEvidenceRef.model_validate(values))
    except ValidationError as exc:
        # An id that is not even shaped like one cannot exist in the revision.
        fields = {error["loc"][0] for error in exc.errors()}
        code: RefErrorCode = "unknown_node_id" if "node_ids" in fields else "unknown_edge_id"
        raise EvidenceRefError(code) from None
    except CanvasEvidenceError as exc:
        raise EvidenceRefError(exc.code) from None
    return resolved
