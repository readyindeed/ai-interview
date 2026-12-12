"""The report eval runner, keyless, on a real database (M06 D16, A15; REA-79).

* Seeding writes a completed interview the report request accepts: completed
  turns, phase transitions, coverage, constraints and canvas revisions.
* A ``report_criterion`` run makes one criterion call; the unanchored arm sends
  the same prompt without the anchors and says so in ``context_meta``.
* A ``report`` run is a whole job: one call per criterion plus the synthesis in
  ``parallel``, one evaluation call plus the synthesis in ``single_pass``.
* Every dev case passes its deterministic checks in fake mode, in both arms of
  its experiment, and the CLI run writes its result without an outbound call.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.loader import load_catalog
from app.interview.models import InterviewSession, PhaseTransition, SessionConstraint
from app.observability.models import LlmCall
from app.reports.models import ReportJob
from app.reports.service import WORKFLOW_VERSION
from app.settings.credentials import CredentialStore
from evals.dataset import ReportCase, ReportCriterionCase, load_cases
from evals.evaluators.report import evaluate_report
from evals.experiment import EXPERIMENTS_DIR, REPO_ROOT, REPORT_PROMPT, Arm
from evals.runners.report import (
    UNANCHORED_POLICY_VERSION,
    ReportRun,
    run_report_case,
    seed_report_case,
)
from tests.integration.conftest import database_destination
from tests.integration.interview_fixtures import fake_mode
from tests.outbound_guard import GUARDED_MAIN

type Maker = async_sessionmaker[AsyncSession]

CRITERION_DEV = REPO_ROOT / "evals/datasets/component/report_criterion/dev/cases.jsonl"
REPORT_DEV = REPO_ROOT / "evals/datasets/workflow/report/dev/cases.jsonl"
PARALLEL = Arm(id="parallel", workflow_version=WORKFLOW_VERSION, prompt=REPORT_PROMPT)
SINGLE = PARALLEL.model_copy(update={"id": "single-pass", "strategy": "single_pass"})
UNANCHORED = PARALLEL.model_copy(update={"id": "unanchored", "rubric_anchors": "omitted"})
SIX = (
    "problem_introduction",
    "requirements_clarification",
    "capacity_estimation",
    "high_level_design",
    "deep_dive",
    "tradeoffs_wrapup",
)
GRAPH = {
    "schema_version": 1,
    "nodes": [
        {"id": "n1", "type": "service", "label": "API"},
        {"id": "n2", "type": "database", "label": "Links"},
    ],
    "edges": [{"id": "e1", "source": "n1", "target": "n2", "kind": "sync_request"}],
}


def _result(criterion: str, **changes: Any) -> dict[str, Any]:
    return {
        "json": {
            "criterion_id": criterion,
            "rationale": "Fake.",
            "status": "scored",
            "score": 3,
            "evidence_refs": [{"kind": "message", "alias": "M3"}],
            **changes,
        }
    }


def _phases(*, early_at: str | None = None) -> list[dict[str, Any]]:
    phases = []
    for name in SIX:
        phases.append(
            {
                "phase": name,
                "turns": [
                    {"candidate": f"My {name} answer.", "assistant": "Thanks."},
                    {"candidate": f"More on {name}.", "assistant": "Go on."},
                ],
                "canvas": GRAPH if name == "high_level_design" else None,
                "coverage": {"core-functions": "met"}
                if name == "requirements_clarification"
                else {},
                "hints_used": 1 if name == "capacity_estimation" else 0,
                "exit_reason": "early_finish" if name == early_at else "coverage_met",
            }
        )
        if name == early_at:
            break
    return phases


def _criterion_case(**changes: Any) -> ReportCriterionCase:
    return ReportCriterionCase.model_validate(
        {
            "id": "inline",
            "description": "Inline.",
            "family": "scored",
            "completion_kind": "full",
            "phases": _phases(),
            "constraints": [{"constraint_id": "regional-outage", "turn": 1}],
            "criterion_id": "architecture",
            "fake_result": _result(
                "architecture",
                evidence_refs=[
                    {"kind": "message", "alias": "M13"},
                    {
                        "kind": "canvas_revision",
                        "alias": "$canvas:high_level_design",
                        "node_ids": ["n1"],
                        "edge_ids": None,
                    },
                ],
            ),
            **changes,
        }
    )


def _report_case() -> ReportCase:
    criteria = [c.id for c in load_catalog().get("url-shortener").rubric.criteria]  # type: ignore[union-attr]
    return ReportCase.model_validate(
        {
            "id": "inline-report",
            "description": "Inline.",
            "completion_kind": "full",
            "phases": _phases(),
            "fake_results": {c: _result(c) for c in criteria},
        }
    )


async def _run(sessionmaker: Maker, settings: Settings, case: Any, arm: Arm) -> ReportRun:
    return await run_report_case(
        sessionmaker,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        provider="baseten",
        case=case,
        arm=arm,
    )


async def test_seeding_writes_the_completed_interview(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    case = _criterion_case()
    seeded = await seed_report_case(
        sessionmaker,
        settings=fake_mode(test_settings),
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        provider="baseten",
        case=case,
    )
    async with sessionmaker() as db:
        session = await db.get(InterviewSession, seeded.session_id)
        assert session is not None
        assert (session.status, session.completion_kind, session.current_phase) == (
            "completed",
            "full",
            "completed",
        )
        assert session.snapshot_schema_version >= 4
        assert session.domain_state["coverage"] == {
            "requirements_clarification": {"core-functions": "met"}
        }
        assert session.domain_state["hints_used"] == {"capacity_estimation": 1}
        exits = (
            await db.execute(
                select(PhaseTransition.from_phase, PhaseTransition.exit_reason)
                .where(PhaseTransition.session_id == seeded.session_id)
                .order_by(PhaseTransition.created_at)
            )
        ).all()
        assert [tuple(e) for e in exits] == [(p, "coverage_met") for p in SIX]
        constraint = (
            await db.execute(
                select(SessionConstraint).where(SessionConstraint.session_id == seeded.session_id)
            )
        ).scalar_one()
        assert constraint.activated_turn_id == seeded.deep_dive_turns[1]


async def test_an_early_finish_goes_through_the_app_s_finish(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    case = _criterion_case(
        family="early_finish",
        completion_kind="early_finish",
        phases=_phases(early_at="capacity_estimation"),
        constraints=[],
        fake_result=_result(
            "architecture", status="insufficient_evidence", score=None, evidence_refs=[]
        ),
    )
    run = await _run(sessionmaker, test_settings, case, PARALLEL)
    assert run.outcome == "completed", run.error_code
    assert run.results[0].status == "insufficient_evidence"
    async with sessionmaker() as db:
        job = await db.get(ReportJob, run.job_id)
        assert job is not None
        exits = (
            await db.execute(
                select(PhaseTransition.from_phase, PhaseTransition.exit_reason)
                .where(PhaseTransition.session_id == job.session_id)
                .order_by(PhaseTransition.created_at)
            )
        ).all()
    assert [tuple(e) for e in exits] == [
        ("problem_introduction", "coverage_met"),
        ("requirements_clarification", "coverage_met"),
        ("capacity_estimation", "early_finish"),
    ]
    assert job.evidence_snapshot["completion_kind"] == "early_finish"


async def test_a_criterion_run_makes_one_call_and_resolves_the_canvas_alias(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(sessionmaker, test_settings, _criterion_case(), PARALLEL)
    assert run.outcome == "completed", run.error_code
    assert [c.task for c in run.calls] == ["report_criterion_eval"]
    [result] = run.results
    assert result.evidence_refs[1].alias.startswith("R")
    assert result.evidence_refs[1].alias in run.evidence_texts
    assert "<candidate_canvas" in run.evidence_texts[result.evidence_refs[1].alias]
    assert all(check.status != "fail" for check in evaluate_report(run))


async def test_the_unanchored_arm_records_its_own_context_policy(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    anchored = await _run(sessionmaker, test_settings, _criterion_case(), PARALLEL)
    unanchored = await _run(sessionmaker, test_settings, _criterion_case(), UNANCHORED)
    assert unanchored.outcome == "completed", unanchored.error_code
    policies = []
    async with sessionmaker() as db:
        for run in (anchored, unanchored):
            meta = (
                await db.execute(
                    select(LlmCall.context_meta).where(LlmCall.report_job_id == run.job_id)
                )
            ).scalar_one()
            policies.append(meta["policy_version"])
    assert policies == ["report_evaluation@1", UNANCHORED_POLICY_VERSION]


async def test_parallel_makes_a_call_per_criterion_and_single_pass_one(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    case = _report_case()
    parallel = await _run(sessionmaker, test_settings, case, PARALLEL)
    single = await _run(sessionmaker, test_settings, case, SINGLE)
    for run in (parallel, single):
        assert run.outcome == "completed", run.error_code
        assert run.scores is not None and run.synthesis is not None
    assert sorted(c.task for c in parallel.calls) == ["report_criterion_eval"] * 6 + [
        "report_synthesis"
    ]
    assert [c.task for c in single.calls] == ["report_single_pass_eval", "report_synthesis"]
    assert [r.model_dump() for r in parallel.results] == [r.model_dump() for r in single.results]


async def test_an_answer_that_does_not_parse_fails_with_its_gateway_code(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(
        sessionmaker, test_settings, _criterion_case(fake_result={"content": "{"}), PARALLEL
    )
    assert (run.outcome, run.error_code, run.results) == ("failed", "decision_invalid", ())


# --- the committed dev cases ------------------------------------------------------------------


@pytest.mark.parametrize("arm", [PARALLEL, UNANCHORED], ids=lambda a: a.id)
@pytest.mark.parametrize("case", load_cases(CRITERION_DEV, ReportCriterionCase), ids=lambda c: c.id)
async def test_every_criterion_dev_case_passes_in_fake_mode(
    sessionmaker: Maker, test_settings: Settings, case: ReportCriterionCase, arm: Arm
) -> None:
    run = await _run(sessionmaker, test_settings, case, arm)
    failed = [c for c in evaluate_report(run) if c.status == "fail"]
    assert not failed, failed


@pytest.mark.parametrize("arm", [PARALLEL, SINGLE], ids=lambda a: a.id)
@pytest.mark.parametrize("case", load_cases(REPORT_DEV, ReportCase), ids=lambda c: c.id)
async def test_every_report_dev_case_passes_in_fake_mode(
    sessionmaker: Maker, test_settings: Settings, case: ReportCase, arm: Arm
) -> None:
    run = await _run(sessionmaker, test_settings, case, arm)
    failed = [c for c in evaluate_report(run) if c.status == "fail"]
    assert not failed, failed


# --- the CLI ----------------------------------------------------------------------------------


def _only_result(results_dir: Path) -> dict[str, Any]:
    (path,) = results_dir.glob("*.json")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


@pytest.mark.parametrize(
    "experiment",
    ["m06_report_single_vs_parallel.yaml", "m06_report_anchored_vs_unanchored.yaml"],
)
async def test_the_report_experiments_run_keyless_under_the_outbound_guard(
    sessionmaker: Maker, test_database_url: str, tmp_path: Path, experiment: str
) -> None:
    """AC: both configs run keyless end to end and write their result file."""
    results_dir = tmp_path / "results"
    environment = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    environment["APP_DATABASE_URL"] = test_database_url
    environment["APP_LLM_ADAPTER"] = "litellm"  # the experiment's fake mode must win
    environment["PYTHONPATH"] = str(REPO_ROOT)
    host, port = database_destination(test_database_url)
    arguments = ["run", str(EXPERIMENTS_DIR / experiment), "--results-dir", str(results_dir)]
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
        "report",
        "fake",
        "fake",
        None,
    )
    for arm in data["arms"].values():
        assert arm["failed"] == 0
        # The dev labels exist since REA-148, so every arm is compared with them.
        assert arm["labels"]["status"] == "measured"
        assert set(arm["labels"]["by_labeller"]) == {"developer-1"}
