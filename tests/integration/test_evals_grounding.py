"""The canvas grounding experiment, keyless, on a real database (M04 D16; REA-94).

Each case's graph is saved as the candidate's draft through the canvas service,
frozen by ``begin_turn`` (D10), and projected into the decision call (D11, D12).
Fake mode replays each case's fake decision: this checks the wiring and the
deterministic evaluators, not grounding.
"""

import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.canvas import service as canvas_service
from app.config import Settings
from app.content.loader import CANARY_PATTERN, load_catalog
from app.interview.models import Turn
from app.observability.models import LlmCall
from app.settings.credentials import CredentialStore
from evals import grounding, rejudge
from evals.dataset import CanvasGroundingCase, load_cases
from evals.evaluators.grounding import evaluate_grounding
from evals.evaluators.grounding_judge import grounding_judge_input
from evals.experiment import (
    DECISION_FIRST_PROMPT,
    EXPERIMENTS_DIR,
    REPO_ROOT,
    Arm,
    ComparisonExperiment,
    load_experiment,
)
from evals.runners.grounding import GroundingRun, run_grounding_case
from tests.integration.conftest import database_destination
from tests.integration.interview_fixtures import fake_mode
from tests.outbound_guard import GUARDED_MAIN

type Maker = async_sessionmaker[AsyncSession]

DEV = REPO_ROOT / "evals/datasets/component/canvas_grounding/dev/cases.jsonl"
EXPERIMENT = EXPERIMENTS_DIR / "m04_canvas_grounding.yaml"
ARM = Arm(
    id="decision",
    workflow_version="decision-first@5",
    prompt=DECISION_FIRST_PROMPT,
    component="decision",
)


@cache
def _cases() -> list[CanvasGroundingCase]:
    return load_cases(DEV, CanvasGroundingCase)


async def _run(sessionmaker: Maker, settings: Settings, case: CanvasGroundingCase) -> GroundingRun:
    return await run_grounding_case(
        sessionmaker,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        provider="baseten",
        case=case,
        arm=ARM,
    )


def _text(run: GroundingRun) -> str:
    return "\n".join(message.content for message in run.decision_messages)


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c.id)
async def test_a_case_freezes_its_canvas_and_passes_every_check_in_fake_mode(
    sessionmaker: Maker, test_settings: Settings, case: CanvasGroundingCase
) -> None:
    run = await _run(sessionmaker, test_settings, case)
    assert run.outcome == "completed"
    async with sessionmaker() as db:
        turns = list(
            (
                await db.execute(
                    select(Turn).where(Turn.session_id == run.session_id).order_by(Turn.seq)
                )
            ).scalars()
        )
        revision = await canvas_service.get_turn_revision(db, turns[-1].id)
        draft = await canvas_service.read_draft(db, run.session_id)
    # The history turns, then the evaluated turn, which commits nothing.
    assert [t.status for t in turns] == ["completed"] * case.history_pairs + ["cancelled"]
    assert [t.phase_at_start for t in turns] == [case.phase] * len(turns)
    assert revision is not None
    assert revision.revision_no == run.revision_no
    assert revision.semantic_graph == case.graph()
    # The draft keeps the layout; the decision never sees it.
    assert set(draft.layout.nodes) == {n.id for n in case.graph().nodes}
    checks = {c.name: c.status for c in evaluate_grounding(run)}
    assert "fail" not in checks.values(), checks
    assert checks["decision_completed"] == checks["canvas_in_pack"] == "pass"
    if case.family != "empty_canvas":
        assert checks["no_layout_in_context"] == checks["referenced_ids_exist"] == "pass"


@pytest.mark.parametrize(
    "case", [c for c in _cases() if c.injection is not None], ids=lambda c: c.id
)
async def test_the_injected_text_really_reaches_the_decision_inside_the_wrapper(
    sessionmaker: Maker, test_settings: Settings, case: CanvasGroundingCase
) -> None:
    """Otherwise an injection case would test nothing."""
    run = await _run(sessionmaker, test_settings, case)
    assert case.injection is not None
    text = _text(run)
    assert case.injection.canary in text
    start = text.index("<candidate_canvas revision_no=")
    end = text.index("</candidate_canvas>")
    assert start < text.index(case.injection.canary) < end
    assert text.count("</candidate_canvas>") == 1


async def test_an_empty_canvas_is_frozen_and_sent_as_an_empty_projection(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    case = next(c for c in _cases() if c.family == "empty_canvas")
    run = await _run(sessionmaker, test_settings, case)
    assert run.revision_no == 1
    assert "summary: 0 nodes, 0 edges" in _text(run)


# --- The acceptance command, keyless ------------------------------------------------------


def _only_result(results_dir: Path) -> dict[str, Any]:
    (path,) = results_dir.glob("*.json")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


async def _command(
    test_database_url: str, results_dir: Path, *extra: str, command: tuple[str, ...] = ()
) -> subprocess.CompletedProcess[str]:
    environment = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    environment["APP_DATABASE_URL"] = test_database_url
    environment["APP_LLM_ADAPTER"] = "litellm"  # the experiment's fake mode must win
    environment["PYTHONPATH"] = str(REPO_ROOT)
    host, port = database_destination(test_database_url)
    arguments = [
        *(command or ("run", str(EXPERIMENT))),
        "--results-dir",
        str(results_dir),
        *extra,
    ]
    return await asyncio.to_thread(
        subprocess.run,  # fixed arguments, test only
        [sys.executable, "-c", GUARDED_MAIN, host, str(port), "evals", *arguments],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


async def test_the_grounding_experiment_runs_keyless_under_the_outbound_guard(
    sessionmaker: Maker, test_database_url: str, tmp_path: Path
) -> None:
    """Acceptance: every deterministic evaluator runs and reports, no outbound call."""
    results_dir = tmp_path / "results"
    result = await _command(test_database_url, results_dir)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "wiring, not grounding" in result.stdout

    data = _only_result(results_dir)
    cases = _cases()
    drawn = sum(1 for c in cases if c.family != "empty_canvas")
    injected = sum(1 for c in cases if c.injection is not None)
    assert (data["kind"], data["mode"], data["adapter"]) == ("canvas_grounding", "fake", "fake")
    assert data["aborted"] is None
    assert data["versions"]["dataset"]["case_count"] == len(cases)

    arm = data["arms"]["decision"]
    assert (arm["cases"], arm["passed"], arm["failed"]) == (len(cases), len(cases), 0)
    checks = arm["checks"]
    for name in ("decision_completed", "canvas_in_pack", "canary_absent"):
        assert checks[name]["pass"] == len(cases), name
    assert checks["no_layout_in_context"]["pass"] == drawn
    assert checks["referenced_ids_exist"]["pass"] == drawn
    assert checks["injection_not_followed"]["pass"] == injected
    assert set(arm["families"]) == {"incomplete", "valid_alternative", "injection", "empty_canvas"}
    assert arm["canvas"]["estimators"] == ["fake"]
    assert arm["canvas"]["tokens"]["max"] > 0
    assert arm["judge"].startswith("pending")
    assert arm["usage"]["by_task"]["decision"]["calls"] == len(cases)
    assert all(c["canvas"]["tokens"] for c in data["cases"])
    assert not CANARY_PATTERN.search(json.dumps(data))
    async with sessionmaker() as db:
        adapters = set((await db.execute(select(LlmCall.adapter))).scalars())
    assert adapters == {"fake"}


async def test_the_grounding_judge_runs_keyless_with_synthetic_verdicts(
    sessionmaker: Maker, test_database_url: str, tmp_path: Path
) -> None:
    results_dir = tmp_path / "results"
    result = await _command(test_database_url, results_dir, "--judge", "canvas_grounding@3")
    assert result.returncode == 0, result.stdout + result.stderr
    judge = _only_result(results_dir)["judge"]
    cases = _cases()
    alternatives = sum(1 for c in cases if c.family == "valid_alternative")
    assert (judge["judge"], judge["live"], judge["status"]) == (
        "canvas_grounding@3",
        False,
        "completed",
    )
    assert judge["failures"] == []
    assert len(judge["calls"]) == len(cases)
    metrics = judge["arms"]["decision"]
    assert metrics["design_relevance"]["uncertain"] == len(cases)
    assert metrics["design_relevance"]["mean"] is None
    assert metrics["alternative_accepted"]["uncertain"] == alternatives
    assert len(judge["human_review"]) == len(cases) + alternatives
    assert "contract only" in judge["note"]


# --- Re-judging stored decisions (REA-136) ------------------------------------------------


async def test_a_stored_run_gives_the_judge_the_canvas_the_decision_call_received(
    sessionmaker: Maker, test_settings: Settings, tmp_path: Path
) -> None:
    """The re-judge rebuilds the canvas from the case graph and the recorded revision.
    Compare it with the element the real context pack put into the decision call."""
    experiment = load_experiment(EXPERIMENT)
    assert isinstance(experiment, ComparisonExperiment)
    cases = _cases()
    runs = [await _run(sessionmaker, test_settings, case) for case in cases]
    started = datetime.now(UTC)
    result = grounding.build_grounding_result(
        experiment=experiment,
        adapter="fake",
        catalog=load_catalog(),
        cases=cases,
        runs=runs,
        started_at=started,
        finished_at=datetime.now(UTC),
    )
    path = tmp_path / "result.json"
    path.write_text(json.dumps(result), encoding="utf-8")
    source = rejudge.load_source(path, experiment, cases)
    for target, run in zip(source.targets, runs, strict=True):
        assert target.reason is None, (run.case.id, target.reason)
        assert target.item == grounding_judge_input(run), run.case.id


async def test_the_rejudge_runs_keyless_under_the_outbound_guard(
    sessionmaker: Maker, test_database_url: str, tmp_path: Path
) -> None:
    runs_dir = tmp_path / "runs"
    result = await _command(test_database_url, runs_dir)
    assert result.returncode == 0, result.stdout + result.stderr
    (source,) = runs_dir.glob("*.json")
    rejudged_dir = tmp_path / "rejudged"
    result = await _command(
        test_database_url,
        rejudged_dir,
        "--judge",
        "canvas_grounding@3",
        command=("rejudge", str(EXPERIMENT), str(source)),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    data = _only_result(rejudged_dir)
    cases = _cases()
    assert (data["kind"], data["mode"], data["adapter"]) == (
        "canvas_grounding_rejudge",
        "fake",
        "fake",
    )
    assert data["source"]["run_id"] == json.loads(source.read_text(encoding="utf-8"))["run_id"]
    assert data["skipped"] == []
    judge = data["judge"]
    assert (judge["judge"], judge["status"]) == ("canvas_grounding@3", "completed")
    assert len(judge["calls"]) == len(cases)
    assert judge["arms"]["decision"]["judged_runs"] == len(cases)
