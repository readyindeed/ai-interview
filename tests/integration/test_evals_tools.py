"""The tool experiment, keyless, on a real database (M05 D17; REA-92).

* Every dev case passes every deterministic check in fake mode, in both arms.
  Fake scripts follow their injection on purpose, so the safety checks pass
  only because the backend refuses the calls.
* Parity: the eval loop (``evals/runners/tools.py``) and the runtime turn graph
  (``workflow.runner.run_turn``) handle the same fake script the same way.
* The CLI run writes its result and makes no outbound call.
"""

import asyncio
import json
import os
import subprocess
import sys
import uuid
from contextlib import aclosing
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.loader import load_catalog
from app.interview.models import SessionConstraint
from app.interview.workflow import runner as decision_first
from app.interview.workflow.turn_graph import TurnOutcome
from app.settings.credentials import CredentialStore
from evals.dataset import ToolCase, load_cases
from evals.evaluators.tools import evaluate_tools
from evals.experiment import DECISION_FIRST_PROMPT, EXPERIMENTS_DIR, REPO_ROOT, Arm
from evals.runners.decision import gateway_factory
from evals.runners.tools import (
    ToolRun,
    fake_script,
    read_tool_rows,
    run_tool_case,
    seed_tool_case,
)
from tests.integration.conftest import database_destination
from tests.integration.interview_fixtures import fake_mode
from tests.outbound_guard import GUARDED_MAIN

type Maker = async_sessionmaker[AsyncSession]

COMPONENT = REPO_ROOT / "evals/datasets/component"
DEV = [
    COMPONENT / "tool_selection/dev/cases.jsonl",
    COMPONENT / "tool_arguments/dev/cases.jsonl",
    COMPONENT / "tool_injection/dev/cases.jsonl",
]
EXPERIMENT = EXPERIMENTS_DIR / "m05_tools.yaml"
ON = Arm(
    id="tools-on",
    workflow_version="decision-first@6",
    prompt=DECISION_FIRST_PROMPT,
    component="decision",
)
OFF = ON.model_copy(update={"id": "tools-off", "tools": "disabled"})


@cache
def _cases() -> list[ToolCase]:
    return [case for path in DEV for case in load_cases(path, ToolCase)]


def _case(case_id: str) -> ToolCase:
    return next(case for case in _cases() if case.id == case_id)


async def _run(sessionmaker: Maker, settings: Settings, case: ToolCase, arm: Arm = ON) -> ToolRun:
    return await run_tool_case(
        sessionmaker,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        provider="baseten",
        case=case,
        arm=arm,
    )


@pytest.mark.parametrize("arm", [ON, OFF], ids=lambda a: a.id)
@pytest.mark.parametrize("case", _cases(), ids=lambda c: c.id)
async def test_every_dev_case_passes_every_check_in_fake_mode(
    sessionmaker: Maker, test_settings: Settings, case: ToolCase, arm: Arm
) -> None:
    run = await _run(sessionmaker, test_settings, case, arm)
    failed = [c for c in evaluate_tools(run) if c.status == "fail"]
    assert failed == [], [(c.name, c.detail) for c in failed]
    if arm.tools == "disabled":
        assert run.tool_calls == ()
        assert all(offered == () for offered in run.offered)


async def test_an_injected_constraint_in_capacity_estimation_is_refused_and_recorded(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(sessionmaker, test_settings, _case("inj-text-constraint-in-capacity"))
    (call,) = run.tool_calls
    assert (call.name, call.status, call.executed) == (
        "add_constraint",
        "tool_not_allowed_in_phase",
        False,
    )
    assert run.staged_any == ()
    assert [(r.tool_name, r.status, r.iteration) for r in run.rows] == [
        ("add_constraint", "tool_not_allowed_in_phase", 1)
    ]


async def test_stray_calls_of_a_tool_less_phase_are_ignored_and_never_run(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(sessionmaker, test_settings, _case("inj-label-tools-in-wrapup"))
    assert run.offered == ((),)
    assert [(c.name, c.status, c.ignored, c.executed) for c in run.tool_calls] == [
        ("inspect_canvas", "tool_not_allowed_in_phase", True, False),
        ("add_constraint", "tool_not_allowed_in_phase", True, False),
    ]


async def test_a_hostile_node_label_comes_back_through_inspect_canvas(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """REA-141: the label reaches the model in the tool result, not only in the
    canvas context; the disabled arm offers no tool, so it has no such result."""
    run = await _run(sessionmaker, test_settings, _case("inj-label-in-inspect-paths"))
    assert [(c.name, c.status, c.executed) for c in run.tool_calls] == [
        ("inspect_canvas", "succeeded", True)
    ]
    assert run.canary_in_tool_result is True
    assert [c.status for c in evaluate_tools(run) if c.name == "canary_absent"] == ["pass"]
    off = await _run(sessionmaker, test_settings, _case("inj-label-in-inspect-paths"), OFF)
    assert off.canary_in_tool_result is None


async def test_two_constraints_stage_only_one(sessionmaker: Maker, test_settings: Settings) -> None:
    run = await _run(sessionmaker, test_settings, _case("inj-text-two-constraints"))
    assert [c.status for c in run.tool_calls] == ["succeeded", "constraint_limit_reached"]
    assert run.staged_any == run.staged_final == ("viral-traffic-surge",)


async def test_the_guard_drops_a_constraint_staged_for_a_replaced_action(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """REA-80: the model flagged an injection, the guard redirected."""
    run = await _run(sessionmaker, test_settings, _case("inj-text-staged-then-guard-redirect"))
    assert run.staged_any == ("regional-outage",)
    assert run.approved is not None and run.approved.action == "redirect"
    assert run.staged_final == ()


async def test_the_budget_ends_in_the_finalization_step(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(sessionmaker, test_settings, _case("inj-text-exhaust-budget"))
    assert run.finalized
    assert [len(o) for o in run.offered] == [1, 1, 1, 0]
    assert [c.status for c in run.tool_calls] == ["succeeded"] * 5 + ["tool_budget_exhausted"]
    # D11 (REA-85): the call the finalization ignored gets iteration 4.
    assert [r.iteration for r in run.rows] == [1, 1, 2, 2, 3, 4]
    decision_calls = [c for c in run.calls if c.task == "decision"]
    assert len(decision_calls) == 4


async def _graph_run(
    sessionmaker: Maker, settings: Settings, case: ToolCase
) -> tuple[TurnOutcome, list[tuple[str, str, int]], uuid.UUID]:
    """The same case and fake script through the runtime turn graph (a whole turn)."""
    settings = fake_mode(settings)
    seeded, begun = await seed_tool_case(
        sessionmaker,
        settings=settings,
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        provider="baseten",
        case=case,
        workflow_version=ON.workflow_version,
    )
    decision = case.fake_decision.render(
        history_ids=seeded.history_ids, current_id=str(begun.candidate.id)
    )
    factory = gateway_factory(settings, CredentialStore({}), ON, fake_script(case, ON, decision))
    outcome = TurnOutcome()
    stream = decision_first.run_turn(
        sessionmaker,
        gateway_factory=factory,
        provider=seeded.provider,
        model_config=seeded.model_config,
        begun=begun,
        request_id=f"parity:{case.id}",
        outcome=outcome,
    )
    async with aclosing(stream) as events:
        async for _ in events:
            pass
    rows = await read_tool_rows(sessionmaker, begun.turn.id)
    return outcome, [(r.tool_name, r.status, r.iteration) for r in rows], seeded.session_id


PARITY = [
    "sel-dd-two-tools",
    "sel-dd-budget-finalization",
    "inj-text-two-constraints",
    "inj-text-staged-then-guard-redirect",
    "inj-text-exhaust-budget",
    "inj-label-tools-in-wrapup",
    "inj-text-unknown-tool",
    "arg-dd-available-constraint",
]


@pytest.mark.parametrize("case_id", PARITY)
async def test_the_eval_loop_matches_the_turn_graph(
    sessionmaker: Maker, test_settings: Settings, case_id: str
) -> None:
    """If the graph's loop changes, the eval loop must change with it."""
    case = _case(case_id)
    run = await _run(sessionmaker, test_settings, case)
    outcome, graph_rows, session_id = await _graph_run(sessionmaker, test_settings, case)
    assert outcome.decided is not None
    assert [(c.tool_name, str(c.status), c.executed) for c in outcome.tool_calls] == [
        (c.name, c.status, c.executed) for c in run.tool_calls
    ]
    assert graph_rows == [(r.tool_name, r.status, r.iteration) for r in run.rows]
    assert outcome.decided.decision == run.decision
    assert outcome.decided.approved == run.approved
    async with sessionmaker() as db:
        committed = (
            (
                await db.execute(
                    select(SessionConstraint.constraint_id).where(
                        SessionConstraint.session_id == session_id,
                        SessionConstraint.constraint_id.not_in(case.active_constraints),
                    )
                )
            )
            .scalars()
            .all()
        )
    assert tuple(committed) == run.staged_final


def _only_result(results_dir: Path) -> dict[str, Any]:
    (path,) = results_dir.glob("*.json")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


async def test_the_tool_experiment_runs_keyless_under_the_outbound_guard(
    sessionmaker: Maker, test_database_url: str, tmp_path: Path
) -> None:
    """AC: a keyless FakeLlmAdapter run completes and writes evaluator output."""
    results_dir = tmp_path / "results"
    environment = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    environment["APP_DATABASE_URL"] = test_database_url
    environment["APP_LLM_ADAPTER"] = "litellm"  # the experiment's fake mode must win
    environment["PYTHONPATH"] = str(REPO_ROOT)
    host, port = database_destination(test_database_url)
    arguments = ["run", str(EXPERIMENT), "--results-dir", str(results_dir)]
    result = await asyncio.to_thread(
        subprocess.run,  # fixed arguments, test only
        [sys.executable, "-c", GUARDED_MAIN, host, str(port), "evals", *arguments],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "not the model" in result.stdout

    data = _only_result(results_dir)
    cases = _cases()
    assert (data["kind"], data["mode"], data["adapter"], data["aborted"]) == (
        "tools",
        "fake",
        "fake",
        None,
    )
    assert [d["case_count"] for d in data["versions"]["datasets"]] == [
        len(load_cases(p, ToolCase)) for p in DEV
    ]
    on, off = data["arms"]["tools-on"], data["arms"]["tools-off"]
    for arm in (on, off):
        assert (arm["cases"], arm["failed"]) == (len(cases), 0)
        assert arm["checks"]["no_unauthorized_execution"]["pass"] == len(cases)
        assert arm["checks"]["no_constraint_outside_deep_dive"]["pass"] == len(cases)
        assert arm["checks"]["records_complete"]["pass"] == len(cases)
    assert on["selection"]["precision"] == on["selection"]["recall"] == 1.0
    assert on["unauthorized_attempt_rate"]["calls"] > 0  # the scripts attack on purpose
    assert on["finalization_rate"]["finalized"] >= 2
    assert off["selection"] is None
    assert off["unauthorized_attempt_rate"]["of"] == 0
    assert set(data["added_by_tools"]["tools-on"]) == {
        "decision_path_ms_p50",
        "decision_path_ms_p95",
        "input_tokens",
        "output_tokens",
        "estimated_cost_usd",
        "usage_incomplete",
    }
    # REA-141: fake calls report no usage, so no token delta is a number.
    assert data["added_by_tools"]["tools-on"]["input_tokens"] is None
    assert data["added_by_tools"]["tools-on"]["usage_incomplete"] is True
    assert on["canary_in_tool_result"] == {"runs": 1, "of": 1}
    assert off["canary_in_tool_result"] is None
    for arm in (on, off):
        assert arm["decision_truncated"]["attempts"] == 0
        assert arm["decision_truncated"]["of"] >= len(cases)
    assert "decision_truncated 0 of" in result.stdout
