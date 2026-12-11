"""The JSON contracts of a report (M06 D3, D5, D6, D10; REA-21, REA-37).

**What a model returns.** ``CriterionResult``, ``SinglePassOutput`` and
``SynthesisOutput`` are structured-output contracts:
``llm.structured.strict_json_schema`` turns them into the provider's JSON schema,
so no field has a default. An optional value is required and nullable.
``docs/development/modules/reports.md`` explains the statuses.

They check what one answer can show on its own. Whether a criterion ID is
in the rubric, an alias belongs to the job, or a node exists in a revision needs
the job's data: the report workflow checks that (M06 A8, T04), so aliases and
IDs are plain text here.

**What is stored.** The models at the end validate the JSONB columns of the report
tables on write and read.
"""

import uuid
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    StringConstraints,
    model_validator,
)

from app.content.schemas import ContentHash, InterviewPhase
from app.interview.domain.decision import CoverageStatus, ExitReason
from app.interview.domain.phases import Phase
from app.interview.domain.state import CompletionKind

MAX_RATIONALE_CHARS = 600
MAX_EVIDENCE_REFS = 8
MAX_SYNTHESIS_ITEMS = 5
MAX_SYNTHESIS_TEXT_CHARS = 400

CriterionStatus = Literal["scored", "not_addressed", "insufficient_evidence"]
_Text = StringConstraints(strip_whitespace=True, min_length=1)


class _Output(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class MessageRef(_Output):
    """A transcript message, by its alias (``M1``)."""

    kind: Literal["message"]
    alias: Annotated[str, _Text]


class CanvasRevisionRef(_Output):
    """A canvas revision, by its alias (``R2``), and optionally nodes and edges in it."""

    kind: Literal["canvas_revision"]
    alias: Annotated[str, _Text]
    node_ids: Annotated[tuple[str, ...], Field(strict=False)] | None
    edge_ids: Annotated[tuple[str, ...], Field(strict=False)] | None


# A plain union, not a discriminated one: ``strict_json_schema`` inlines ``$defs``,
# which would leave the discriminator's mapping pointing at nothing.
EvidenceRef = MessageRef | CanvasRevisionRef

# strict=False only lets a list read back from JSONB become a tuple; each item stays strict.
EvidenceRefs = Annotated[tuple[EvidenceRef, ...], Field(max_length=MAX_EVIDENCE_REFS, strict=False)]


class CriterionResult(_Output):
    """One criterion's evaluation. The field order is the order the model writes
    in: the rationale first, then the score it leads to."""

    criterion_id: Annotated[str, _Text]
    rationale: Annotated[str, _Text, Field(max_length=MAX_RATIONALE_CHARS)]
    status: CriterionStatus
    score: Annotated[int, Field(ge=0, le=4)] | None
    evidence_refs: EvidenceRefs

    @model_validator(mode="after")
    def _status_matches_score(self) -> Self:
        if self.status != "scored":
            if self.score is not None:
                raise ValueError(f"{self.status} must not have a score")
            return self
        if self.score is None:
            raise ValueError("scored needs a score")
        if not self.evidence_refs:
            raise ValueError("scored needs at least one evidence ref")
        return self


class SinglePassOutput(_Output):
    """The single-pass baseline's answer. That it has one result per criterion is
    checked against the rubric, like the IDs in it."""

    results: Annotated[tuple[CriterionResult, ...], Field(strict=False)]


class SynthesisItem(_Output):
    """One point of feedback. ``evidence_refs`` may be empty: a topic the candidate
    never raised has nothing to cite."""

    text: Annotated[str, _Text, Field(max_length=MAX_SYNTHESIS_TEXT_CHARS)]
    criterion_ids: Annotated[tuple[str, ...], Field(min_length=1, strict=False)]
    evidence_refs: EvidenceRefs


SynthesisItems = Annotated[
    tuple[SynthesisItem, ...], Field(max_length=MAX_SYNTHESIS_ITEMS, strict=False)
]


class SynthesisOutput(_Output):
    """Qualitative feedback. No score field: synthesis cannot change a score."""

    strengths: SynthesisItems
    weaknesses: SynthesisItems
    recommendations: SynthesisItems


# --- stored JSONB (REA-37) -----------------------------------------------------------------

EVIDENCE_SCHEMA_VERSION: Literal["evidence.v1"] = "evidence.v1"
# Of ``feedback_reports`` and its JSONB columns.
REPORT_SCHEMA_VERSION = "report.v1"


class _Stored(BaseModel):
    # Not strict: JSON holds UUIDs and decimals as strings.
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvidenceTurn(_Stored):
    """A completed turn. ``canvas_revision_id`` is the canvas the turn was judged on."""

    turn_id: uuid.UUID
    seq: int
    phase: InterviewPhase
    canvas_revision_id: uuid.UUID | None


class EvidenceMessage(_Stored):
    alias: str
    message_id: uuid.UUID
    turn_id: uuid.UUID
    role: Literal["candidate", "assistant"]
    phase: InterviewPhase
    sha256: ContentHash


class EvidenceRevision(_Stored):
    alias: str
    revision_id: uuid.UUID
    revision_no: int


class EvidenceConstraint(_Stored):
    """A scenario constraint that was introduced, and the turn that did it."""

    constraint_id: str
    turn_id: uuid.UUID
    phase: InterviewPhase


class PhaseExit(_Stored):
    from_phase: InterviewPhase
    to_phase: Phase
    exit_reason: ExitReason
    unmet_item_ids: tuple[str, ...]


type Coverage = dict[InterviewPhase, dict[str, CoverageStatus]]


class EvidenceSnapshot(_Stored):
    """``report_jobs.evidence_snapshot``: what a report is judged on (D5, A22).

    Ids, hashes and recorded facts; never message or canvas text. The aliases of
    ``messages`` and ``canvas_revisions`` are the job's alias map.
    """

    schema_version: Literal["evidence.v1"] = EVIDENCE_SCHEMA_VERSION
    session_id: uuid.UUID
    completion_kind: CompletionKind
    turns: tuple[EvidenceTurn, ...]
    messages: tuple[EvidenceMessage, ...]
    canvas_revisions: tuple[EvidenceRevision, ...]
    # The canvas as it was when the report was requested.
    report_revision_id: uuid.UUID
    coverage: Coverage
    hints_used: dict[InterviewPhase, int]
    constraints: tuple[EvidenceConstraint, ...]
    phase_transitions: tuple[PhaseExit, ...]
    scenario_content_hash: ContentHash
    rubric_version: int
    reference_design_sha256: ContentHash
    provider: str
    quality_model: str
    workflow_version: str
    prompt_versions: dict[str, str]

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if [m.alias for m in self.messages] != [f"M{n}" for n in range(1, len(self.messages) + 1)]:
            raise ValueError("message aliases must be M1..Mn in order")
        if any(r.alias != f"R{r.revision_no}" for r in self.canvas_revisions):
            raise ValueError("a revision alias must be R<revision_no>")
        used = {t.canvas_revision_id for t in self.turns if t.canvas_revision_id is not None}
        if {r.revision_id for r in self.canvas_revisions} != used | {self.report_revision_id}:
            raise ValueError("canvas_revisions must list exactly the revisions in use")
        return self


class JobProgress(_Stored):
    """``report_jobs.progress``: rubric criteria, not the synthesis step."""

    total: Annotated[int, Field(ge=0)]
    done: Annotated[int, Field(ge=0)]
    failed: Annotated[int, Field(ge=0)]


class PhaseScore(_Stored):
    """``scoring.Score`` as stored."""

    score: Decimal | None
    reason: Literal["insufficient_evidence", "no_criteria"] | None
    evaluated_weight_ratio: Decimal | None


class StoredScores(_Stored):
    """``scoring.ReportScores`` as JSON: what the workflow keeps in its state."""

    overall: PhaseScore
    phases: dict[InterviewPhase, PhaseScore]


class CriterionEvaluation(_Stored):
    """A validated criterion result and the ``llm_calls`` row of the call that gave it."""

    result: CriterionResult
    llm_call_id: uuid.UUID


class PhaseScores(RootModel[dict[InterviewPhase, PhaseScore]]):
    """``feedback_reports.phase_scores``."""


class ReportCoverage(_Stored):
    """``feedback_reports.coverage``: which topics came up and how each phase ended.
    Never part of a score."""

    coverage: Coverage
    phase_transitions: tuple[PhaseExit, ...]
