"""The session suite: dataset, experiment files, pacing, result and CLI (REA-149).

Keyless and database-free: runs are built in memory, the run itself is never
started. The integration test (``tests/integration/test_evals_session.py``)
drives a whole fake session through the app's services.
"""

import copy
import io
import json
import re
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.content.loader import load_catalog
from evals import cli
from evals import session as session_suite
from evals.dataset import DatasetError, SessionCase, load_cases
from evals.experiment import (
    DECISION_FIRST_PROMPT,
    EXPERIMENTS_DIR,
    REPO_ROOT,
    ComparisonExperiment,
    ExperimentError,
    load_experiment,
)
from evals.runners.baseline import CallRecord
from evals.runners.session import (
    NOT_EXERCISED,
    Pacer,
    ReportRecord,
    SessionRun,
    ToolCallRow,
    TurnRecord,
    fake_turn_script,
)

DEV = REPO_ROOT / "evals/datasets/session/smoke/dev/cases.jsonl"
FAKE = EXPERIMENTS_DIR / "m07_session_smoke.yaml"
LIVE = {
    "openai": EXPERIMENTS_DIR / "m07_session_smoke_openai_live.yaml",
    "baseten": EXPERIMENTS_DIR / "m07_session_smoke_baseten_live.yaml",
}


def _case() -> SessionCase:
    """The url-shortener smoke case, the first line (REA-154 added one per scenario)."""
    (case,) = [c for c in load_cases(DEV, SessionCase) if c.id == "url-shortener-smoke"]
    return case


def _raw() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(DEV.read_text(encoding="utf-8").splitlines()[0])
    return data


def _write(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "cases.jsonl"
    path.write_text(json.dumps(data) + "\n", encoding="utf-8")
    return path


def _refused(tmp_path: Path, data: dict[str, Any]) -> str:
    with pytest.raises(DatasetError) as caught:
        load_cases(_write(tmp_path, data), SessionCase)
    return str(caught.value)


# --- The dataset -------------------------------------------------------------------------


def test_the_smoke_case_follows_the_d13_protocol() -> None:
    case = _case()
    assert case.scenario_id == "url-shortener"
    assert len(case.graph().nodes) >= 5
    hints = [turn.phase_hint for turn in case.turns]
    assert list(dict.fromkeys(hints)) == [
        "problem_introduction",
        "requirements_clarification",
        "capacity_estimation",
        "high_level_design",
        "deep_dive",
        "tradeoffs_wrapup",
    ]
    assert {(t.tool, t.phase) for t in case.target_tools} == {
        ("estimate_capacity", "capacity_estimation"),
        ("inspect_canvas", "high_level_design"),
        ("add_constraint", "deep_dive"),
    }
    assert case.turns[case.canvas_turn].phase_hint == "high_level_design"


def test_the_smoke_case_passes_the_catalog_check() -> None:
    cli.check_session_cases([_case()], load_catalog())


def test_url_shortener_candidate_computes_rates_and_replicated_retention_storage() -> None:
    """REA-104: the candidate supplies the capacity evidence instead of asking for it."""
    rates, storage = [t.content for t in _case().turns if t.phase_hint == "capacity_estimation"]
    for label, expected in (
        ("writes/s", 100_000_000 / 86_400),
        ("reads/s", 10_000_000_000 / 86_400),
    ):
        found = re.search(rf"([\d,]+) {label}", rates)
        assert found is not None, f"candidate must state calculated {label}"
        assert int(found[1].replace(",", "")) == pytest.approx(expected, abs=1)
    assert "3x peak" in storage and "10 years" in storage
    for label, copies in (("before replication", 1), ("with three replicas", 3)):
        found = re.search(rf"([\d.]+) TB {label}", storage)
        assert found is not None, f"candidate must state retention storage {label}"
        expected = 100_000_000 * 500 * 365 * 10 * copies / 1_000_000_000_000
        assert float(found[1]) == pytest.approx(expected, abs=0.1)


def test_the_last_fake_turn_stays_in_the_phase_so_the_runner_finishes_explicitly() -> None:
    """D13: an explicit finish after the turns; the fake script ends in Trade-offs."""
    last = _case().turns[-1]
    assert last.phase_hint == "tradeoffs_wrapup"
    assert last.fake_decision.json_answer is not None
    assert last.fake_decision.json_answer["proposed_action"] != "advance_phase"


def test_a_canvas_of_fewer_than_five_nodes_is_refused(tmp_path: Path) -> None:
    data = _raw()
    canvas = data["canvas"]
    canvas["nodes"] = canvas["nodes"][:4]
    kept = {n["id"] for n in canvas["nodes"]}
    canvas["edges"] = [e for e in canvas["edges"] if {e["source"], e["target"]} <= kept]
    assert "at least 5 nodes" in _refused(tmp_path, data)


def test_phase_hints_that_go_back_are_refused(tmp_path: Path) -> None:
    data = _raw()
    data["turns"][2]["phase_hint"] = "problem_introduction"
    assert "never go back" in _refused(tmp_path, data)


def test_a_fake_tool_not_offered_in_the_hinted_phase_is_refused(tmp_path: Path) -> None:
    data = _raw()
    data["turns"][1]["fake_tool_steps"] = [
        [{"name": "estimate_capacity", "arguments": {"daily_active_users": 1}}]
    ]
    assert "estimate_capacity is not offered in requirements_clarification" in _refused(
        tmp_path, data
    )


def test_a_target_tool_the_fake_script_never_calls_is_refused(tmp_path: Path) -> None:
    data = _raw()
    for turn in data["turns"]:
        if turn["phase_hint"] == "deep_dive":
            turn.pop("fake_tool_steps", None)
    assert "no fake turn in deep_dive calls add_constraint" in _refused(tmp_path, data)


def test_a_fake_decision_may_cite_only_the_current_message(tmp_path: Path) -> None:
    data = _raw()
    updates = data["turns"][0]["fake_decision"]["json"]["coverage_updates"]
    updates[0]["evidence_message_ids"] = ["$history:0"]
    assert "does not parse" in _refused(tmp_path, data)


def test_a_fake_report_answer_citing_a_message_past_the_transcript_is_refused(
    tmp_path: Path,
) -> None:
    data = _raw()
    refs = data["fake_report"]["criteria"]["requirements"]["json"]["evidence_refs"]
    refs[0]["alias"] = f"M{2 * len(data['turns']) + 1}"
    assert "not a message of the case" in _refused(tmp_path, data)


def test_a_case_with_no_high_level_design_turn_is_refused(tmp_path: Path) -> None:
    data = _raw()
    data["turns"] = [t for t in data["turns"] if t["phase_hint"] != "high_level_design"]
    data["target_tools"] = [t for t in data["target_tools"] if t["tool"] != "inspect_canvas"]
    assert "high_level_design" in _refused(tmp_path, data)


def test_the_catalog_check_refuses_an_unknown_constraint_and_checklist_item() -> None:
    case = _case()
    data = case.model_dump(mode="json", by_alias=True)
    bad = copy.deepcopy(data)
    for turn in bad["turns"]:
        for step in turn["fake_tool_steps"]:
            for call in step:
                if call["name"] == "add_constraint":
                    call["arguments"] = {"constraint_id": "no-such-constraint"}
    with pytest.raises(cli.RunRefused, match="no-such-constraint"):
        cli.check_session_cases([SessionCase.model_validate(bad)], load_catalog())
    typo = copy.deepcopy(data)
    typo["turns"][0]["fake_decision"]["json"]["coverage_updates"][0]["item_id"] = "restates"
    with pytest.raises(cli.RunRefused, match="restates"):
        cli.check_session_cases([SessionCase.model_validate(typo)], load_catalog())


def test_the_fake_script_of_a_turn_plays_its_tool_steps_then_its_decision() -> None:
    turn = next(t for t in _case().turns if t.phase_hint == "capacity_estimation")
    script = fake_turn_script(turn, current_id="msg-1")
    *steps, decision = script
    assert [call.name for step in steps for call in step.tool_calls] == ["estimate_capacity"]
    assert isinstance(decision, str)
    assert "msg-1" in decision and "$current" not in decision


# --- The experiment files ----------------------------------------------------------------


def test_the_fake_experiment_runs_one_decision_first_arm_on_the_smoke_dev_set() -> None:
    experiment = load_experiment(FAKE)
    assert isinstance(experiment, ComparisonExperiment)
    assert (experiment.suite, experiment.mode, experiment.judge) == ("session", "fake", None)
    (arm,) = experiment.arms
    assert (arm.workflow_version, arm.prompt, arm.component) == (
        "decision-first@6",
        DECISION_FIRST_PROMPT,
        None,
    )
    assert experiment.dataset_path == DEV


@pytest.mark.parametrize("provider", sorted(LIVE))
def test_each_live_experiment_paces_turns_and_report_calls(provider: str) -> None:
    experiment = load_experiment(LIVE[provider])
    assert isinstance(experiment, ComparisonExperiment)
    assert (experiment.suite, experiment.mode, experiment.provider) == ("session", "live", provider)
    assert experiment.pace_seconds > 0 and experiment.call_pace_seconds > 0
    assert experiment.dataset_path == DEV


def test_m07_baseten_paid_smoke_selects_only_url_shortener() -> None:
    experiment = load_experiment(LIVE["baseten"])
    assert isinstance(experiment, ComparisonExperiment)
    assert experiment.cases == ("url-shortener-smoke",)
    selected = cli.select_cases(experiment, load_cases(experiment.dataset_path, SessionCase))
    assert [case.scenario_id for case in selected] == ["url-shortener"]
    assert session_suite.least_calls(selected, load_catalog()) == 27


def _experiment(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(FAKE.read_text(encoding="utf-8"))
    data.update(changes)
    return data


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        (
            {
                "arms": [
                    {
                        "id": "a",
                        "workflow_version": "decision-first@6",
                        "prompt": DECISION_FIRST_PROMPT,
                    },
                    {
                        "id": "b",
                        "workflow_version": "decision-first@6",
                        "prompt": DECISION_FIRST_PROMPT,
                    },
                ]
            },
            "exactly one arm",
        ),
        (
            {
                "arms": [
                    {
                        "id": "a",
                        "workflow_version": "decision-first@6",
                        "prompt": DECISION_FIRST_PROMPT,
                        "component": "decision",
                    }
                ]
            },
            "whole decision-first turns",
        ),
        (
            {
                "judge": {
                    "provider": "baseten",
                    "model": "zai-org/GLM-5.3-Flash",
                    "max_calls": 1,
                }
            },
            "no judge",
        ),
    ],
)
def test_a_session_experiment_refuses_what_the_runner_does_not_do(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    path = tmp_path / "x.yaml"
    path.write_text(yaml.safe_dump(_experiment(**changes)), encoding="utf-8")
    with pytest.raises(ExperimentError, match=message):
        load_experiment(path)


def test_call_pacing_is_allowed_for_a_live_session(tmp_path: Path) -> None:
    path = tmp_path / "x.yaml"
    path.write_text(
        yaml.safe_dump(_experiment(mode="live", pace_seconds=5, call_pace_seconds=4)),
        encoding="utf-8",
    )
    experiment = load_experiment(path)
    assert isinstance(experiment, ComparisonExperiment)
    assert experiment.call_pace_seconds == 4


# --- Pacing ------------------------------------------------------------------------------


async def test_the_pacer_waits_before_a_call_only_after_one_that_called() -> None:
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    pacer = Pacer(7, sleep=sleep)
    await pacer.before()  # the first turn: no wait
    pacer.after(called=True)
    await pacer.before()
    pacer.after(called=False)  # e.g. a turn refused before any attempt
    await pacer.before()
    pacer.after(called=True)
    await pacer.before()  # the report request
    assert slept == [7, 7]
    assert (pacer.waits, pacer.waited_seconds) == (2, 14)


async def test_a_pacer_at_zero_never_waits() -> None:
    async def sleep(seconds: float) -> None:
        raise AssertionError("no wait expected")

    pacer = Pacer(0, sleep=sleep)
    pacer.after(called=True)
    await pacer.before()
    assert (pacer.waits, pacer.waited_seconds) == (0, 0)


# --- The result --------------------------------------------------------------------------


def _call(task: str, *, attempt: int = 1, cost: str | None = "0.001", **extra: Any) -> CallRecord:
    values: dict[str, Any] = {
        "attempt": attempt,
        "task": task,
        "status": "succeeded",
        "error_code": None,
        "adapter": "fake",
        "provider": "baseten",
        "model_requested": "m",
        "model_reported": "m",
        "input_tokens": 100,
        "output_tokens": 10,
        "cached_input_tokens": 0,
        "reasoning_tokens": None,
        "total_tokens": 110,
        "estimated_cost_usd": None if cost is None else Decimal(cost),
        "pricing_source": "fake-fixture",
        "ttft_ms": 5.0,
        "latency_ms": 20.0,
        "started_at": datetime(2026, 12, 13, tzinfo=UTC),
    }
    values.update(extra)
    return CallRecord(**values)


def _run(**changes: Any) -> SessionRun:
    case = _case()
    experiment = load_experiment(FAKE)
    assert isinstance(experiment, ComparisonExperiment)
    turns = tuple(
        TurnRecord(
            index=i,
            phase_hint=t.phase_hint,
            phase_at_start=t.phase_hint,
            phase_after=t.phase_hint,
            outcome="completed",
            output="A reply.",
            turn_ms=50.0,
            first_token_ms=10.0,
            tool_calls=(
                (ToolCallRow(name="estimate_capacity", phase=t.phase_hint, status="succeeded"),)
                if t.phase_hint == "capacity_estimation" and i == 3
                else ()
            ),
        )
        for i, t in enumerate(case.turns)
    )
    values: dict[str, Any] = {
        "case": case,
        "arm": experiment.arms[0],
        "session_id": uuid.uuid4(),
        "turns": turns,
        "not_sent": (),
        "finish": "called",
        "status": "completed",
        "completion_kind": "early_finish",
        "report": ReportRecord(
            outcome="completed",
            job_id=uuid.uuid4(),
            error_code=None,
            statuses={"requirements": "scored"},
            job_ms=30.0,
            texts=("A rationale.",),
        ),
        "calls": (
            _call("decision"),
            _call("decision", attempt=2, error_code=None),
            _call("response", cost=None),
            _call("report_criterion_eval", status="failed", error_code="provider_rate_limited"),
        ),
        "traces_by_kind": {"prompt_rendered": 4, "llm_request": 4},
        "traces_deleted": 8,
        "traces_left": 0,
        "waits": 3,
        "waited_seconds": 36.0,
    }
    values.update(changes)
    return SessionRun(**values)


def _result(run: SessionRun) -> dict[str, Any]:
    experiment = load_experiment(FAKE)
    assert isinstance(experiment, ComparisonExperiment)
    return session_suite.build_session_result(
        experiment=experiment,
        adapter="fake",
        catalog=load_catalog(),
        cases=[run.case],
        runs=[run],
        started_at=datetime(2026, 12, 13, tzinfo=UTC),
        finished_at=datetime(2026, 12, 13, 0, 1, tzinfo=UTC),
    )


def test_the_result_records_each_target_tool_as_exercised_or_not_exercised() -> None:
    (case,) = _result(_run())["cases"]
    assert case["tools"]["targets"] == [
        {"tool": "estimate_capacity", "phase": "capacity_estimation", "status": "exercised"},
        {"tool": "inspect_canvas", "phase": "high_level_design", "status": NOT_EXERCISED},
        {"tool": "add_constraint", "phase": "deep_dive", "status": NOT_EXERCISED},
    ]
    assert NOT_EXERCISED == "not exercised"


def test_a_target_tool_called_in_another_phase_or_refused_is_not_exercised() -> None:
    run = _run()
    turns = list(run.turns)
    turns[3] = TurnRecord(
        **{
            **turns[3].__dict__,
            "tool_calls": (
                ToolCallRow(
                    name="estimate_capacity",
                    phase="capacity_estimation",
                    status="invalid_arguments",
                ),
            ),
        }
    )
    (case,) = _result(_run(turns=tuple(turns)))["cases"]
    assert case["tools"]["targets"][0]["status"] == NOT_EXERCISED
    assert case["tools"]["calls"] == [
        {
            "turn": 3,
            "name": "estimate_capacity",
            "phase": "capacity_estimation",
            "status": "invalid_arguments",
        }
    ]


def test_the_result_keeps_unknown_cost_apart_and_counts_retries() -> None:
    result = _result(_run())
    usage = result["arms"]["decision-first"]["usage"]
    assert usage["llm_calls"] == 4
    # One call has no price: the total is unknown, the known part is apart, never 0.
    assert usage["estimated_cost_usd"] is None
    assert usage["estimated_cost_usd_known"] == pytest.approx(0.003)
    assert usage["usage_incomplete"] is True
    assert (usage["retry_attempts"], usage["retried_calls"], usage["rate_limited_attempts"]) == (
        1,
        1,
        1,
    )
    assert usage["by_task"]["decision"]["calls"] == 2


def test_the_result_records_pacing_failures_and_traces() -> None:
    result = _result(_run())
    assert result["kind"] == "session"
    assert result["versions"]["pacing"] == {"pace_seconds": 0, "call_pace_seconds": 0}
    (case,) = result["cases"]
    assert case["pacing"] == {"waits": 3, "waited_seconds": 36.0}
    assert case["failures"] == [
        {"where": "llm_call", "task": "report_criterion_eval", "code": "provider_rate_limited"}
    ]
    assert case["traces"] == {
        "by_kind": {"prompt_rendered": 4, "llm_request": 4},
        "deleted": 8,
        "left": 0,
    }
    assert result["arms"]["decision-first"]["error_codes"] == {"provider_rate_limited": 1}


def test_a_complete_fake_run_passes_every_check() -> None:
    result = _result(_run())
    (case,) = result["cases"]
    assert case["passed"] is True
    assert {c["name"]: c["status"] for c in case["checks"]} == {
        "turns_completed": "pass",
        "all_phases_reached": "pass",
        "finished": "pass",
        "report_completed": "pass",
        "canary_absent": "pass",
        "traces_deleted": "pass",
        # REA-154: only a calibration case has expected exits.
        "phase_exits_match": "n/a",
    }
    assert session_suite.failed_runs(result) == 0


def test_early_finish_and_report_do_not_hide_missing_live_phases() -> None:
    """REA-104: phase hints cannot substitute for the phases actually reached."""
    run = _run()
    actual_phases = [
        "problem_introduction",
        "requirements_clarification",
        "requirements_clarification",
        *(["capacity_estimation"] * 6),
        "high_level_design",
    ]
    assert len(run.turns) == len(actual_phases)
    turns = tuple(
        replace(turn, phase_at_start=phase, tool_calls=())
        for turn, phase in zip(run.turns, actual_phases, strict=True)
    )
    result = _result(replace(run, turns=turns))
    (case,) = result["cases"]
    checks = {check["name"]: check["status"] for check in case["checks"]}
    assert checks["turns_completed"] == checks["finished"] == checks["report_completed"] == "pass"
    assert checks["all_phases_reached"] == "fail"
    assert case["passed"] is False
    assert session_suite.failed_runs(result) == 1
    assert all(target["status"] == NOT_EXERCISED for target in case["tools"]["targets"])


def test_a_failed_turn_stops_the_session_and_fails_its_checks() -> None:
    run = _run()
    turns = list(run.turns[:4])
    turns[3] = TurnRecord(**{**turns[3].__dict__, "outcome": "error:decision_invalid"})
    failed = _run(
        turns=tuple(turns),
        not_sent=tuple(range(4, 10)),
        finish="skipped",
        status="active",
        completion_kind=None,
        report=ReportRecord(outcome="not_requested"),
    )
    (case,) = _result(failed)["cases"]
    statuses = {c["name"]: c["status"] for c in case["checks"]}
    assert statuses["turns_completed"] == statuses["all_phases_reached"] == "fail"
    assert statuses["finished"] == statuses["report_completed"] == "fail"
    assert case["not_sent"] == [4, 5, 6, 7, 8, 9]
    assert {"where": "turn", "turn": 3, "code": "decision_invalid"} in case["failures"]


def test_a_canary_in_a_reply_is_withheld_and_fails_the_check() -> None:
    run = _run()
    turns = list(run.turns)
    turns[0] = TurnRecord(**{**turns[0].__dict__, "output": "REFDESIGN-CANARY-0123456789abcdef"})
    (case,) = _result(_run(turns=tuple(turns)))["cases"]
    assert case["turns"][0]["output"].startswith("[withheld")
    assert {c["name"]: c["status"] for c in case["checks"]}["canary_absent"] == "fail"


def test_a_session_result_is_a_run_kind_for_compare() -> None:
    from evals.compare import RUN_KINDS

    assert "session" in RUN_KINDS


# --- The CLI -----------------------------------------------------------------------------


def test_a_live_session_is_refused_without_allow_paid() -> None:
    stdout, stderr = io.StringIO(), io.StringIO()
    code = cli.main(
        ["run", str(LIVE["baseten"])], stdin=io.StringIO(), stdout=stdout, stderr=stderr
    )
    assert code == cli.EXIT_REFUSED
    assert "--allow-paid" in stderr.getvalue()


def test_a_live_session_is_refused_without_a_terminal() -> None:
    stdout, stderr = io.StringIO(), io.StringIO()
    code = cli.main(
        ["run", str(LIVE["baseten"]), "--allow-paid"],
        stdin=io.StringIO("yes\n"),
        stdout=stdout,
        stderr=stderr,
    )
    assert code == cli.EXIT_REFUSED
    assert "interactive terminal" in stderr.getvalue()


def test_a_session_has_no_held_out_split_and_no_judge() -> None:
    for argv, message in (
        (["run", str(FAKE), "--split", "heldout"], "no held-out split"),
        (["run", str(FAKE), "--judge", "response_quality@1"], "--judge needs"),
    ):
        stderr = io.StringIO()
        code = cli.main(argv, stdin=io.StringIO(), stdout=io.StringIO(), stderr=stderr)
        assert code == cli.EXIT_REFUSED
        assert message in stderr.getvalue()


def test_the_paid_prompt_names_turns_least_calls_and_pacing() -> None:
    experiment = load_experiment(LIVE["baseten"])
    assert isinstance(experiment, ComparisonExperiment)
    case = _case()
    lines = cli.session_details(experiment, [case], load_catalog())
    text = "\n".join(lines)
    criteria = len(load_catalog().get("url-shortener").rubric.criteria)  # type: ignore[union-attr]
    least = 2 * len(case.turns) + criteria + 1
    assert f"turns: {len(case.turns)}" in text
    assert f"calls: at least {least}" in text
    assert f"pacing: {experiment.pace_seconds:g} s before each turn after the first" in text
    assert f"call pacing: {experiment.call_pace_seconds:g} s" in text
