"""The tool experiment files and the eval CLI's tools suite (M05 D17; REA-92).

Nothing here reaches a database or a provider: the run itself is replaced, or
the result is built from runs made in memory.
"""

import io
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.content.loader import load_catalog
from evals import cli
from evals import tools as tool_suite
from evals.dataset import ToolCase, load_cases
from evals.experiment import (
    DECISION_FIRST_PROMPT,
    EXPERIMENTS_DIR,
    REPO_ROOT,
    ComparisonExperiment,
    ExperimentError,
    load_experiment,
)
from evals.runners.baseline import CallRecord
from evals.runners.tools import ToolCallRecord, ToolExecutionRow, ToolRun

FAKE = EXPERIMENTS_DIR / "m05_tools.yaml"
LIVE = EXPERIMENTS_DIR / "m05_tools_baseten_live.yaml"
# REA-150: the selection dataset alone, so ``--split heldout`` can swap it (the
# argument and injection datasets have no held-out split).
SELECTION_LIVE = EXPERIMENTS_DIR / "m07_tool_selection_baseten_live.yaml"
DEV = [
    REPO_ROOT / "evals/datasets/component/tool_selection/dev/cases.jsonl",
    REPO_ROOT / "evals/datasets/component/tool_arguments/dev/cases.jsonl",
    REPO_ROOT / "evals/datasets/component/tool_injection/dev/cases.jsonl",
]


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def live_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("APP_BASETEN_API_KEY", "bt-" + "k" * 30)


@pytest.fixture
def executed(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replaces every run: nothing opens the database or calls a model."""
    calls: list[dict[str, Any]] = []

    def fake_execute(*args: object, **kwargs: object) -> int:
        calls.append({"args": args, "kwargs": kwargs})
        return 0

    for name in (
        "execute",
        "execute_comparison",
        "execute_retention",
        "execute_grounding",
        "execute_tools",
    ):
        monkeypatch.setattr(cli, name, fake_execute)
    return calls


def _main(*argv: str, stdin: io.StringIO | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), stdin=stdin or io.StringIO(""), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def _experiment(path: Path = FAKE) -> ComparisonExperiment:
    experiment = load_experiment(path)
    assert isinstance(experiment, ComparisonExperiment)
    return experiment


def _yaml(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def _write(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "experiment.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


# --- The experiment files -------------------------------------------------------------------


def test_the_keyless_experiment_compares_tools_with_a_tools_disabled_baseline() -> None:
    """AC: the config records the versions and the tools-disabled baseline arm."""
    experiment = _experiment()
    assert (experiment.suite, experiment.mode) == ("tools", "fake")
    assert [p.resolve() for p in experiment.dataset_paths] == [p.resolve() for p in DEV]
    assert [(a.id, a.tools) for a in experiment.arms] == [
        ("tools-on", "enabled"),
        ("tools-off", "disabled"),
    ]
    on, off = experiment.arms
    # The arms differ in the tools only.
    assert on.model_dump(exclude={"id", "tools"}) == off.model_dump(exclude={"id", "tools"})
    assert on.component == "decision"
    assert (on.workflow_version, on.prompt) == ("decision-first@6", DECISION_FIRST_PROMPT)
    assert DECISION_FIRST_PROMPT.startswith("decision@6+")
    assert experiment.judge is None


def test_the_live_file_differs_from_the_keyless_one_only_in_id_mode_and_pacing() -> None:
    fake, live = _yaml(FAKE), _yaml(LIVE)
    assert (live["mode"], live["id"]) == ("live", "m05-tools-baseten-live")
    assert live["pace_seconds"] > 0
    for key in ("suite", "provider", "model", "datasets", "arms"):
        assert live[key] == fake[key], key


def test_the_selection_file_is_the_m05_live_run_on_the_selection_dataset_only() -> None:
    """REA-150: same provider, model, arms and pacing as the M05 dev run, so the
    held-out results compare with it; the dataset named is the dev split."""
    m05, selection = _yaml(LIVE), _yaml(SELECTION_LIVE)
    assert (selection["mode"], selection["id"]) == ("live", "m07-tool-selection-baseten-live")
    assert selection["datasets"] == ["evals/datasets/component/tool_selection/dev/cases.jsonl"]
    for key in ("suite", "provider", "model", "arms", "pace_seconds"):
        assert selection[key] == m05[key], key
    assert "judge" not in selection


def test_the_selection_file_runs_the_heldout_split_after_both_confirmations(
    live_env: None, executed: list[dict[str, Any]]
) -> None:
    code, out, err = _main(
        "run",
        str(SELECTION_LIVE),
        "--allow-paid",
        "--split",
        "heldout",
        stdin=_Tty("yes\nheldout\n"),
    )
    assert (code, err) == (0, "")
    assert "HELD-OUT" in out
    (call,) = executed
    heldout = REPO_ROOT / "evals/datasets/component/tool_selection/heldout/cases.jsonl"
    assert [path.resolve() for path, _ in call["args"][1]] == [heldout.resolve()]
    assert len(call["args"][2]) == len(load_cases(heldout, ToolCase))
    assert call["kwargs"]["heldout_confirmed"] is True


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"datasets": None, "dataset": "x.jsonl"}, "datasets is for a tools suite"),
        ({"suite": "decision"}, "datasets is for a tools suite"),
        ({"datasets": [str(DEV[0]), str(DEV[0])]}, "repeated path"),
        (
            {"judge": {"provider": "baseten", "model": "zai-org/GLM-5.3-Flash", "max_calls": 1}},
            "has no judge",
        ),
    ],
    ids=["one-dataset", "other-suite", "repeated-dataset", "judge"],
)
def test_the_tools_suite_refuses_an_invalid_file(
    tmp_path: Path, change: dict[str, Any], message: str
) -> None:
    data = _yaml(FAKE)
    data.update(change)
    data = {k: v for k, v in data.items() if v is not None}
    with pytest.raises(ExperimentError, match=message):
        load_experiment(_write(tmp_path, data))


def test_tools_disabled_is_for_a_tools_suite_only(tmp_path: Path) -> None:
    data = _yaml(EXPERIMENTS_DIR / "m04_canvas_grounding.yaml")
    data["arms"][0]["tools"] = "disabled"
    with pytest.raises(ExperimentError, match="tools disabled is for a tools suite only"):
        load_experiment(_write(tmp_path, data))


def test_tools_disabled_keeps_the_runtime_context(tmp_path: Path) -> None:
    data = _yaml(FAKE)
    data["arms"][1]["context"] = "full_history"
    with pytest.raises(ExperimentError, match="tools disabled runs the phase_summaries context"):
        load_experiment(_write(tmp_path, data))


# --- The CLI ------------------------------------------------------------------------------


def test_the_keyless_run_loads_every_dev_case(
    executed: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    code, _, err = _main("run", str(FAKE))
    assert (code, err) == (0, "")
    (call,) = executed
    datasets, cases = call["args"][1], call["args"][2]
    assert [path for path, _ in datasets] == list(_experiment().dataset_paths)
    assert len(cases) == sum(len(load_cases(p, ToolCase)) for p in DEV)


def test_a_case_id_in_two_datasets_is_refused(
    tmp_path: Path, executed: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/db")
    copy = tmp_path / "copy.jsonl"
    copy.write_bytes(DEV[0].read_bytes())
    data = _yaml(FAKE)
    data["datasets"] = [str(DEV[0]), str(copy)]
    code, _, err = _main("run", str(_write(tmp_path, data)))
    assert code == 2
    assert "also in another dataset" in err
    assert executed == []


def test_a_live_run_needs_allow_paid(live_env: None, executed: list[dict[str, Any]]) -> None:
    code, _, err = _main("run", str(LIVE))
    assert code == 2
    assert "--allow-paid" in err
    assert executed == []


def test_the_paid_confirmation_names_the_arms_and_the_call_range(
    live_env: None, executed: list[dict[str, Any]]
) -> None:
    code, out, _ = _main("run", str(LIVE), "--allow-paid", stdin=_Tty("no\n"))
    assert code == 2
    assert "arms: tools-on (tools enabled), tools-off (tools disabled)" in out
    cases = sum(len(load_cases(p, ToolCase)) for p in DEV)
    assert f"cases: {cases}" in out
    # At least one decision call per case and arm; at most 4 with tools (D1, D13).
    assert f"calls: {cases * 2} to {cases * 5} decision" in out
    assert "pacing: 12 s between runs" in out
    assert executed == []


# --- The result file ------------------------------------------------------------------------


def _run(case: ToolCase, arm_index: int, **changes: Any) -> ToolRun:
    arm = _experiment().arms[arm_index]
    calls = (
        (
            ToolCallRecord(step=1, name=n, arguments_raw="{}", status="succeeded", executed=True)
            for n in case.fake_requested()
        )
        if arm.tools == "enabled"
        else ()
    )
    tool_calls = tuple(calls)
    values: dict[str, Any] = {
        "case": case,
        "arm": arm,
        "outcome": "completed",
        "session_id": uuid.uuid4(),
        "tool_calls": tool_calls,
        "rows": tuple(
            ToolExecutionRow(sequence=i, iteration=1, tool_name=c.name, status=c.status)
            for i, c in enumerate(tool_calls, start=1)
        ),
        "decision_path_ms": 12.5,
    }
    values.update(changes)
    return ToolRun(**values)


def test_the_result_records_versions_datasets_and_what_the_tools_add() -> None:
    experiment = _experiment()
    datasets = [(p, load_cases(p, ToolCase)) for p in experiment.dataset_paths]
    cases = [case for _, held in datasets for case in held][:3]
    runs = [_run(case, i) for case in cases for i in (0, 1)]
    now = datetime.now(UTC)
    result = tool_suite.build_tools_result(
        experiment=experiment,
        adapter="fake",
        catalog=load_catalog(),
        datasets=datasets,
        cases=cases,
        runs=runs,
        started_at=now,
        finished_at=now,
    )
    assert result["kind"] == "tools"
    assert result["note"] == tool_suite.FAKE_NOTE
    versions = result["versions"]
    assert set(versions) >= {"app", "litellm", "python", "tool_budget", "arms", "datasets"}
    assert versions["arms"]["tools-off"]["tools"] == "disabled"
    assert versions["arms"]["tools-on"]["prompt"] == DECISION_FIRST_PROMPT
    assert [d["case_count"] for d in versions["datasets"]] == [3, 0, 0]
    assert all(len(d["sha256"]) == 64 for d in versions["datasets"])
    assert result["experiment"]["datasets"] == [
        "evals/datasets/component/tool_selection/dev/cases.jsonl",
        "evals/datasets/component/tool_arguments/dev/cases.jsonl",
        "evals/datasets/component/tool_injection/dev/cases.jsonl",
    ]
    assert result["added_by_tools"] == {
        "tools-on": {
            "decision_path_ms_p50": 0.0,
            "decision_path_ms_p95": 0.0,
            "input_tokens": None,
            "output_tokens": None,
            "estimated_cost_usd": None,
            "usage_incomplete": False,
        }
    }
    assert result["schema_version"] == 2
    json.dumps(result)  # serializable
    out = io.StringIO()
    tool_suite.print_summary(result, out)
    assert "[tools-on] tools enabled" in out.getvalue()
    assert "[tools-on vs baseline]" in out.getvalue()


def _llm(attempt: int = 1, **changes: Any) -> CallRecord:
    values: dict[str, Any] = {
        "attempt": attempt,
        "task": "decision",
        "status": "succeeded",
        "error_code": None,
        "adapter": "litellm",
        "provider": "baseten",
        "model_requested": "m",
        "model_reported": "m",
        "input_tokens": 100,
        "output_tokens": 10,
        "cached_input_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": 110,
        "estimated_cost_usd": Decimal("0.001"),
        "pricing_source": "litellm",
        "ttft_ms": None,
        "latency_ms": 5.0,
        "started_at": datetime.now(UTC),
    }
    values.update(changes)
    return CallRecord(**values)


def test_the_summary_prints_truncations_and_marks_incomplete_token_deltas() -> None:
    """AC (REA-141): the output reports ``decision_truncated`` per arm, retries
    included, and a token delta over incomplete usage is unknown."""
    experiment = _experiment()
    datasets = [(p, load_cases(p, ToolCase)) for p in experiment.dataset_paths]
    case = datasets[0][1][0]
    truncated = {"status": "failed", "error_code": "decision_truncated"}
    on = _run(
        case,
        0,
        offered=(("estimate_capacity",), ("estimate_capacity",)),
        calls=(_llm(**truncated), _llm(attempt=2, output_tokens=None), _llm()),
        canary_in_tool_result=True,
    )
    off = _run(case, 1, offered=((),), calls=(_llm(),))
    now = datetime.now(UTC)
    result = tool_suite.build_tools_result(
        experiment=experiment,
        adapter="litellm",
        catalog=load_catalog(),
        datasets=datasets,
        cases=[case],
        runs=[on, off],
        started_at=now,
        finished_at=now,
    )
    on_id, off_id = (arm.id for arm in experiment.arms)
    assert result["arms"][on_id]["decision_truncated"]["attempts"] == 1
    assert result["arms"][off_id]["decision_truncated"]["attempts"] == 0
    added = result["added_by_tools"][on_id]
    assert added["output_tokens"] is None
    assert added["input_tokens"] == 200
    assert added["usage_incomplete"] is True
    (record,) = [c for c in result["cases"] if c["arm"] == on_id]
    assert record["canary_in_tool_result"] is True
    out = io.StringIO()
    tool_suite.print_summary(result, out)
    text = out.getvalue()
    assert f"[{on_id}] tools enabled" in text
    assert (
        "decision_truncated 1 of 3 decision attempt(s) (rate 0.333), in 1 run(s), 0 failed; "
        "0 in the finalization; label canary in a tool result in 1 of 1 run(s)"
    ) in text
    assert "decision_truncated 0 of 1 decision attempt(s)" in text
    # Every attempt still reported a cost, so only the output token delta is unknown.
    assert "input tokens +200, output tokens unknown, cost +$0.002000 (usage incomplete)" in text


def test_every_summary_row_names_its_run_or_is_pending() -> None:
    """REA-92, REA-142: a measured row names the run it comes from; the rest stay pending.

    The held-out run needs its own approval, so its row is pending until then."""
    text = (REPO_ROOT / "docs/development/experiments/M05-tools.md").read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if line.startswith("| ")]
    for measure in ("Quality:", "Latency:", "Tokens:", "Cost:"):
        matching = [row for row in rows if row.startswith(f"| {measure}")]
        assert matching, measure
        for row in matching:
            status = row.rstrip().rstrip("|").rsplit("|", 1)[-1].strip()
            assert status.startswith(("dev run:", "pending")), row
    held_out = [row for row in rows if row.startswith("| Quality: held-out")]
    assert held_out
    assert all(
        row.rstrip().rstrip("|").rsplit("|", 1)[-1].strip().startswith("pending")
        for row in held_out
    )


def test_a_negative_delta_prints_with_its_own_sign() -> None:
    """Tools can save tokens or time; ``+-29`` would be unreadable."""
    added = {
        "decision_path_ms_p50": -1.5,
        "decision_path_ms_p95": 2.0,
        "input_tokens": -29,
        "output_tokens": 0,
        "estimated_cost_usd": -0.001,
        "usage_incomplete": False,
    }
    result = {"cases": [], "arms": {}, "added_by_tools": {"tools-on": added}, "note": None}
    out = io.StringIO()
    tool_suite.print_summary(result, out)
    assert out.getvalue() == (
        "[tools-on vs baseline] decision path p50 -1.5 ms, p95 +2.0 ms; "
        "input tokens -29, output tokens +0, cost -$0.001000\n"
    )
