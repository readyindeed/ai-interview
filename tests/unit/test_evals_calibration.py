"""``python -m evals calibrate`` (REA-97, M07 D10, A8): agreement and kappa.

Every expected value below is computed by hand in its docstring or comment, so
the formulas are checked against arithmetic, not against themselves.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from evals.calibration import (
    CalibrationError,
    calibrate,
    cohen_kappa,
    nominal_stats,
    ordinal_stats,
    quadratic_weighted_kappa,
)

# --- The formulas ------------------------------------------------------------------------------


def test_cohen_kappa_by_hand() -> None:
    """a: pass pass fail fail pass; b: pass fail fail fail pass.

    p_o = 4/5 = 0.8. Marginals: a pass 3/5, fail 2/5; b pass 2/5, fail 3/5.
    p_e = 0.6 * 0.4 + 0.4 * 0.6 = 0.48. kappa = (0.8 - 0.48) / (1 - 0.48) = 0.6154.
    """
    pairs = [
        ("pass", "pass"),
        ("pass", "fail"),
        ("fail", "fail"),
        ("fail", "fail"),
        ("pass", "pass"),
    ]
    assert cohen_kappa(pairs, ["pass", "fail"]) == pytest.approx(0.32 / 0.52)


def test_quadratic_weighted_kappa_by_hand() -> None:
    """Scale 0..4, weights (i - j)^2 / 16. Pairs (0,0) (1,2) (2,2) (4,3).

    Observed mean weight: (1/16 + 1/16) / 4 = 0.5/16.
    Marginals a: 0, 1, 2, 4 each 1/4; b: 0 1/4, 2 1/2, 3 1/4.
    Expected weight, row by row (times 1/16):
      a=0: 1/4 * (1/2 * 4 + 1/4 * 9)           = 1.0625
      a=1: 1/4 * (1/4 * 1 + 1/2 * 1 + 1/4 * 4) = 0.4375
      a=2: 1/4 * (1/4 * 4 + 1/4 * 1)           = 0.3125
      a=4: 1/4 * (1/4 * 16 + 1/2 * 4 + 1/4 * 1) = 1.5625
      sum = 3.375 / 16
    kappa = 1 - 0.5 / 3.375 = 0.85185.
    """
    pairs = [(0, 0), (1, 2), (2, 2), (4, 3)]
    assert quadratic_weighted_kappa(pairs, range(5)) == pytest.approx(1 - 0.5 / 3.375)


def test_quadratic_weighted_kappa_on_a_shorter_scale_by_hand() -> None:
    """Scale 0..2, weights (i - j)^2 / 4. Pairs (0,0) (1,2) (2,2).

    Observed mean weight: (1/4) / 3 = 1/12.
    Marginals a: 0, 1, 2 each 1/3; b: 0 1/3, 2 2/3.
    Expected: a=0: 1/3 * (2/3 * 1) = 2/9; a=1: 1/3 * (1/3 * 1/4 + 2/3 * 1/4) = 1/12;
    a=2: 1/3 * (1/3 * 1) = 1/9; sum = 15/36 = 5/12. kappa = 1 - (1/12) / (5/12) = 0.8.
    The normalising constant cancels, so the same pairs give 0.8 on 0..4 too: the scale
    matters for which values are allowed, not for the kappa of in-range pairs.
    """
    pairs = [(0, 0), (1, 2), (2, 2)]
    assert quadratic_weighted_kappa(pairs, range(3)) == pytest.approx(0.8)
    assert quadratic_weighted_kappa(pairs, range(5)) == pytest.approx(0.8)


def test_kappa_is_none_when_chance_agreement_is_total() -> None:
    """Both sides always say the same single category: p_e = 1, kappa undefined (not 1, not 0)."""
    assert cohen_kappa([("pass", "pass")] * 3, ["pass", "fail"]) is None
    assert quadratic_weighted_kappa([(2, 2)] * 3, range(5)) is None


def test_kappa_is_none_without_pairs() -> None:
    assert cohen_kappa([], ["pass", "fail"]) is None
    assert quadratic_weighted_kappa([], range(5)) is None


def test_a_value_outside_the_scale_is_refused() -> None:
    with pytest.raises(ValueError, match="scale"):
        quadratic_weighted_kappa([(0, 5)], range(5))
    with pytest.raises(ValueError, match="categor"):
        cohen_kappa([("pass", "maybe")], ["pass", "fail"])


def test_ordinal_stats_report_n_exact_within_1_and_kappa() -> None:
    stats = ordinal_stats([(0, 0), (1, 2), (2, 2), (4, 3)], range(5))
    assert stats == {
        "n": 4,
        "exact": 2,
        "exact_rate": 0.5,
        "within_1": 4,
        "within_1_rate": 1.0,
        "quadratic_weighted_kappa": round(1 - 0.5 / 3.375, 3),
    }


def test_rates_without_pairs_are_none_never_zero() -> None:
    assert ordinal_stats([], range(5))["exact_rate"] is None
    assert nominal_stats([], ["pass", "fail"]) == {
        "n": 0,
        "exact": 0,
        "exact_rate": None,
        "cohen_kappa": None,
    }


# --- Label files -------------------------------------------------------------------------------


def _write_lines(path: Path, lines: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


def _report_label(
    case: str, criterion: str, score: int | None, labeler: str, **extra: Any
) -> dict[str, Any]:
    return {
        "case": case,
        "criterion": criterion,
        "status": "scored" if score is not None else "not_addressed",
        "score": score,
        "labeler": labeler,
        "labeled_at": "2026-12-12",
        **extra,
    }


def test_report_labellers_are_compared_with_each_other_without_a_result(tmp_path: Path) -> None:
    """Two labellers, four items: scores (0,0) (1,2) (2,2) (4,3); the QWK above."""
    rows = [("a", "c1", 0, 0), ("a", "c2", 1, 2), ("b", "c1", 2, 2), ("b", "c2", 4, 3)]
    labels = _write_lines(
        tmp_path / "labels" / "report" / "report-dev.jsonl",
        [_report_label(case, crit, first, "developer-1") for case, crit, first, _ in rows]
        + [_report_label(case, crit, second, "developer-2") for case, crit, _, second in rows],
    )
    found = calibrate(labels)
    assert found["kind"] == "calibration"
    assert found["labels"]["format"] == "report"
    assert found["against_result"] is None
    pair = found["labellers"]["developer-1 vs developer-2"]
    assert pair["status"]["n"] == 4
    assert pair["status"]["exact_rate"] == 1.0
    assert pair["score"]["n"] == 4
    assert pair["score"]["exact"] == 2
    assert pair["score"]["within_1_rate"] == 1.0
    assert pair["score"]["quadratic_weighted_kappa"] == round(1 - 0.5 / 3.375, 3)
    assert [d["case"] + ":" + d["criterion"] for d in pair["disagreements"]] == ["a:c2", "b:c2"]
    assert pair["disagreements"][0]["first"] == {"status": "scored", "score": 1}
    assert pair["disagreements"][0]["second"] == {"status": "scored", "score": 2}


def test_the_latest_label_per_item_counts(tmp_path: Path) -> None:
    labels = _write_lines(
        tmp_path / "labels" / "report" / "report-dev.jsonl",
        [
            _report_label("a", "c1", 0, "developer-1"),
            _report_label("a", "c1", 3, "developer-1", labeled_at="2026-12-13"),
            _report_label("a", "c1", 3, "developer-2"),
        ],
    )
    pair = calibrate(labels)["labellers"]["developer-1 vs developer-2"]
    assert pair["score"]["exact"] == 1
    assert pair["disagreements"] == []


def _report_result(path: Path, items: list[tuple[str, str, str, int | None]], **over: Any) -> Path:
    """A minimal stored report result whose dataset is ``dataset``."""
    dataset = path.parent / "dataset.jsonl"
    dataset.write_text("{}\n", encoding="utf-8")
    import hashlib

    result = {
        "schema_version": 1,
        "kind": "report",
        "suite": "report",
        "split": "dev",
        "run_id": "20261212T000000000000Z-run",
        "mode": "live",
        "experiment": {"id": "exp", "arms": [{"id": "parallel"}]},
        "versions": {
            "dataset": {
                "path": dataset.name,
                "sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
            }
        },
        "cases": [
            {
                "id": case,
                "arm": "parallel",
                "skipped": None,
                "results": [{"criterion_id": crit, "status": status, "score": score}],
            }
            for case, crit, status, score in items
        ],
        **over,
    }
    path.write_text(json.dumps(result), encoding="utf-8")
    return path


def test_a_report_run_is_compared_with_each_labeller(tmp_path: Path) -> None:
    labels = _write_lines(
        tmp_path / "labels" / "report" / "report-dev.jsonl",
        [
            _report_label("a", "c1", 0, "developer-1"),
            _report_label("a", "c2", 1, "developer-1"),
            _report_label("b", "c1", 2, "developer-1"),
            _report_label("b", "c2", 4, "developer-1"),
        ],
    )
    result = _report_result(
        tmp_path / "result.json",
        [
            ("a", "c1", "scored", 0),
            ("a", "c2", "scored", 2),
            ("b", "c1", "scored", 2),
            ("b", "c2", "scored", 3),
        ],
    )
    found = calibrate(labels, result, repo_root=tmp_path)
    assert found["against_result"]["run_id"] == "20261212T000000000000Z-run"
    measured = found["arms"]["parallel"]["developer-1"]
    assert measured["score"]["quadratic_weighted_kappa"] == round(1 - 0.5 / 3.375, 3)
    assert measured["status"]["n"] == 4
    # Built on the M06 function: its rates are kept as they were.
    assert measured["agreement"]["score_within_1_rate"] == 1.0
    assert [d["case"] for d in measured["disagreements"]] == ["a", "b"]


def test_a_report_result_of_another_suite_or_split_is_refused(tmp_path: Path) -> None:
    labels = _write_lines(
        tmp_path / "labels" / "report" / "report_criterion-dev.jsonl",
        [_report_label("a", "c1", 0, "developer-1")],
    )
    result = _report_result(tmp_path / "result.json", [("a", "c1", "scored", 0)])
    with pytest.raises(CalibrationError, match="report_criterion-dev"):
        calibrate(labels, result, repo_root=tmp_path)


def _grounding_label(case: str, criterion: str, label: str, labeler: str) -> dict[str, Any]:
    return {
        "run_id": "run-1",
        "case": case,
        "arm": "decision",
        "criterion": criterion,
        "label": label,
        "labeler": labeler,
        "labeled_at": "2026-12-09",
    }


def _grounding_result(path: Path, verdicts: dict[str, dict[str, str]], **over: Any) -> Path:
    result = {
        "schema_version": 1,
        "kind": "canvas_grounding",
        "run_id": "run-1",
        "mode": "live",
        "judge": {
            "judge": "canvas_grounding@3",
            "verdicts": [
                {
                    "case": case,
                    "arm": "decision",
                    "family": "incomplete",
                    "verdicts": [
                        {"criterion": crit, "rating": rating, "rationale": "r"}
                        for crit, rating in found.items()
                    ],
                }
                for case, found in verdicts.items()
            ],
        },
        **over,
    }
    path.write_text(json.dumps(result), encoding="utf-8")
    return path


def test_the_grounding_judge_is_compared_on_its_0_to_2_scale(tmp_path: Path) -> None:
    """Labels 2 1 2 uncertain; judge 2 2 2 1. The uncertain item is left out (n = 3).

    Exact 2/3; within 1: 3/3; "2 vs not 2": labels 1 0 1, judge 1 1 1 -> 2/3.
    QWK on 0..2 (weights /4): observed (1/4) / 3; marginals labels 1: 1/3, 2: 2/3;
    judge 2: 1. Expected: 1/3 * 1 * 1/4 + 2/3 * 1 * 0 = 1/12. kappa = 1 - (1/12)/(1/12) = 0.
    """
    labels = _write_lines(
        tmp_path / "labels" / "canvas_grounding" / "run-1.jsonl",
        [
            _grounding_label("a", "design_relevance", "2", "developer-1"),
            _grounding_label("b", "design_relevance", "1", "developer-1"),
            _grounding_label("c", "design_relevance", "2", "developer-1"),
            _grounding_label("d", "design_relevance", "uncertain", "developer-1"),
        ],
    )
    result = _grounding_result(
        tmp_path / "result.json",
        {
            "a": {"design_relevance": "2"},
            "b": {"design_relevance": "2"},
            "c": {"design_relevance": "2"},
            "d": {"design_relevance": "1"},
        },
    )
    found = calibrate(labels, result)
    measured = found["arms"]["decision"]["developer-1"]["design_relevance"]
    assert measured["n"] == 3
    assert measured["uncertain"] == 1
    assert measured["exact"] == 2
    assert measured["within_1_rate"] == 1.0
    assert measured["quadratic_weighted_kappa"] == 0.0
    assert measured["two_vs_not_two"]["exact"] == 2
    assert [d["case"] for d in measured["disagreements"]] == ["b"]


def test_a_rejudge_result_is_matched_by_its_source_run(tmp_path: Path) -> None:
    labels = _write_lines(
        tmp_path / "labels" / "canvas_grounding" / "run-1.jsonl",
        [_grounding_label("a", "alternative_accepted", "pass", "developer-1")],
    )
    result = _grounding_result(
        tmp_path / "result.json",
        {"a": {"alternative_accepted": "pass"}},
        kind="canvas_grounding_rejudge",
        run_id="run-2-rejudge",
        source={"run_id": "run-1"},
    )
    measured = calibrate(labels, result)["arms"]["decision"]["developer-1"]
    assert measured["alternative_accepted"]["exact"] == 1


def test_a_grounding_result_of_another_run_is_refused(tmp_path: Path) -> None:
    labels = _write_lines(
        tmp_path / "labels" / "canvas_grounding" / "run-1.jsonl",
        [_grounding_label("a", "design_relevance", "2", "developer-1")],
    )
    result = _grounding_result(tmp_path / "result.json", {}, run_id="run-9")
    with pytest.raises(CalibrationError, match="run-1"):
        calibrate(labels, result)


def test_evidence_labels_are_compared_with_the_report_judge(tmp_path: Path) -> None:
    """Labels pass pass fail fail pass; judge pass fail fail fail pass: the Cohen
    example above."""
    run_id = "20261212T000000000000Z-run"
    labels = _write_lines(
        tmp_path / "labels" / "report_evidence" / f"{run_id}.jsonl",
        [
            {
                "run_id": run_id,
                "case": "a",
                "arm": "parallel",
                "criterion": "c1",
                "alias": f"M{n}",
                "label": label,
                "labeler": "developer-1",
                "labeled_at": "2026-12-12",
            }
            for n, label in enumerate(["pass", "pass", "fail", "fail", "pass"], start=1)
        ],
    )
    result = _report_result(
        tmp_path / "result.json",
        [],
        run_id=run_id,
        judge={
            "judge": "report_evidence_support@1",
            "verdicts": [
                {
                    "case": "a",
                    "arm": "parallel",
                    "criterion": "c1",
                    "alias": f"M{n}",
                    "verdict": verdict,
                    "rationale": "r",
                }
                for n, verdict in enumerate(["pass", "fail", "fail", "fail", "pass"], start=1)
            ],
        },
    )
    measured = calibrate(labels, result, repo_root=tmp_path)["arms"]["parallel"]["developer-1"]
    assert measured["support"]["n"] == 5
    assert measured["support"]["cohen_kappa"] == round(0.32 / 0.52, 3)
    assert [d["alias"] for d in measured["disagreements"]] == ["M2"]


def test_a_labels_file_without_a_calibration_format_is_refused(tmp_path: Path) -> None:
    labels = _write_lines(tmp_path / "labels" / "context_retention" / "run.jsonl", [{}])
    with pytest.raises(CalibrationError, match="context_retention"):
        calibrate(labels)


def test_the_committed_labels_calibrate_without_a_result() -> None:
    """Every committed labels file loads and calibrates (labellers only, no run)."""
    from evals.experiment import REPO_ROOT

    files = sorted(
        path
        for folder in ("report", "canvas_grounding", "report_evidence")
        for path in (REPO_ROOT / "evals" / "labels" / folder).glob("*.jsonl")
    )
    assert files
    for path in files:
        found = calibrate(path)
        assert found["labels"]["lines"] > 0


# --- The command -------------------------------------------------------------------------------


def test_the_cli_calibrates_committed_labels_and_writes_its_file(tmp_path: Path) -> None:
    import io

    from evals import cli
    from evals.experiment import REPO_ROOT

    out, err = io.StringIO(), io.StringIO()
    run = "20261209T084134284513Z-m04-canvas-grounding-baseten-live"
    labels = REPO_ROOT / "evals" / "labels" / "canvas_grounding" / f"{run}.jsonl"
    code = cli.main(
        ["calibrate", "--labels", str(labels), "--results-dir", str(tmp_path)],
        stdin=io.StringIO(""),
        stdout=out,
        stderr=err,
    )
    assert code == 0, err.getvalue()
    assert "developer-1 vs developer-2" in out.getvalue()
    assert "no pass threshold" in out.getvalue()
    (written,) = tmp_path.glob("*.json")
    data = json.loads(written.read_text(encoding="utf-8"))
    assert data["kind"] == "calibration"
    assert data["labels"]["file"].startswith("evals/labels/canvas_grounding/")
    pair = data["labellers"]["developer-1 vs developer-2"]["design_relevance"]
    assert pair["n"] >= 10


def test_the_cli_refuses_a_labels_file_without_a_format_with_2(tmp_path: Path) -> None:
    import io

    from evals import cli

    labels = _write_lines(tmp_path / "labels" / "context_retention" / "run.jsonl", [{}])
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(
        ["calibrate", "--labels", str(labels), "--results-dir", str(tmp_path / "results")],
        stdin=io.StringIO(""),
        stdout=out,
        stderr=err,
    )
    assert code == 2
    assert "context_retention" in err.getvalue()
    assert not (tmp_path / "results").exists()
