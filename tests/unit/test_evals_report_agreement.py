"""Human labels of report cases and their agreement with a run (M06 D16, A15; REA-79).

A report label rates one criterion of one case's transcript: a status and, for
``scored``, a 0-4 score. Labels do not depend on a run, so any run of the same
dataset is joined with them by case and criterion. The expectations below are
computed by hand.
"""

import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from evals.report_labels import (
    LabelledItem,
    ReportLabel,
    agreement,
    label_agreement,
    labeller_agreement,
    labels_file,
    labels_summary,
    latest_labels,
    load_labels,
)


def _label(
    case: str, criterion: str, status: str, score: int | None, **extra: object
) -> ReportLabel:
    return ReportLabel.model_validate(
        {
            "case": case,
            "criterion": criterion,
            "status": status,
            "score": score,
            "labeler": "developer-1",
            "labeled_at": "2026-12-12",
            **extra,
        }
    )


RESULTS = [
    LabelledItem("c1", "requirements", "scored", 3),
    LabelledItem("c1", "capacity", "scored", 2),
    LabelledItem("c2", "requirements", "not_addressed", None),
    LabelledItem("c2", "capacity", "scored", 1),
    # No label for it: left out of every count.
    LabelledItem("c3", "requirements", "insufficient_evidence", None),
]
LABELS = {
    ("c1", "requirements"): LabelledItem("c1", "requirements", "scored", 3),
    ("c1", "capacity"): LabelledItem("c1", "capacity", "scored", 4),
    ("c2", "requirements"): LabelledItem("c2", "requirements", "scored", 1),
    ("c2", "capacity"): LabelledItem("c2", "capacity", "scored", 2),
}


def test_agreement_over_all_criteria_is_counted_by_hand() -> None:
    # 4 joined items; statuses agree on 3. Both scored on 3: equal on 1 (c1
    # requirements), within 1 on 2 (that one and c2 capacity, 1 vs 2).
    assert agreement(RESULTS, LABELS)["all"] == {
        "items": 4,
        "status_agree": 3,
        "status_rate": 0.75,
        "scored_pairs": 3,
        "score_exact": 1,
        "score_exact_rate": 0.333,
        "score_within_1": 2,
        "score_within_1_rate": 0.667,
    }


def test_agreement_is_reported_per_criterion() -> None:
    by_criterion = agreement(RESULTS, LABELS)["by_criterion"]
    assert by_criterion["requirements"] == {
        "items": 2,
        "status_agree": 1,
        "status_rate": 0.5,
        "scored_pairs": 1,
        "score_exact": 1,
        "score_exact_rate": 1.0,
        "score_within_1": 1,
        "score_within_1_rate": 1.0,
    }
    assert by_criterion["capacity"] == {
        "items": 2,
        "status_agree": 2,
        "status_rate": 1.0,
        "scored_pairs": 2,
        "score_exact": 0,
        "score_exact_rate": 0.0,
        "score_within_1": 1,
        "score_within_1_rate": 0.5,
    }


def test_without_labels_every_rate_is_unknown_not_zero() -> None:
    assert agreement(RESULTS, {})["all"] == {
        "items": 0,
        "status_agree": 0,
        "status_rate": None,
        "scored_pairs": 0,
        "score_exact": 0,
        "score_exact_rate": None,
        "score_within_1": 0,
        "score_within_1_rate": None,
    }
    assert agreement(RESULTS, {})["by_criterion"] == {}


def test_a_later_line_corrects_a_label() -> None:
    first = _label("c1", "requirements", "scored", 2, labeled_at="2026-12-12")
    fixed = _label("c1", "requirements", "scored", 3, labeled_at="2026-12-13")
    latest = latest_labels([fixed, first])
    assert latest == {"developer-1": {("c1", "requirements"): fixed.item}}


def test_each_labeller_is_compared_with_the_run_apart() -> None:
    labels = [
        _label("c1", "requirements", "scored", 3),
        _label("c1", "requirements", "scored", 1, labeler="developer-2"),
    ]
    found = label_agreement(RESULTS, labels)
    assert found["developer-1"]["all"]["score_exact"] == 1
    assert found["developer-2"]["all"]["score_exact"] == 0
    assert found["developer-2"]["all"]["score_within_1"] == 0


def test_two_labellers_are_compared_on_the_items_both_labelled() -> None:
    labels = [
        _label("c1", "requirements", "scored", 3),
        _label("c1", "capacity", "not_addressed", None),
        _label("c1", "requirements", "scored", 2, labeler="developer-2"),
        _label("c2", "capacity", "scored", 2, labeler="developer-2"),
    ]
    # Shared: c1 requirements only; same status, scores 3 vs 2.
    assert labeller_agreement(labels) == {
        "developer-1 vs developer-2": {
            "items": 1,
            "status_agree": 1,
            "status_rate": 1.0,
            "scored_pairs": 1,
            "score_exact": 0,
            "score_exact_rate": 0.0,
            "score_within_1": 1,
            "score_within_1_rate": 1.0,
        }
    }


@pytest.mark.parametrize(
    ("status", "score"),
    [("scored", None), ("scored", 5), ("not_addressed", 2), ("insufficient_evidence", 0)],
)
def test_a_label_s_status_and_score_must_agree(status: str, score: int | None) -> None:
    with pytest.raises(ValidationError):
        _label("c1", "requirements", status, score)


def test_a_labeller_is_a_role_never_a_name() -> None:
    with pytest.raises(ValidationError):
        _label("c1", "requirements", "scored", 3, labeler="kemal")


def test_labels_load_from_jsonl_and_a_missing_file_has_none(tmp_path: Path) -> None:
    path = tmp_path / "report-dev.jsonl"
    assert load_labels(path) == []
    line = {
        "case": "c1",
        "criterion": "requirements",
        "status": "scored",
        "score": 3,
        "note": "asked about the read ratio",
        "labeler": "developer-1",
        "labeled_at": "2026-12-12",
    }
    path.write_text(json.dumps(line) + "\n\n", encoding="utf-8")
    [label] = load_labels(path)
    assert label.labeled_at == date(2026, 12, 12)
    assert label.item == LabelledItem("c1", "requirements", "scored", 3)


def test_an_invalid_label_line_names_its_file_and_line(tmp_path: Path) -> None:
    path = tmp_path / "report-dev.jsonl"
    path.write_text('{"case": "c1"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"report-dev.jsonl:1"):
        load_labels(path)


def test_a_suite_s_labels_file_is_named_after_suite_and_split() -> None:
    path = labels_file("report_criterion", "dev")
    assert path.parts[-4:] == ("evals", "labels", "report", "report_criterion-dev.jsonl")


def test_the_summary_compares_every_arm_and_the_labellers() -> None:
    labels = [
        _label("c1", "requirements", "scored", 3),
        _label("c1", "requirements", "scored", 2, labeler="developer-2"),
    ]
    other = [LabelledItem("c1", "requirements", "scored", 2)]
    found = labels_summary({"a": RESULTS, "b": other}, labels, "labels.jsonl")
    assert set(found) == {"arms", "labellers"}
    assert found["arms"]["a"]["status"] == "measured"
    assert found["arms"]["a"]["file"] == "labels.jsonl"
    assert found["arms"]["a"]["by_labeller"] == label_agreement(RESULTS, labels)
    assert found["arms"]["b"]["by_labeller"]["developer-2"]["all"]["score_exact"] == 1
    assert found["labellers"] == labeller_agreement(labels)


def test_without_labels_every_arm_is_pending() -> None:
    found = labels_summary({"a": RESULTS}, [], "labels.jsonl")
    assert found == {
        "arms": {"a": {"status": "pending", "file": "labels.jsonl", "by_labeller": {}}},
        "labellers": {},
    }
