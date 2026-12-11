"""Deterministic score aggregation (M06 D4, REA-21). Expected values are computed by hand."""

import ast
import random
from decimal import Decimal
from pathlib import Path

import pytest

from app.content.schemas import Rubric
from app.reports import scoring
from app.reports.schemas import CriterionResult
from app.reports.scoring import Score, aggregate

ANCHORS = {str(n): f"anchor {n}" for n in range(5)}


def rubric(*criteria: tuple[str, str, int]) -> Rubric:
    return Rubric.model_validate(
        {
            "schema_version": 1,
            "rubric_version": 1,
            "scenario_id": "s",
            "scale": {"min": 0, "max": 4},
            "criteria": [
                {
                    "id": criterion_id,
                    "phase": phase,
                    "kind": "performance",
                    "title": "t",
                    "description": "d",
                    "weight": weight,
                    "anchors": ANCHORS,
                    "evidence_hints": ["h"],
                    "alternatives_note": "n",
                }
                for criterion_id, phase, weight in criteria
            ],
        }
    )


def result(criterion_id: str, score: int | str) -> CriterionResult:
    """An int is a scored result; a string is the status of an unscored one."""
    scored = isinstance(score, int)
    return CriterionResult.model_validate(
        {
            "criterion_id": criterion_id,
            "rationale": "because",
            "status": "scored" if scored else score,
            "score": score if scored else None,
            "evidence_refs": [{"kind": "message", "alias": "M1"}] if scored else [],
        }
    )


# a, b in one phase; c, d alone in theirs. Total weight 8.
RUBRIC = rubric(
    ("a", "high_level_design", 2),
    ("b", "high_level_design", 1),
    ("c", "deep_dive", 1),
    ("d", "tradeoffs_wrapup", 4),
)


def scores(*values: int | str) -> scoring.ReportScores:
    return aggregate(RUBRIC, [result(i, v) for i, v in zip("abcd", values, strict=True)])


def test_all_scored() -> None:
    report = scores(4, 2, 1, 3)
    # (2*4 + 1*2 + 1*1 + 4*3) / (8*4) = 23/32
    assert report.overall == Score(Decimal("71.88"), None, Decimal("1.0000"))  # 71.875, half up
    # (8 + 2) / 12
    assert report.phases["high_level_design"].score == Decimal("83.33")
    assert report.phases["deep_dive"].score == Decimal("25.00")
    assert report.phases["tradeoffs_wrapup"].score == Decimal("75.00")


def test_overall_is_not_the_average_of_the_phase_scores() -> None:
    report = scores(4, 4, 0, 0)
    # 12/32; the average of 100, 0 and 0 would be 33.33.
    assert report.overall.score == Decimal("37.50")


def test_not_addressed_counts_as_zero() -> None:
    report = scores(4, 4, "not_addressed", 4)
    assert report.overall == Score(Decimal("87.50"), None, Decimal("1.0000"))  # 28/32
    assert report.phases["deep_dive"] == Score(Decimal("0.00"), None, Decimal("1.0000"))


def test_insufficient_evidence_is_excluded_from_both_sides() -> None:
    report = scores(4, 4, "insufficient_evidence", 2)
    # (8 + 4 + 8) / (7*4) = 20/28; counted weight 7 of 8
    assert report.overall == Score(Decimal("71.43"), None, Decimal("0.8750"))
    assert report.phases["deep_dive"] == Score(None, "insufficient_evidence", Decimal("0.0000"))


def test_the_two_unscored_statuses_give_different_results() -> None:
    assert scores(4, 4, "not_addressed", 4).overall.score == Decimal("87.50")
    assert scores(4, 4, "insufficient_evidence", 4).overall.score == Decimal("100.00")


def test_a_ratio_of_exactly_one_half_is_scored() -> None:
    report = scores(3, 3, 3, "insufficient_evidence")
    assert report.overall == Score(Decimal("75.00"), None, Decimal("0.5000"))


def test_a_ratio_below_one_half_gives_no_score() -> None:
    report = scores(4, "insufficient_evidence", 4, "insufficient_evidence")  # 3 of 8
    assert report.overall == Score(None, "insufficient_evidence", Decimal("0.3750"))
    # 2 of 3 in this phase: the phase still has a score.
    assert report.phases["high_level_design"] == Score(Decimal("100.00"), None, Decimal("0.6667"))


def test_the_threshold_uses_the_unrounded_ratio() -> None:
    # 2000 of 4000 criteria of weight 5, plus one of weight 1: 10000/20001 = 0.499975,
    # below the threshold, but 0.5000 once rounded.
    big = rubric(*((f"c{i}", "deep_dive", 5) for i in range(4_000)), ("last", "deep_dive", 1))
    results = [
        result(c.id, 4 if i < 2000 else "insufficient_evidence") for i, c in enumerate(big.criteria)
    ]
    overall = aggregate(big, results).overall
    assert overall == Score(None, "insufficient_evidence", Decimal("0.5000"))


def test_a_phase_without_criteria_is_not_scored() -> None:
    report = scores(4, 4, 4, 4)
    assert set(report.phases) == {
        "problem_introduction",
        "requirements_clarification",
        "capacity_estimation",
        "high_level_design",
        "deep_dive",
        "tradeoffs_wrapup",
    }
    assert report.phases["problem_introduction"] == Score(None, "no_criteria", None)
    assert report.overall.score == Decimal("100.00")


def test_everything_insufficient_gives_no_score() -> None:
    report = scores(*["insufficient_evidence"] * 4)
    assert report.overall == Score(None, "insufficient_evidence", Decimal("0.0000"))


def test_the_order_of_the_results_does_not_matter() -> None:
    results = [result(i, v) for i, v in zip("abcd", (4, 2, 1, 3), strict=True)]
    assert aggregate(RUBRIC, results[::-1]) == aggregate(RUBRIC, results)


@pytest.mark.parametrize(
    ("ids", "message"),
    [
        ("abc", "missing criterion ids: d"),
        ("abcde", "unknown criterion ids: e"),
        ("abcda", "duplicate criterion ids: a"),
    ],
)
def test_results_must_match_the_rubric_exactly(ids: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        aggregate(RUBRIC, [result(i, 4) for i in ids])


def test_scores_stay_between_0_and_100_for_random_input() -> None:
    rng = random.Random(21)  # noqa: S311 -- test data, and a fixed seed keeps it repeatable
    phases = ["capacity_estimation", "high_level_design", "deep_dive"]
    values: list[int | str] = [0, 1, 2, 3, 4, "not_addressed", "insufficient_evidence"]
    seen_score = seen_none = 0
    for _ in range(500):
        criteria = [
            (f"c{i}", rng.choice(phases), rng.randint(1, 5)) for i in range(rng.randint(1, 8))
        ]
        report = aggregate(
            rubric(*criteria), [result(c, rng.choice(values)) for c, _, _ in criteria]
        )
        for score in (report.overall, *report.phases.values()):
            assert (score.score is None) == (score.reason is not None)
            if score.score is None:
                seen_none += 1
                continue
            seen_score += 1
            assert Decimal(0) <= score.score <= Decimal(100)
            assert score.score == score.score.quantize(Decimal("0.01"))
            assert score.evaluated_weight_ratio is not None
            assert Decimal("0.5") <= score.evaluated_weight_ratio <= 1
    assert seen_score and seen_none


def test_scoring_uses_no_floats_and_no_llm_framework() -> None:
    tree = ast.parse(Path(scoring.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        assert not (isinstance(node, ast.Constant) and isinstance(node.value, float))
        assert not (isinstance(node, ast.Name) and node.id == "float")
        if isinstance(node, ast.Import):
            assert not {a.name.split(".")[0] for a in node.names} & {"langgraph", "litellm"}
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] not in {"langgraph", "litellm"}
