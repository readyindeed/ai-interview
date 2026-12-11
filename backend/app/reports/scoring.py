"""Deterministic score aggregation (M06 D4; REA-21).

The model scores single criteria; this module computes everything else, in
integers and ``Decimal``, never floats.

* ``scored`` counts with its score and ``not_addressed`` counts as 0.
* ``insufficient_evidence`` is left out completely: it neither helps nor hurts.
* If less than half of the weight counted, there is no score.

``docs/development/modules/reports.md`` explains the rules with an example.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from app.content.schemas import (
    INTERVIEW_PHASES,
    MAX_SCORE,
    InterviewPhase,
    Rubric,
    RubricCriterion,
)
from app.reports.schemas import CriterionResult, PhaseScore, StoredScores

MIN_EVALUATED_WEIGHT_RATIO = Decimal("0.5")
_SCORE_STEP = Decimal("0.01")
_RATIO_STEP = Decimal("0.0001")

NoScoreReason = Literal["insufficient_evidence", "no_criteria"]


@dataclass(frozen=True)
class Score:
    """A phase score or the overall score. ``score`` is 0-100, or ``None`` with a ``reason``.

    ``evaluated_weight_ratio`` is rounded for storage; the threshold is applied
    to the exact value. It is ``None`` when the rubric does not score the phase.
    """

    score: Decimal | None
    reason: NoScoreReason | None
    evaluated_weight_ratio: Decimal | None


@dataclass(frozen=True)
class ReportScores:
    overall: Score
    phases: dict[InterviewPhase, Score]  # all six phases, in interview order


def aggregate(rubric: Rubric, results: Sequence[CriterionResult]) -> ReportScores:
    """Phase scores and the overall score. ``results`` holds exactly one result
    per criterion of ``rubric``, in any order; anything else is a ``ValueError``."""
    by_id = _results_by_id(rubric, results)
    return ReportScores(
        # All criteria at once: not an average of the phase scores.
        overall=_score(rubric.criteria, by_id),
        phases={
            phase: _score([c for c in rubric.criteria if c.phase == phase], by_id)
            for phase in INTERVIEW_PHASES
        },
    )


def stored_scores(scores: ReportScores) -> StoredScores:
    """The same scores in their stored form."""
    return StoredScores(
        overall=_stored(scores.overall),
        phases={phase: _stored(score) for phase, score in scores.phases.items()},
    )


def _stored(score: Score) -> PhaseScore:
    return PhaseScore(
        score=score.score,
        reason=score.reason,
        evaluated_weight_ratio=score.evaluated_weight_ratio,
    )


def _results_by_id(
    rubric: Rubric, results: Sequence[CriterionResult]
) -> dict[str, CriterionResult]:
    by_id: dict[str, CriterionResult] = {}
    for result in results:
        if result.criterion_id in by_id:
            raise ValueError(f"duplicate criterion ids: {result.criterion_id}")
        by_id[result.criterion_id] = result
    expected = {c.id for c in rubric.criteria}
    if unknown := sorted(set(by_id) - expected):
        raise ValueError(f"unknown criterion ids: {', '.join(unknown)}")
    if missing := sorted(expected - set(by_id)):
        raise ValueError(f"missing criterion ids: {', '.join(missing)}")
    return by_id


def _score(criteria: Iterable[RubricCriterion], by_id: dict[str, CriterionResult]) -> Score:
    total_weight = counted_weight = earned = 0
    for criterion in criteria:
        result = by_id[criterion.id]
        total_weight += criterion.weight
        if result.status == "insufficient_evidence":
            continue
        counted_weight += criterion.weight
        if result.status == "scored":
            # The schema guarantees a score here; the check is for mypy.
            if result.score is None:
                raise ValueError("scored result without a score")
            earned += criterion.weight * result.score

    if total_weight == 0:
        return Score(None, "no_criteria", None)
    exact_ratio = Decimal(counted_weight) / total_weight
    ratio = _round(exact_ratio, _RATIO_STEP)
    if exact_ratio < MIN_EVALUATED_WEIGHT_RATIO:
        return Score(None, "insufficient_evidence", ratio)
    best_possible = counted_weight * MAX_SCORE
    return Score(_round(Decimal(100 * earned) / best_possible, _SCORE_STEP), None, ratio)


def _round(value: Decimal, step: Decimal) -> Decimal:
    return value.quantize(step, rounding=ROUND_HALF_UP)
