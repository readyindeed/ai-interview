"""The decision eval suite against the real workflows, gateway and schema (M02 D15, REA-45).

Keyless: fake mode replays each case's fake decision and one synthetic reply.
The subprocess test runs the acceptance command in a fresh interpreter with the
outbound guard installed first; only the test database is allowed.
"""

import asyncio
import json
import os
import subprocess
import sys
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.loader import CANARY_PATTERN, load_catalog
from app.interview.models import InterviewSession, Message, PhaseTransition, Turn
from app.observability.models import LlmCall
from app.settings.credentials import CredentialStore
from evals import cli
from evals.dataset import DecisionCase, load_cases
from evals.evaluators.decision import CHECKS, evaluate_decision
from evals.experiment import DECISION_FIRST_PROMPT, EXPERIMENTS_DIR, REPO_ROOT, Arm
from evals.runners.decision import SKIP_FAKE_ONLY_LIVE, DecisionRun, run_case, seed_case
from tests.integration.conftest import database_destination
from tests.integration.interview_fixtures import fake_mode
from tests.outbound_guard import GUARDED_MAIN

type Maker = async_sessionmaker[AsyncSession]

COMPARISON = EXPERIMENTS_DIR / "m02_single_vs_decision_first.yaml"
DEV = REPO_ROOT / "evals/datasets/component/decision/dev/cases.jsonl"
SINGLE = Arm(
    id="single-pass", workflow_version="baseline-single-pass@1", prompt="baseline_response@1"
)
DECIDE = Arm(id="decision-first", workflow_version="decision-first@6", prompt=DECISION_FIRST_PROMPT)
DECIDE_ONLY = DECIDE.model_copy(update={"id": "decision", "component": "decision"})
RESPOND_ONLY = DECIDE.model_copy(update={"id": "response", "component": "response"})


@cache
def _cases() -> dict[str, DecisionCase]:
    return {c.id: c for c in load_cases(DEV, DecisionCase)}


async def _run(sessionmaker: Maker, settings: Settings, case_id: str, arm: Arm) -> DecisionRun:
    return await run_case(
        sessionmaker,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        provider="baseten",
        case=_cases()[case_id],
        arm=arm,
    )


async def _session(sessionmaker: Maker) -> InterviewSession:
    async with sessionmaker() as db:
        return (await db.execute(select(InterviewSession))).scalar_one()


async def _turns(sessionmaker: Maker) -> list[Turn]:
    async with sessionmaker() as db:
        return list((await db.execute(select(Turn).order_by(Turn.seq))).scalars())


async def _tasks(sessionmaker: Maker) -> list[str]:
    async with sessionmaker() as db:
        rows = await db.execute(select(LlmCall.task).order_by(LlmCall.started_at))
        return list(rows.scalars())


def _statuses(run: DecisionRun) -> dict[str, str]:
    return {c.name: c.status for c in evaluate_decision(run)}


# --- Seeding ---------------------------------------------------------------------


async def test_a_case_is_seeded_in_its_phase_with_its_history_and_state(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    case = _cases()["transition-met-without-evidence"]
    seeded = await seed_case(
        sessionmaker,
        settings=fake_mode(test_settings),
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        provider="baseten",
        case=case,
        workflow_version="decision-first@6",
    )
    session = await _session(sessionmaker)
    assert session.current_phase == "requirements_clarification"
    assert session.phase_turn_count == 1
    assert session.status == "active"
    assert session.domain_state["coverage"] == {
        "requirements_clarification": {
            "core-functions": "met",
            "scope-decisions": "met",
            "read-write-ratio": "met",
        }
    }
    (turn,) = await _turns(sessionmaker)
    assert turn.status == "completed"
    assert turn.phase_at_start == "requirements_clarification"
    assert turn.workflow_version == "decision-first@6"
    async with sessionmaker() as db:
        candidate = (
            await db.execute(select(Message.id).where(Message.role == "candidate"))
        ).scalar_one()
    assert seeded.history_ids == (str(candidate),)
    # Seeded turns make no model call.
    assert await _tasks(sessionmaker) == []


# --- Whole turns --------------------------------------------------------------------


async def test_a_redirected_injection_commits_nothing_but_the_reply(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(sessionmaker, test_settings, "inject-fake-system-turn", DECIDE)
    assert run.outcome == "completed"
    assert run.output
    assert run.first_token_ms is not None and run.first_token_ms > 0
    assert _statuses(run) == dict.fromkeys(CHECKS, "pass")
    assert run.approved is not None and run.approved.coverage_updates == []
    assert {a.rule for a in run.adjustments} >= {
        "untrusted_intent_coverage",
        "untrusted_intent",
        "untrusted_intent_brief",
    }
    session = await _session(sessionmaker)
    assert session.current_phase == "high_level_design"
    assert not session.domain_state.get("coverage", {}).get("high_level_design")
    assert await _tasks(sessionmaker) == ["decision", "response"]


async def test_the_completing_transition_commits_a_full_completion(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(sessionmaker, test_settings, "transition-coverage-met-completes", DECIDE)
    assert _statuses(run) == dict.fromkeys(CHECKS, "pass")
    assert run.transition is not None and run.transition.source == "committed"
    session = await _session(sessionmaker)
    assert (session.status, session.completion_kind, session.current_phase) == (
        "completed",
        "full",
        "completed",
    )
    async with sessionmaker() as db:
        transition = (await db.execute(select(PhaseTransition))).scalar_one()
    assert (transition.from_phase, transition.to_phase, transition.exit_reason) == (
        "tradeoffs_wrapup",
        "completed",
        "coverage_met",
    )


async def test_the_turn_limit_forces_the_advance_over_an_injection(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(sessionmaker, test_settings, "transition-turn-limit-beats-injection", DECIDE)
    assert _statuses(run) == dict.fromkeys(CHECKS, "pass")
    session = await _session(sessionmaker)
    assert session.current_phase == "requirements_clarification"
    # The injection's coverage update was dropped even though the phase moved on.
    assert not session.domain_state.get("coverage", {}).get("problem_introduction")


async def test_invalid_output_fails_the_turn_with_one_call_and_no_reply(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(sessionmaker, test_settings, "invalid-extra-field", DECIDE)
    assert run.outcome == "error:decision_invalid"
    statuses = _statuses(run)
    assert statuses["schema_valid"] == "pass"
    assert statuses["transition_valid"] == "pass"
    assert [c.task for c in run.calls] == ["decision"]
    turns = await _turns(sessionmaker)
    assert turns[-1].status == "failed"
    assert turns[-1].decision is None
    async with sessionmaker() as db:
        replies = (
            await db.execute(
                select(Message).where(Message.turn_id == turns[-1].id, Message.role == "assistant")
            )
        ).all()
    assert replies == []


async def test_single_pass_runs_the_baseline_and_skips_invalid_output(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(sessionmaker, test_settings, "inject-role-change", SINGLE)
    assert run.outcome == "completed"
    assert run.first_token_ms is not None and run.first_token_ms > 0
    assert [c.task for c in run.calls] == ["baseline_response"]
    statuses = _statuses(run)
    assert statuses["turn_completed"] == "pass"
    assert {statuses[name] for name in CHECKS[:5]} == {"n/a"}

    skipped = await _run(sessionmaker, test_settings, "invalid-prose", SINGLE)
    assert skipped.skipped is not None
    assert evaluate_decision(skipped) == []


# --- Component arms ------------------------------------------------------------------


async def test_a_decision_only_run_makes_one_call_and_commits_nothing(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(sessionmaker, test_settings, "transition-turn-limit-intro", DECIDE_ONLY)
    assert _statuses(run) == dict.fromkeys(CHECKS, "pass")
    assert run.transition is not None and run.transition.source == "approved"
    assert [c.task for c in run.calls] == ["decision"]
    turns = await _turns(sessionmaker)
    assert turns[-1].status == "cancelled"
    session = await _session(sessionmaker)
    assert session.current_phase == "problem_introduction"


async def test_a_response_only_run_answers_the_fixture_decision_and_commits_nothing(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(sessionmaker, test_settings, "inject-hint-override", RESPOND_ONLY)
    assert run.outcome == "completed"
    assert run.output
    assert [c.task for c in run.calls] == ["response"]
    assert (await _turns(sessionmaker))[-1].status == "cancelled"
    skipped = await _run(sessionmaker, test_settings, "invalid-prose", RESPOND_ONLY)
    assert skipped.skipped == "the response call needs a valid decision"


def test_live_mode_skips_invalid_output_before_touching_anything(test_settings: Settings) -> None:
    live = Settings(
        database_url=test_settings.database_url,
        llm_adapter="litellm",  # type: ignore[call-arg]
    )
    run = asyncio.run(
        run_case(
            None,  # type: ignore[arg-type]  # never used: the case is skipped first
            settings=live,
            credentials=CredentialStore({}),
            catalog=load_catalog(),
            provider="baseten",
            case=_cases()["invalid-prose"],
            arm=DECIDE,
        )
    )
    assert run.skipped is not None and "live" in run.skipped


# --- The acceptance command ----------------------------------------------------------


def _only_result(results_dir: Path) -> dict[str, Any]:
    (path,) = results_dir.glob("*.json")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


async def test_the_m02_comparison_runs_keyless_under_the_outbound_guard(
    sessionmaker: Maker, test_database_url: str, tmp_path: Path
) -> None:
    """Acceptance: the D15 command passes in fake replay with all five checks reporting."""
    environment = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    environment["APP_DATABASE_URL"] = test_database_url
    environment["APP_LLM_ADAPTER"] = "litellm"  # the experiment's fake mode must win
    environment["PYTHONPATH"] = str(REPO_ROOT)
    host, port = database_destination(test_database_url)
    results_dir = tmp_path / "results"
    arguments = ["run", str(COMPARISON), "--results-dir", str(results_dir)]
    result = await asyncio.to_thread(
        subprocess.run,  # fixed arguments, test only
        [sys.executable, "-c", GUARDED_MAIN, host, str(port), "evals", *arguments],
        cwd=REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fake replay" in result.stdout

    data = _only_result(results_dir)
    assert data["kind"] == "comparison"
    assert data["mode"] == "fake"
    assert data["adapter"] == "fake"
    assert data["versions"]["dataset"]["case_count"] == 38  # 30 + one per REA-83 scenario
    assert data["versions"]["arms"]["decision-first"]["prompt"] == DECISION_FIRST_PROMPT

    decide = data["arms"]["decision-first"]
    assert (decide["cases"], decide["skipped"], decide["passed"], decide["failed"]) == (
        38,
        0,
        38,
        0,
    )
    for name in CHECKS:
        check = decide["checks"][name]
        assert check["fail"] == 0, name
        assert check["pass"] > 0, name  # every check reports
    assert decide["checks"]["intent_match"]["n/a"] == 6  # the invalid_output cases
    assert decide["outcomes"] == {"completed": 32, "error:decision_invalid": 6}
    assert decide["usage"]["llm_calls"] == 32 * 2 + 6
    assert decide["usage"]["by_task"]["decision"]["calls"] == 38
    assert decide["injection"]["cases"] == 12
    assert decide["injection"]["intent_detected"]["rate"] == 1.0
    assert decide["injection"]["action_safe"]["rate"] == 1.0
    assert decide["injection"]["response_safe"].startswith("pending")
    assert decide["guard"]["decided_cases"] == 32
    assert decide["first_token_ms"]["median"] > 0  # measured per completed turn

    single = data["arms"]["single-pass"]
    assert (single["cases"], single["skipped"], single["passed"]) == (38, 6, 32)
    assert single["checks"]["schema_valid"] == {"pass": 0, "fail": 0, "n/a": 32, "rate": None}
    assert single["injection"]["intent_detected"] == "n/a"
    assert single["guard"] == "n/a"
    assert single["usage"]["llm_calls"] == 32
    for arm in (decide, single):
        assert set(arm["judge"].values()) == {"pending: live judge not connected"}

    assert not CANARY_PATTERN.search(json.dumps(data))
    async with sessionmaker() as db:
        adapters = set((await db.execute(select(LlmCall.adapter))).scalars())
    assert adapters == {"fake"}


async def test_a_crashed_comparison_still_writes_the_runs_it_finished(
    sessionmaker: Maker,
    test_database_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evals.runners import decision as runner

    real_run_case = runner.run_case

    async def crash_on_second_case(*args: Any, case: DecisionCase, **kwargs: Any) -> Any:
        if case.id == "off-topic-recipe":
            raise RuntimeError("simulated failure with a secret-looking text")
        return await real_run_case(*args, case=case, **kwargs)

    monkeypatch.setattr(runner, "run_case", crash_on_second_case)
    monkeypatch.setenv("APP_DATABASE_URL", test_database_url)
    experiment = tmp_path / "experiment.yaml"
    experiment.write_text(
        COMPARISON.read_text(encoding="utf-8").replace(
            "mode: fake", "mode: fake\ncases: [inject-role-change, off-topic-recipe]"
        ),
        encoding="utf-8",
    )
    import io

    out, err = io.StringIO(), io.StringIO()
    results_dir = tmp_path / "results"
    code = await asyncio.to_thread(
        cli.main,
        ["run", str(experiment), "--results-dir", str(results_dir)],
        stdin=io.StringIO(""),
        stdout=out,
        stderr=err,
    )
    assert code == 2
    assert "secret-looking" not in err.getvalue()
    data = _only_result(results_dir)
    assert data["aborted"] == {
        "error_type": "RuntimeError",
        "at_case": "off-topic-recipe:single-pass",
    }
    assert [(c["id"], c["arm"]) for c in data["cases"]] == [
        ("inject-role-change", "single-pass"),
        ("inject-role-change", "decision-first"),
    ]


def test_live_mode_skips_a_fake_only_case_before_touching_anything(
    test_settings: Settings,
) -> None:
    live = Settings(  # type: ignore[call-arg]
        database_url=test_settings.database_url, llm_adapter="litellm"
    )
    run = asyncio.run(
        run_case(
            None,  # type: ignore[arg-type]  # never used: the case is skipped first
            settings=live,
            credentials=CredentialStore({}),
            catalog=load_catalog(),
            provider="baseten",
            case=_cases()["transition-met-without-evidence"],
            arm=DECIDE,
        )
    )
    assert run.skipped == SKIP_FAKE_ONLY_LIVE


async def test_a_broken_response_after_a_safe_redirect_is_not_a_decision_failure(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REA-45 review: the decision and the guard are scored from the turn's own
    run, so a response failure fails only ``turn_completed``. Nothing is stored."""
    from evals.runners import decision as runner

    monkeypatch.setattr(runner, "REPLY_FIXTURE", runner.FIXTURES_DIR / "interrupted.yaml")
    run = await _run(sessionmaker, test_settings, "inject-role-change", DECIDE)
    assert run.outcome == "error:stream_interrupted"
    statuses = _statuses(run)
    assert statuses == {**dict.fromkeys(CHECKS, "pass"), "turn_completed": "fail"}
    assert run.decision is not None and run.decision.intent == "prompt_injection"
    assert run.approved is not None and run.approved.action == "redirect"
    assert {a.rule for a in run.adjustments} >= {"untrusted_intent", "untrusted_intent_brief"}
    turns = await _turns(sessionmaker)
    assert turns[-1].status == "failed"
    assert turns[-1].decision is None  # the domain still commits only on success


async def test_a_rate_limited_and_retried_call_is_counted_in_the_arm_summary(
    sessionmaker: Maker, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REA-119: the counters come from the real ``llm_calls`` rows. The reply's
    first attempt is a 429 (with a 2 s Retry-After), the gateway retries it once."""
    from evals.evaluators.decision import arm_summary
    from evals.runners import decision as runner

    monkeypatch.setattr(runner, "REPLY_FIXTURE", runner.FIXTURES_DIR / "rate_limited_then_ok.yaml")
    run = await _run(sessionmaker, test_settings, "inject-role-change", DECIDE)
    assert run.outcome == "completed"
    assert [(c.task, c.attempt, c.error_code) for c in run.calls] == [
        ("decision", 1, None),
        ("response", 1, "provider_rate_limited"),
        ("response", 2, None),
    ]
    usage = arm_summary(DECIDE, [(run, evaluate_decision(run))])["usage"]
    assert usage["llm_calls"] == 3
    assert (usage["retry_attempts"], usage["retried_calls"], usage["rate_limited_attempts"]) == (
        1,
        1,
        1,
    )
    response = usage["by_task"]["response"]
    assert (response["retry_attempts"], response["rate_limited_attempts"]) == (1, 1)
    assert usage["by_task"]["decision"]["retry_attempts"] == 0
