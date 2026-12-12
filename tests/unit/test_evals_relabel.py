"""Comparing a stored report result with the current case labels (REA-148).

``python -m evals relabel <result.json>`` reads a report result and the labels
of its suite and split, and writes the agreement again. It makes no provider
call and opens no database. The expectations are computed by hand.
"""

import hashlib
import io
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from evals import relabel
from evals.cli import main
from evals.report_labels import ReportLabel

DATASET = "evals/datasets/component/report_criterion/dev/cases.jsonl"
RUN_ID = "20261212T125103000121Z-m06-report-anchored-vs-unanchored-baseten-live"
CREATED = datetime(2026, 12, 13, 9, 30, tzinfo=UTC)


def _result(dataset_sha256: str, **changes: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "schema_version": 1,
        "kind": "report",
        "suite": "report_criterion",
        "split": "dev",
        "run_id": RUN_ID,
        "mode": "live",
        "experiment": {
            "id": "m06-report-anchored-vs-unanchored-baseten-live",
            "arms": [{"id": "anchored"}, {"id": "unanchored"}],
        },
        "versions": {"dataset": {"path": DATASET, "sha256": dataset_sha256}},
        "cases": [
            {
                "id": "c1",
                "arm": "anchored",
                "skipped": None,
                "results": [
                    {"criterion_id": "scaling", "status": "scored", "score": 3},
                ],
            },
            {
                "id": "c1",
                "arm": "unanchored",
                "skipped": None,
                "results": [
                    {"criterion_id": "scaling", "status": "scored", "score": 2},
                ],
            },
            {
                "id": "c2",
                "arm": "anchored",
                "skipped": None,
                "results": [
                    {"criterion_id": "scaling", "status": "not_addressed", "score": None},
                ],
            },
            # A failed run has no results; a skipped one is left out.
            {"id": "c2", "arm": "unanchored", "skipped": None, "results": []},
            {
                "id": "c3",
                "arm": "anchored",
                "skipped": "fake only",
                "results": [
                    {"criterion_id": "scaling", "status": "scored", "score": 4},
                ],
            },
        ],
    }
    result.update(changes)
    return result


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    dataset = tmp_path / DATASET
    dataset.parent.mkdir(parents=True)
    dataset.write_bytes(b'{"id": "c1"}\n')
    return tmp_path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _store(repo: Path, result: dict[str, Any]) -> Path:
    path = repo / "evals" / "results" / f"{result['run_id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result), encoding="utf-8")
    return path


def _label(case: str, status: str, score: int | None, **extra: object) -> ReportLabel:
    return ReportLabel.model_validate(
        {
            "case": case,
            "criterion": "scaling",
            "status": status,
            "score": score,
            "labeler": "developer-1",
            "labeled_at": "2026-12-12",
            **extra,
        }
    )


def test_a_source_holds_each_arm_s_results(repo: Path) -> None:
    path = _store(repo, _result(_sha(repo / DATASET)))
    source = relabel.load_source(path, repo_root=repo)
    assert source.run_id == RUN_ID
    assert (source.suite, source.split, source.mode) == ("report_criterion", "dev", "live")
    assert source.sha256 == _sha(path)
    found = {
        arm: [(i.case, i.status, i.score) for i in items] for arm, items in source.items.items()
    }
    assert found == {
        "anchored": [("c1", "scored", 3), ("c2", "not_addressed", None)],
        "unanchored": [("c1", "scored", 2)],
    }


def test_the_result_compares_each_arm_with_the_labels(repo: Path) -> None:
    source = relabel.load_source(_store(repo, _result(_sha(repo / DATASET))), repo_root=repo)
    labels_path = repo / "labels.jsonl"
    labels_path.write_text("{}\n", encoding="utf-8")
    labels = [_label("c1", "scored", 3), _label("c2", "insufficient_evidence", None)]
    result = relabel.build_relabel_result(
        source, labels_path=labels_path, labels=labels, created_at=CREATED, repo_root=repo
    )
    assert result["kind"] == "report_relabel"
    assert result["run_id"] == (
        "20261213T093000000000Z-m06-report-anchored-vs-unanchored-baseten-live-relabel"
    )
    assert result["source"] == {
        "run_id": RUN_ID,
        "file": f"evals/results/{RUN_ID}.json",
        "sha256": source.sha256,
    }
    assert result["labels"] == {"file": "labels.jsonl", "sha256": _sha(labels_path), "lines": 2}
    # anchored: c1 same status and score; c2 not_addressed vs insufficient_evidence.
    anchored = result["arms"]["anchored"]["by_labeller"]["developer-1"]["all"]
    assert (anchored["items"], anchored["status_agree"], anchored["score_exact"]) == (2, 1, 1)
    # unanchored: c1 only, scores 2 vs 3.
    unanchored = result["arms"]["unanchored"]["by_labeller"]["developer-1"]["all"]
    assert unanchored["items"] == 1
    assert (unanchored["score_exact"], unanchored["score_within_1"]) == (0, 1)
    assert result["labellers"] == {}
    assert result["note"] is None


def test_without_labels_every_arm_is_pending(repo: Path) -> None:
    source = relabel.load_source(_store(repo, _result(_sha(repo / DATASET))), repo_root=repo)
    result = relabel.build_relabel_result(
        source, labels_path=repo / "none.jsonl", labels=[], created_at=CREATED, repo_root=repo
    )
    assert result["labels"] == {"file": "none.jsonl", "sha256": None, "lines": 0}
    assert {arm["status"] for arm in result["arms"].values()} == {"pending"}


def test_a_fake_result_says_its_agreement_means_nothing(repo: Path) -> None:
    path = _store(repo, _result(_sha(repo / DATASET), mode="fake"))
    source = relabel.load_source(path, repo_root=repo)
    result = relabel.build_relabel_result(
        source, labels_path=repo / "none.jsonl", labels=[], created_at=CREATED, repo_root=repo
    )
    assert "scripted" in result["note"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"kind": "canvas_grounding"}, "not a report result"),
        ({"schema_version": 2}, "schema version"),
        ({"versions": {"dataset": {"path": DATASET, "sha256": "0" * 64}}}, "dataset changed"),
        ({"versions": {"dataset": {"path": "evals/gone.jsonl", "sha256": "0"}}}, "does not exist"),
        ({"cases": [{"id": "c1", "arm": "other", "skipped": None, "results": []}]}, "arm"),
        ({"cases": [{"id": "c1"}]}, "incomplete"),
        ({"split": "test"}, "split"),
    ],
)
def test_a_source_that_cannot_be_compared_is_refused(
    repo: Path, changes: dict[str, Any], message: str
) -> None:
    path = _store(repo, _result(_sha(repo / DATASET), **changes))
    with pytest.raises(relabel.RelabelError, match=message):
        relabel.load_source(path, repo_root=repo)


def test_a_file_that_is_not_json_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "result.json"
    path.write_bytes(b"\xff not json")
    with pytest.raises(relabel.RelabelError, match="not a JSON result"):
        relabel.load_source(path, repo_root=tmp_path)


def test_the_command_writes_its_own_file_and_leaves_the_source(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    labels_dir = tmp_path / "labels"
    labels_dir.mkdir()
    (labels_dir / "report_criterion-dev.jsonl").write_text(
        _label("c1", "scored", 3).model_dump_json() + "\n", encoding="utf-8"
    )
    monkeypatch.setattr("evals.report_labels.LABELS_DIR", labels_dir)
    monkeypatch.setattr(relabel, "REPO_ROOT", repo)
    source = _store(repo, _result(_sha(repo / DATASET)))
    before = source.read_bytes()
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["relabel", str(source), "--results-dir", str(tmp_path / "out")],
        stdin=io.StringIO(),
        stdout=out,
        stderr=err,
    )
    assert code == 0, err.getvalue()
    assert source.read_bytes() == before
    [written] = (tmp_path / "out").glob("*-relabel.json")
    stored = json.loads(written.read_text(encoding="utf-8"))
    assert stored["kind"] == "report_relabel"
    assert stored["arms"]["anchored"]["by_labeller"]["developer-1"]["all"]["score_exact"] == 1
    assert "developer-1: status 1.0, score exact 1.0, within 1 1.0 over 1 item(s)" in out.getvalue()
    assert f"result: {written}" in out.getvalue()


def test_the_command_refuses_a_result_it_cannot_compare(tmp_path: Path) -> None:
    path = tmp_path / "result.json"
    path.write_text(json.dumps({"kind": "baseline"}), encoding="utf-8")
    err = io.StringIO()
    code = main(["relabel", str(path)], stdin=io.StringIO(), stdout=io.StringIO(), stderr=err)
    assert code == 2
    assert "not a report result" in err.getvalue()
