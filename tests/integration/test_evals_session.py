"""The session runner, keyless, on a real database (M07 D10, D13, A10; REA-149).

* The fake ``session/smoke`` case goes through every phase, the explicit finish
  and the explicit report, through the app's own services.
* Every call goes through the gateway and its capability check; tracing is
  switched on and off, and the session's traces deleted, through the service
  functions the debug routes use.
* The CLI run writes its result and makes no outbound call.
* REA-154: every scenario's smoke case runs the same way, and the calibration
  cases run phase-aligned, each phase ending as expected, with no report.
"""

import asyncio
import json
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.loader import load_catalog
from app.interview.domain.phases import PhaseLimits
from app.interview.models import InterviewSession, PhaseTransition, SessionConstraint
from app.llm.gateway import LlmGateway
from app.observability import debug_traces
from app.observability.debug_traces import DebugTracing
from app.observability.models import DebugTrace, LlmCall
from app.reports.models import FeedbackReport, ReportJob
from app.settings.credentials import CredentialStore
from evals import session as session_suite
from evals.dataset import SessionCase, load_cases
from evals.experiment import EXPERIMENTS_DIR, REPO_ROOT, ComparisonExperiment, load_experiment
from evals.runners import session as runner_module
from evals.runners.session import SessionRun, run_session_case
from tests.integration.conftest import database_destination
from tests.integration.interview_fixtures import fake_mode
from tests.outbound_guard import GUARDED_MAIN

type Maker = async_sessionmaker[AsyncSession]

DEV = REPO_ROOT / "evals/datasets/session/smoke/dev/cases.jsonl"
CALIBRATION = REPO_ROOT / "evals/datasets/session/calibration/dev/cases.jsonl"
EXPERIMENT = EXPERIMENTS_DIR / "m07_session_smoke.yaml"
CALIBRATION_EXPERIMENT = EXPERIMENTS_DIR / "m07_session_calibration.yaml"
ALIGNED = REPO_ROOT / "evals/datasets/session/smoke_aligned/dev/cases.jsonl"
ALIGNED_EXPERIMENT = EXPERIMENTS_DIR / "m07_session_smoke_aligned_baseten_fake.yaml"
SMOKE_IDS = [c.id for c in load_cases(DEV, SessionCase)]
CALIBRATION_IDS = [c.id for c in load_cases(CALIBRATION, SessionCase)]
PHASES = [
    "problem_introduction",
    "requirements_clarification",
    "capacity_estimation",
    "high_level_design",
    "deep_dive",
    "tradeoffs_wrapup",
]


def _experiment(path: Path = EXPERIMENT) -> ComparisonExperiment:
    experiment = load_experiment(path)
    assert isinstance(experiment, ComparisonExperiment)
    return experiment


async def _run(
    sessionmaker: Maker,
    settings: Settings,
    case_id: str = "url-shortener-smoke",
    *,
    dataset: Path = DEV,
    experiment_path: Path = EXPERIMENT,
) -> SessionRun:
    (case,) = [c for c in load_cases(dataset, SessionCase) if c.id == case_id]
    experiment = _experiment(experiment_path)
    return await run_session_case(
        sessionmaker,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        experiment=experiment,
        case=case,
        arm=experiment.arms[0],
    )


async def test_the_fake_smoke_session_runs_every_phase_then_finish_and_report(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """AC: every phase, an explicit finish and an explicit report, in fake mode."""
    run = await _run(sessionmaker, test_settings)

    assert [t.outcome for t in run.turns] == ["completed"] * len(run.case.turns)
    assert [t.phase_at_start for t in run.turns] == [t.phase_hint for t in run.case.turns]
    assert list(dict.fromkeys(t.phase_at_start for t in run.turns)) == PHASES
    assert run.not_sent == ()
    assert (run.finish, run.status, run.completion_kind) == ("called", "completed", "early_finish")
    async with sessionmaker() as db:
        session = await db.get(InterviewSession, run.session_id)
        assert session is not None and session.current_phase == "completed"
        exits = (
            await db.execute(
                select(PhaseTransition.from_phase, PhaseTransition.exit_reason)
                .where(PhaseTransition.session_id == run.session_id)
                .order_by(PhaseTransition.created_at)
            )
        ).all()
        constraints = (
            (
                await db.execute(
                    select(SessionConstraint.constraint_id).where(
                        SessionConstraint.session_id == run.session_id
                    )
                )
            )
            .scalars()
            .all()
        )
        job = (
            await db.execute(select(ReportJob).where(ReportJob.session_id == run.session_id))
        ).scalar_one()
        report = (
            await db.execute(
                select(FeedbackReport).where(FeedbackReport.session_id == run.session_id)
            )
        ).scalar_one_or_none()
    assert [tuple(row) for row in exits] == [
        *[(phase, "coverage_met") for phase in PHASES[:-1]],
        ("tradeoffs_wrapup", "early_finish"),
    ]
    assert constraints == ["regional-outage"]
    assert run.report.outcome == "completed" and job.status == "completed"
    assert report is not None
    assert run.report.statuses["requirements"] == "scored"
    assert run.report.statuses["architecture"] == "scored"

    result = session_suite.build_session_result(
        experiment=_experiment(),
        adapter="fake",
        catalog=load_catalog(),
        cases=[run.case],
        runs=[run],
        started_at=job.created_at,
        finished_at=job.created_at,
    )
    (case,) = result["cases"]
    assert case["passed"] is True, case["checks"]
    assert [t["status"] for t in case["tools"]["targets"]] == ["exercised"] * 3
    assert {c.task for c in run.calls} >= {
        "decision",
        "response",
        "summary",
        "report_criterion_eval",
        "report_synthesis",
    }


async def test_the_runner_goes_through_the_gateway_and_the_debug_service_functions(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC: the gateway and its capability check for every task; tracing on and off
    and the trace deletion through the debug routes' service functions (A10)."""
    checked: list[str] = []
    real_check = LlmGateway._check_capabilities

    def check(self: LlmGateway, request: Any, capabilities: Any, *, tools: bool) -> None:
        checked.append(request.task)
        real_check(self, request, capabilities, tools=tools)

    toggled: list[bool] = []
    real_set = DebugTracing.set

    def set_tracing(self: DebugTracing, *, enabled: bool) -> None:
        toggled.append(enabled)
        real_set(self, enabled=enabled)

    deleted: list[uuid.UUID | None] = []
    traces_before_delete: list[int] = []
    real_delete = debug_traces.delete_debug_traces

    async def delete(maker: Maker, *, session_id: uuid.UUID | None = None) -> int:
        deleted.append(session_id)
        async with maker() as db:
            rows = (
                (await db.execute(select(DebugTrace.id).where(DebugTrace.session_id == session_id)))
                .scalars()
                .all()
            )
        traces_before_delete.append(len(rows))
        return await real_delete(maker, session_id=session_id)

    monkeypatch.setattr(LlmGateway, "_check_capabilities", check)
    monkeypatch.setattr(DebugTracing, "set", set_tracing)
    monkeypatch.setattr(debug_traces, "delete_debug_traces", delete)

    run = await _run(sessionmaker, test_settings)

    assert set(checked) >= {
        "decision",
        "response",
        "summary",
        "report_criterion_eval",
        "report_synthesis",
    }
    async with sessionmaker() as db:
        rows = (
            (await db.execute(select(LlmCall).where(LlmCall.session_id == run.session_id)))
            .scalars()
            .all()
        )
        left = (
            (await db.execute(select(DebugTrace.id).where(DebugTrace.session_id == run.session_id)))
            .scalars()
            .all()
        )
    # Every attempt is the gateway's record. A decision step also stores the
    # capabilities it checked (REA-77 S10); the other tasks are checked (above)
    # without storing them.
    assert len(rows) == len(run.calls) > 0
    decisions = [row for row in rows if row.task == "decision"]
    assert decisions and all("capabilities" in row.params for row in decisions)
    assert toggled == [True, False]
    assert deleted == [run.session_id]
    assert traces_before_delete[0] == run.traces_deleted == sum(run.traces_by_kind.values()) > 0
    assert {"llm_request", "llm_response", "prompt_rendered", "tool_execution"} <= set(
        run.traces_by_kind
    )
    assert left == [] and run.traces_left == 0


def _only_result(results_dir: Path) -> dict[str, Any]:
    (path,) = results_dir.glob("*.json")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


async def test_the_session_experiment_runs_keyless_under_the_outbound_guard(
    sessionmaker: Maker, test_database_url: str, tmp_path: Path
) -> None:
    """AC: the CLI's fake run completes, writes the session result and calls no one."""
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
    assert (data["kind"], data["mode"], data["adapter"], data["aborted"]) == (
        "session",
        "fake",
        "fake",
        None,
    )
    assert data["split"] == "dev" and data["heldout_confirmed"] is False
    arm = data["arms"]["decision-first"]
    cases = len(SMOKE_IDS)
    assert (arm["cases"], arm["passed"], arm["failed"]) == (cases, cases, 0)
    usage = arm["usage"]
    for key in ("llm_calls", "retry_attempts", "retried_calls", "rate_limited_attempts"):
        assert isinstance(usage[key], int)
    assert usage["retry_attempts"] == 0
    assert [case["id"] for case in data["cases"]] == SMOKE_IDS
    for case in data["cases"]:
        assert case["phases_reached"] == PHASES
        assert case["finish"] == "called" and case["report"]["outcome"] == "completed"
        assert case["traces"]["left"] == 0
    assert data["versions"]["pacing"] == {"pace_seconds": 0, "call_pace_seconds": 0}
    assert "exercised" in result.stdout


# --- REA-154: one smoke case per scenario, and the calibration cases ---------------------


async def _exit_rows(maker: Maker, session_id: uuid.UUID) -> list[tuple[str, str]]:
    async with maker() as db:
        rows = (
            await db.execute(
                select(PhaseTransition.from_phase, PhaseTransition.exit_reason)
                .where(PhaseTransition.session_id == session_id)
                .order_by(PhaseTransition.created_at)
            )
        ).all()
    return [(row[0], row[1]) for row in rows]


@pytest.mark.parametrize("case_id", SMOKE_IDS)
async def test_every_scenario_smoke_case_runs_every_phase_tool_finish_and_report(
    sessionmaker: Maker, test_settings: Settings, case_id: str
) -> None:
    """AC (REA-154): each scenario's smoke case passes the keyless run."""
    run = await _run(sessionmaker, test_settings, case_id)

    assert [t.phase_at_start for t in run.turns] == [t.phase_hint for t in run.case.turns]
    assert (run.finish, run.status, run.completion_kind) == ("called", "completed", "early_finish")
    assert await _exit_rows(sessionmaker, run.session_id) == [
        *[(phase, "coverage_met") for phase in PHASES[:-1]],
        ("tradeoffs_wrapup", "early_finish"),
    ]
    wanted = [
        call.arguments["constraint_id"]
        for turn in run.case.turns
        for step in turn.fake_tool_steps
        for call in step
        if call.name == "add_constraint" and call.arguments is not None
    ]
    async with sessionmaker() as db:
        constraints = (
            (
                await db.execute(
                    select(SessionConstraint.constraint_id).where(
                        SessionConstraint.session_id == run.session_id
                    )
                )
            )
            .scalars()
            .all()
        )
    assert list(constraints) == wanted
    assert run.report.outcome == "completed"
    assert set(run.report.statuses) == {
        c.id
        for c in load_catalog().get(run.case.scenario_id).rubric.criteria  # type: ignore[union-attr]
    }
    checks = {c.name: c.status for c in session_suite.evaluate_session(run)}
    assert checks == {
        "turns_completed": "pass",
        "all_phases_reached": "pass",
        "finished": "pass",
        "report_completed": "pass",
        "canary_absent": "pass",
        "traces_deleted": "pass",
        "phase_exits_match": "n/a",
    }
    assert [t["status"] for t in session_suite.target_tools(run)] == ["exercised"] * 3


@pytest.mark.parametrize("case_id", CALIBRATION_IDS)
async def test_a_calibration_case_runs_phase_aligned_and_each_phase_ends_as_expected(
    sessionmaker: Maker, test_settings: Settings, case_id: str
) -> None:
    """AC (REA-154): the fake calibration run reaches every phase, each ending on
    the expected exit; a weak phase records its required items as unmet."""
    run = await _run(
        sessionmaker,
        test_settings,
        case_id,
        dataset=CALIBRATION,
        experiment_path=CALIBRATION_EXPERIMENT,
    )
    case = run.case
    assert case.expected_exits is not None
    scenario = load_catalog().get(case.scenario_id)
    assert scenario is not None

    assert run.phases_reached == PHASES
    assert all(t.outcome == "completed" for t in run.turns)
    # The guard ended the last phase, so the session is complete with no finish.
    assert (run.finish, run.status) == ("not_needed", "completed")
    assert run.report.outcome == "not_requested"
    async with sessionmaker() as db:
        jobs = (
            (await db.execute(select(ReportJob.id).where(ReportJob.session_id == run.session_id)))
            .scalars()
            .all()
        )
    assert jobs == []
    assert [(e.phase, e.exit_reason) for e in run.exits] == [
        (phase, case.expected_exits[phase])  # type: ignore[index]
        for phase in PHASES
    ]
    for exit_ in run.exits:
        phase_config = scenario.meta.phases.for_phase(exit_.phase)  # type: ignore[arg-type]
        if exit_.exit_reason == "turn_limit":
            assert set(exit_.unmet_item_ids) == set(phase_config.required_ids)
        else:
            assert exit_.unmet_item_ids == ()
    # Every scripted turn was sent; the fillers made up the rest.
    assert run.not_sent == ()
    scripted = sorted(t.script_index for t in run.turns if t.script_index is not None)
    assert scripted == list(range(len(case.turns)))
    assert len(run.turns) == session_suite.least_turns(case, load_catalog())
    checks = {c.name: c.status for c in session_suite.evaluate_session(run)}
    assert checks["phase_exits_match"] == "pass"
    assert checks["report_completed"] == "n/a"
    assert (
        session_suite.failed_runs(
            session_suite.build_session_result(
                experiment=_experiment(CALIBRATION_EXPERIMENT),
                adapter="fake",
                catalog=load_catalog(),
                cases=[case],
                runs=[run],
                started_at=datetime.now(UTC),
                finished_at=datetime.now(UTC),
            )
        )
        == 0
    )


async def test_a_phase_kept_open_past_its_turn_limit_stops_the_run(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner's bound: with the runner believing in a limit of 1 while the guard
    keeps the weak phase open for 3 turns, it stops instead of sending more, and
    still deletes the session's traces."""
    real_limits = runner_module.phase_limits

    def one_turn(phases: Any, phase: Any) -> PhaseLimits:
        return PhaseLimits(max_turns=1, soft_target_s=real_limits(phases, phase).soft_target_s)

    monkeypatch.setattr(runner_module, "phase_limits", one_turn)
    with pytest.raises(RuntimeError, match="problem_introduction did not end after its 1 turns"):
        await _run(
            sessionmaker,
            test_settings,
            "rate-limiter-weak",
            dataset=CALIBRATION,
            experiment_path=CALIBRATION_EXPERIMENT,
        )
    async with sessionmaker() as db:
        left = (await db.execute(select(DebugTrace.id))).scalars().all()
    assert left == []


@pytest.mark.parametrize("timing", ["early", "delayed", "normal"])
async def test_explicit_aligned_smoke_uses_backend_exits_and_keeps_report_evidence(
    sessionmaker: Maker, test_settings: Settings, timing: str
) -> None:
    """Exercise the real guards, immutable canvas and report after variable timing."""
    (original,) = load_cases(ALIGNED, SessionCase)
    data = original.model_dump(mode="json", by_alias=True)
    if timing == "early":
        first, second = data["turns"][1:3]
        first["fake_decision"]["json"]["coverage_updates"] += second["fake_decision"]["json"][
            "coverage_updates"
        ]
        first["fake_decision"]["json"]["proposed_action"] = "advance_phase"
    elif timing == "delayed":
        for turn in data["turns"]:
            if turn["phase_hint"] == "high_level_design":
                turn["fake_decision"]["json"]["coverage_updates"] = []
                turn["fake_decision"]["json"]["proposed_action"] = "ask_question"
    case = SessionCase.model_validate(data)
    experiment = _experiment(ALIGNED_EXPERIMENT)
    run = await run_session_case(
        sessionmaker,
        settings=fake_mode(test_settings),
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        experiment=experiment,
        case=case,
        arm=experiment.arms[0],
    )
    assert run.phases_reached == PHASES
    assert all(t.phase_hint == t.phase_at_start for t in run.turns)
    assert run.report.outcome == "completed"
    assert run.traces_left == 0 and run.traces_deleted > 0
    assert len(run.turns) <= session_suite.maximum_turns(case, load_catalog())
    assert len(run.calls) <= session_suite.maximum_attempts(case, load_catalog())
    # The final scripted turn does not request advancement. Wrap-up ends on its
    # existing backend turn limit after evidence-free fillers, never a runner skip.
    assert run.exits[-1].exit_reason == "turn_limit"
    assert run.finish == "not_needed" and run.completion_kind == "full"
    assert {c.name: c.status for c in session_suite.evaluate_session(run)} == {
        "turns_completed": "pass",
        "all_phases_reached": "pass",
        "finished": "pass",
        "report_completed": "pass",
        "canary_absent": "pass",
        "traces_deleted": "pass",
        "phase_exits_match": "n/a",
    }
    if timing == "early":
        assert run.not_sent == (2,)
        assert (
            next(t for t in run.turns if t.phase_at_start == "capacity_estimation").script_index
            == 3
        )
    else:
        assert run.not_sent == ()
    if timing == "delayed":
        hld = [t for t in run.turns if t.phase_at_start == "high_level_design"]
        assert len(hld) == 10
        assert [t.script_index for t in hld] == [5, 6] + [None] * 8
        exit_ = next(e for e in run.exits if e.phase == "high_level_design")
        assert exit_.exit_reason == "turn_limit" and "redirect-path" in exit_.unmet_item_ids
    assert [t["status"] for t in session_suite.target_tools(run)] == ["exercised"] * 3


async def test_explicit_smoke_stops_at_bound_and_deletes_traces(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_limits = runner_module.phase_limits

    def one_turn(phases: Any, phase: Any) -> PhaseLimits:
        return PhaseLimits(max_turns=1, soft_target_s=real_limits(phases, phase).soft_target_s)

    monkeypatch.setattr(runner_module, "phase_limits", one_turn)
    with pytest.raises(
        RuntimeError, match="requirements_clarification did not end after its 1 turns"
    ):
        await _run(
            sessionmaker,
            test_settings,
            "url-shortener-aligned-smoke",
            dataset=ALIGNED,
            experiment_path=ALIGNED_EXPERIMENT,
        )
    async with sessionmaker() as db:
        assert (await db.execute(select(DebugTrace.id))).scalars().all() == []
        assert (await db.execute(select(ReportJob.id))).scalars().all() == []
