"""``python -m evals compare <a.json> <b.json>`` (REA-97, M07 D10, A8).

Synthetic result files with the shape each suite writes. Nothing here reaches a
database or a provider; ``compare`` only reads two files.
"""

import copy
import io
import json
from pathlib import Path
from typing import Any

import pytest

from evals import cli
from evals.compare import CompareError, compare, load_result


def _usage(retries: int = 0, calls: int = 4, cost: float | None = 0.01) -> dict[str, Any]:
    return {
        "llm_calls": calls,
        "retry_attempts": retries,
        "retried_calls": min(retries, 1),
        "rate_limited_attempts": retries,
        "input_tokens": 400,
        "output_tokens": 40,
        "estimated_cost_usd": cost,
        "estimated_cost_usd_known": cost,
        "usage_incomplete": cost is None,
    }


def _comparison(**over: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "schema_version": 1,
        "kind": "comparison",
        "run_id": "run-a",
        "mode": "live",
        "adapter": "litellm",
        "split": "dev",
        "experiment": {
            "id": "m02",
            "provider": "baseten",
            "model": "model-a",
            "pace_seconds": 8,
        },
        "versions": {
            "app": "0.1.0",
            "litellm": "1.111.0",
            "arms": {
                "decision-first": {
                    "prompt": "decision@6+response@4",
                    "effective_reasoning_effort": {"decision": "provider_default"},
                }
            },
            "dataset": {
                "path": "evals/datasets/component/decision/dev/cases.jsonl",
                "sha256": "aa",
            },
        },
        "arms": {
            "decision-first": {
                "cases": 23,
                "passed": 20,
                "failed": 3,
                "checks": {"schema_valid": {"pass": 23, "fail": 0, "rate": 1.0}},
                "first_token_ms": {"min": 100.0, "median": 200.0, "max": 400.0},
                "usage": _usage(),
            }
        },
        "cases": [{"id": "x"}],
    }
    result.update(over)
    return result


def _write(tmp_path: Path, name: str, data: dict[str, Any]) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _metric(found: dict[str, Any], arm: str, name: str) -> dict[str, Any]:
    (row,) = [m for m in found["arms"][arm]["metrics"] if m["metric"] == name]
    return row


def test_metric_deltas_with_case_counts(tmp_path: Path) -> None:
    b = _comparison(run_id="run-b")
    b["arms"]["decision-first"].update(passed=22, failed=1)
    b["arms"]["decision-first"]["first_token_ms"]["median"] = 150.0
    found = compare(
        load_result(_write(tmp_path, "a.json", _comparison())),
        load_result(_write(tmp_path, "b.json", b)),
    )
    arm = found["arms"]["decision-first"]
    assert arm["cases"] == {"a": 23, "b": 23}
    assert _metric(found, "decision-first", "passed") == {
        "metric": "passed",
        "a": 20,
        "b": 22,
        "delta": 2,
    }
    assert _metric(found, "decision-first", "first_token_ms.median")["delta"] == -50.0
    assert _metric(found, "decision-first", "checks.schema_valid.rate")["delta"] == 0


def test_an_unknown_value_is_unknown_never_zero(tmp_path: Path) -> None:
    b = _comparison(run_id="run-b")
    b["arms"]["decision-first"]["usage"] = _usage(cost=None)
    found = compare(
        load_result(_write(tmp_path, "a.json", _comparison())),
        load_result(_write(tmp_path, "b.json", b)),
    )
    row = _metric(found, "decision-first", "usage.estimated_cost_usd")
    assert row == {"metric": "usage.estimated_cost_usd", "a": 0.01, "b": None, "delta": None}


def test_the_retry_delta_is_its_own_section(tmp_path: Path) -> None:
    """REA-119: latency and call deltas are read next to the retry noise."""
    b = _comparison(run_id="run-b")
    b["arms"]["decision-first"]["usage"] = _usage(retries=3, calls=7)
    found = compare(
        load_result(_write(tmp_path, "a.json", _comparison())),
        load_result(_write(tmp_path, "b.json", b)),
    )
    retries = found["arms"]["decision-first"]["retries"]
    assert retries["retry_attempts"] == {"a": 0, "b": 3, "delta": 3}
    assert retries["llm_calls"] == {"a": 4, "b": 7, "delta": 3}
    assert retries["rate_limited_attempts"]["delta"] == 3


def test_configuration_differences_are_listed(tmp_path: Path) -> None:
    b = _comparison(run_id="run-b")
    b["experiment"]["model"] = "model-b"
    b["experiment"]["pace_seconds"] = 0
    b["versions"]["arms"]["decision-first"]["prompt"] = "decision@7+response@4"
    b["versions"]["arms"]["decision-first"]["effective_reasoning_effort"] = {"decision": "none"}
    b["versions"]["dataset"]["sha256"] = "bb"
    found = compare(
        load_result(_write(tmp_path, "a.json", _comparison())),
        load_result(_write(tmp_path, "b.json", b)),
    )
    differences = {d["key"]: (d["a"], d["b"]) for d in found["config_differences"]}
    assert differences["experiment.model"] == ("model-a", "model-b")
    assert differences["experiment.pace_seconds"] == (8, 0)
    assert differences["versions.arms.decision-first.prompt"] == (
        "decision@6+response@4",
        "decision@7+response@4",
    )
    assert differences["versions.arms.decision-first.effective_reasoning_effort.decision"] == (
        "provider_default",
        "none",
    )
    assert differences["versions.dataset.sha256"] == ("aa", "bb")
    assert "run_id" not in differences
    assert "experiment.provider" not in differences


def test_absent_reasoning_metadata_is_unknown(tmp_path: Path) -> None:
    """REA-121: files from before the field lack it; identical ``runtime`` selectors
    can hide different wire settings, so absent is shown as unknown."""
    old = _comparison()
    del old["versions"]["arms"]["decision-first"]["effective_reasoning_effort"]
    found = compare(
        load_result(_write(tmp_path, "a.json", old)),
        load_result(_write(tmp_path, "b.json", _comparison(run_id="run-b"))),
    )
    differences = {d["key"]: (d["a"], d["b"]) for d in found["config_differences"]}
    assert differences["versions.arms.decision-first.effective_reasoning_effort.decision"] == (
        "unknown",
        "provider_default",
    )


def test_judge_usage_stays_apart_from_the_interviewer(tmp_path: Path) -> None:
    """REA-117: judge calls, cost and retries are never merged into an arm's usage."""
    a = _comparison(judge={"judge": "response_quality@1", "usage": _usage(retries=0, calls=5)})
    b = _comparison(
        run_id="run-b", judge={"judge": "response_quality@2", "usage": _usage(retries=2, calls=7)}
    )
    found = compare(
        load_result(_write(tmp_path, "a.json", a)), load_result(_write(tmp_path, "b.json", b))
    )
    assert found["judge"]["retries"]["retry_attempts"] == {"a": 0, "b": 2, "delta": 2}
    assert found["arms"]["decision-first"]["retries"]["retry_attempts"]["delta"] == 0
    differences = {d["key"]: (d["a"], d["b"]) for d in found["config_differences"]}
    assert differences["judge"] == ("response_quality@1", "response_quality@2")


def test_an_arm_on_one_side_only_is_listed(tmp_path: Path) -> None:
    b = _comparison(run_id="run-b")
    b["arms"]["single-pass"] = copy.deepcopy(b["arms"]["decision-first"])
    found = compare(
        load_result(_write(tmp_path, "a.json", _comparison())),
        load_result(_write(tmp_path, "b.json", b)),
    )
    assert found["only_in_b"] == ["single-pass"]
    assert found["only_in_a"] == []


def _workflow(**over: Any) -> dict[str, Any]:
    """An M01 workflow result: no ``kind``, one ``summary``."""
    result: dict[str, Any] = {
        "schema_version": 1,
        "run_id": "m01-a",
        "mode": "fake",
        "adapter": "fake",
        "experiment": {"id": "m01-baseline-fake", "provider": "baseten", "model": "m"},
        "versions": {"prompt": "baseline_response@1", "dataset": {"sha256": "aa"}},
        "summary": {
            "cases": 10,
            "passed": 10,
            "failed": 0,
            "llm_calls": 10,
            "estimated_cost_usd": None,
            "latency_ms": {"min": 1.0, "median": 2.0, "max": 3.0},
        },
        "cases": [],
    }
    result.update(over)
    return result


def test_workflow_results_compare_their_summary_and_old_files_lack_retries(tmp_path: Path) -> None:
    new = _workflow(run_id="m01-b")
    new["summary"].update(retry_attempts=1, retried_calls=1, rate_limited_attempts=1, llm_calls=11)
    found = compare(
        load_result(_write(tmp_path, "a.json", _workflow())),
        load_result(_write(tmp_path, "b.json", new)),
    )
    assert found["kind"] == "workflow"
    summary = found["arms"]["summary"]
    assert summary["cases"] == {"a": 10, "b": 10}
    assert summary["retries"]["retry_attempts"] == {"a": None, "b": 1, "delta": None}
    assert summary["retries"]["llm_calls"]["delta"] == 1


@pytest.mark.parametrize(
    "other",
    [
        _workflow(),
        _comparison(kind="tools"),
        _comparison(kind="report", suite="report_criterion"),
    ],
    ids=["workflow", "tools", "report"],
)
def test_results_of_different_kinds_are_refused(tmp_path: Path, other: dict[str, Any]) -> None:
    with pytest.raises(CompareError, match="kind"):
        compare(
            load_result(_write(tmp_path, "a.json", _comparison())),
            load_result(_write(tmp_path, "b.json", other)),
        )


def test_report_results_of_different_suites_are_refused(tmp_path: Path) -> None:
    a = _comparison(kind="report", suite="report")
    b = _comparison(kind="report", suite="report_criterion")
    with pytest.raises(CompareError, match="suite"):
        compare(
            load_result(_write(tmp_path, "a.json", a)), load_result(_write(tmp_path, "b.json", b))
        )


@pytest.mark.parametrize("kind", ["canvas_grounding_rejudge", "report_relabel", "calibration"])
def test_derived_files_are_not_run_results(tmp_path: Path, kind: str) -> None:
    with pytest.raises(CompareError, match="not a run result"):
        load_result(_write(tmp_path, "a.json", {"kind": kind, "run_id": "x"}))


def test_a_file_that_is_not_json_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(CompareError, match="JSON"):
        load_result(path)


def test_the_cli_prints_deltas_and_differences(tmp_path: Path) -> None:
    b = _comparison(run_id="run-b")
    b["experiment"]["model"] = "model-b"
    b["arms"]["decision-first"]["usage"] = _usage(retries=2, calls=6)
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(
        [
            "compare",
            str(_write(tmp_path, "a.json", _comparison())),
            str(_write(tmp_path, "b.json", b)),
        ],
        stdin=io.StringIO(""),
        stdout=out,
        stderr=err,
    )
    text = out.getvalue()
    assert code == 0, err.getvalue()
    assert "experiment.model: model-a -> model-b" in text
    assert "cases: 23 -> 23" in text
    assert "retry_attempts: 0 -> 2 (+2)" in text
    assert "usage.llm_calls: 4 -> 6 (+2)" in text
    # Nothing is written: compare only reads.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.json", "b.json"]


def test_the_cli_refuses_with_2(tmp_path: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(
        [
            "compare",
            str(_write(tmp_path, "a.json", _comparison())),
            str(_write(tmp_path, "b.json", _workflow())),
        ],
        stdin=io.StringIO(""),
        stdout=out,
        stderr=err,
    )
    assert code == 2
    assert "kind" in err.getvalue()
