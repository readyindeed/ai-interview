"""The session runner, keyless, on a real database (M07 D10, D13, A10; REA-149).

* The fake ``session/smoke`` case goes through every phase, the explicit finish
  and the explicit report, through the app's own services.
* Every call goes through the gateway and its capability check; tracing is
  switched on and off, and the session's traces deleted, through the service
  functions the debug routes use.
* The CLI run writes its result and makes no outbound call.
"""

import asyncio
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.loader import load_catalog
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
from evals.runners.session import SessionRun, run_session_case
from tests.integration.conftest import database_destination
from tests.integration.interview_fixtures import fake_mode
from tests.outbound_guard import GUARDED_MAIN

type Maker = async_sessionmaker[AsyncSession]

DEV = REPO_ROOT / "evals/datasets/session/smoke/dev/cases.jsonl"
EXPERIMENT = EXPERIMENTS_DIR / "m07_session_smoke.yaml"
PHASES = [
    "problem_introduction",
    "requirements_clarification",
    "capacity_estimation",
    "high_level_design",
    "deep_dive",
    "tradeoffs_wrapup",
]


def _experiment() -> ComparisonExperiment:
    experiment = load_experiment(EXPERIMENT)
    assert isinstance(experiment, ComparisonExperiment)
    return experiment


async def _run(sessionmaker: Maker, settings: Settings) -> SessionRun:
    (case,) = load_cases(DEV, SessionCase)
    experiment = _experiment()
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
    assert (arm["cases"], arm["passed"], arm["failed"]) == (1, 1, 0)
    usage = arm["usage"]
    for key in ("llm_calls", "retry_attempts", "retried_calls", "rate_limited_attempts"):
        assert isinstance(usage[key], int)
    assert usage["retry_attempts"] == 0
    (case,) = data["cases"]
    assert case["phases_reached"] == PHASES
    assert case["finish"] == "called" and case["report"]["outcome"] == "completed"
    assert case["traces"]["left"] == 0
    assert data["versions"]["pacing"] == {"pace_seconds": 0, "call_pace_seconds": 0}
    assert "exercised" in result.stdout
