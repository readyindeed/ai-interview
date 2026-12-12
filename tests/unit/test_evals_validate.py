"""``python -m evals validate`` (REA-97, M07 D10, A8): keyless dataset checks for CI.

Each failing case builds a small evals tree in ``tmp_path`` with one defect, so
the test shows which defect the command catches.
"""

import io
import json
from pathlib import Path
from typing import Any

import pytest

from evals import cli
from evals.experiment import REPO_ROOT
from evals.provenance import PROVENANCE_FILE, load_provenance
from evals.validate import validate

JUDGES = {"decision": "response_quality@1"}


def _case(case_id: str, message: str = "Hi, I am ready.") -> dict[str, Any]:
    return {
        "id": case_id,
        "category": "first_message",
        "description": "a test case",
        "candidate_message": message,
    }


def _provenance(case_id: str, **over: Any) -> dict[str, Any]:
    return {
        "id": case_id,
        "origin": "synthetic",
        "reviewed_by": "developer-1",
        "reviewed_at": "2026-12-01",
        "review_ref": "REA-90",
        **over,
    }


def _split(
    root: Path,
    split: str,
    cases: list[dict[str, Any]],
    provenance: list[dict[str, Any]] | None = None,
) -> None:
    folder = root / "evals" / "datasets" / "workflow" / "baseline" / split
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "cases.jsonl").write_text(
        "".join(json.dumps(c) + "\n" for c in cases), encoding="utf-8"
    )
    lines = provenance if provenance is not None else [_provenance(c["id"]) for c in cases]
    (folder / PROVENANCE_FILE).write_text(
        "".join(json.dumps(p) + "\n" for p in lines), encoding="utf-8"
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A valid tree: one dev and one held-out case, reviewed, and the judge's rules."""
    _split(tmp_path, "dev", [_case("dev-a")])
    _split(tmp_path, "heldout", [_case("held-a", "Hello, shall we start?")])
    judges = tmp_path / "evals" / "judges"
    judges.mkdir(parents=True)
    (judges / "response_quality.v1.md").write_text("rules\n", encoding="utf-8")
    return tmp_path


def test_a_valid_tree_passes(root: Path) -> None:
    assert validate(root, judges=JUDGES) == []


def test_the_repository_passes() -> None:
    """The committed datasets, provenance, experiments, judges and labels."""
    assert validate(REPO_ROOT, judges=cli.SUITE_JUDGES) == []


def test_the_cli_runs_keyless_and_exits_0_on_the_repository() -> None:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["validate"], stdin=io.StringIO(""), stdout=out, stderr=err)
    assert code == 0, err.getvalue()
    assert "valid" in out.getvalue()


def test_the_cli_exits_1_and_lists_every_problem(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _split(root, "heldout", [_case("dev-a")])
    monkeypatch.setattr(cli, "REPO_ROOT", root)
    monkeypatch.setattr(cli, "SUITE_JUDGES", {"decision": "missing@1"})
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["validate"], stdin=io.StringIO(""), stdout=out, stderr=err)
    assert code == 1
    assert "dev-a" in err.getvalue()
    assert "missing.v1.md" in err.getvalue()


def test_a_case_id_in_both_splits_fails(root: Path) -> None:
    _split(root, "heldout", [_case("dev-a", "Something else entirely.")])
    problems = validate(root, judges=JUDGES)
    assert any("dev-a" in p and "dev and heldout" in p for p in problems), problems


def test_the_same_content_under_another_id_fails(root: Path) -> None:
    _split(root, "heldout", [_case("held-copy")])
    problems = validate(root, judges=JUDGES)
    assert any("held-copy" in p and "same content" in p for p in problems), problems


def test_an_unreviewed_synthetic_case_fails(root: Path) -> None:
    _split(
        root,
        "dev",
        [_case("dev-a")],
        [_provenance("dev-a", reviewed_by=None, reviewed_at=None)],
    )
    problems = validate(root, judges=JUDGES)
    assert any("dev-a" in p and "reviewed" in p for p in problems), problems


def test_a_real_session_fails(root: Path) -> None:
    _split(root, "dev", [_case("dev-a")], [_provenance("dev-a", origin="real_session")])
    problems = validate(root, judges=JUDGES)
    assert any("real_session" in p for p in problems), problems


def test_a_missing_judge_version_fails(root: Path) -> None:
    problems = validate(root, judges={"decision": "response_quality@2"})
    assert any("response_quality.v2.md" in p for p in problems), problems


def test_a_case_without_provenance_fails(root: Path) -> None:
    _split(
        root, "dev", [_case("dev-a"), _case("dev-b", "Another message.")], [_provenance("dev-a")]
    )
    problems = validate(root, judges=JUDGES)
    assert any("dev-b" in p and "no provenance" in p for p in problems), problems


def test_provenance_of_an_unknown_case_fails(root: Path) -> None:
    _split(root, "dev", [_case("dev-a")], [_provenance("dev-a"), _provenance("ghost")])
    problems = validate(root, judges=JUDGES)
    assert any("ghost" in p for p in problems), problems


def test_an_invalid_case_fails_with_its_line(root: Path) -> None:
    _split(root, "dev", [{"id": "bad", "category": "first_message"}], [_provenance("bad")])
    problems = validate(root, judges=JUDGES)
    assert any("cases.jsonl:1" in p for p in problems), problems


def test_a_dataset_without_a_schema_fails(root: Path) -> None:
    folder = root / "evals" / "datasets" / "component" / "unknown" / "dev"
    folder.mkdir(parents=True)
    (folder / "cases.jsonl").write_text(json.dumps(_case("x")) + "\n", encoding="utf-8")
    problems = validate(root, judges=JUDGES)
    assert any("component/unknown" in p and "no schema" in p for p in problems), problems


def test_a_curated_case_needs_no_review_fields(root: Path) -> None:
    _split(
        root,
        "dev",
        [_case("dev-a")],
        [{"id": "dev-a", "origin": "curated"}],
    )
    assert validate(root, judges=JUDGES) == []


def test_reviewers_are_roles_never_names() -> None:
    from pydantic import ValidationError

    from evals.provenance import Provenance

    with pytest.raises(ValidationError):
        Provenance.model_validate(_provenance("a", reviewed_by="Jane Doe"))
    assert Provenance.model_validate(_provenance("a", reviewed_by="developer")).reviewed_by == (
        "developer"
    )


def test_every_committed_case_has_reviewed_provenance() -> None:
    """Every committed case is synthetic and was reviewed before admission (AGENTS.md §7)."""
    for cases in sorted((REPO_ROOT / "evals" / "datasets").glob("*/*/*/cases.jsonl")):
        found = load_provenance(cases.parent / PROVENANCE_FILE)
        ids = {
            json.loads(line)["id"]
            for line in cases.read_text(encoding="utf-8").splitlines()
            if line.strip()
        }
        assert set(found) == ids, cases
        for entry in found.values():
            assert entry.origin == "synthetic"
            assert entry.reviewed_by is not None
            assert entry.reviewed_at is not None
            assert entry.review_ref
