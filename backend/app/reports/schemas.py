"""What a model returns for a report (M06 D3, D10; REA-21).

Both models are structured-output contracts: ``llm.structured.strict_json_schema``
turns them into the provider's JSON schema, so no field has a default. An
optional value is required and nullable. ``docs/development/modules/reports.md``
explains the statuses.

The models check what one answer can show on its own. Whether a criterion ID is
in the rubric, an alias belongs to the job, or a node exists in a revision needs
the job's data: the report workflow checks that (M06 A8, T04), so aliases and
IDs are plain text here.
"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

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
