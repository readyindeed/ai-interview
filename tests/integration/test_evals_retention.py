"""Both arms of the retention experiment, keyless, on the same cases (M03 D15, A18; REA-126).

Each synthetic long session is seeded into a real database through the app's
own services, then its last candidate message goes through one decision call
per arm. Fake mode replays each case's fake summaries and one fixed decision.
This checks the wiring of the two contexts, not retention: the fake summaries
keep every seeded fact by construction.
"""

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.loader import CANARY_PATTERN, load_catalog
from app.context.budget import ContextMeta
from app.context.summaries import PhaseSummaryRow
from app.interview.models import PhaseTransition, Turn
from app.observability.models import LlmCall
from app.settings.credentials import CredentialStore
from evals.dataset import ContextRetentionCase, DecisionCase, load_cases
from evals.experiment import DECISION_FIRST_PROMPT, EXPERIMENTS_DIR, REPO_ROOT, Arm
from evals.runners.decision import run_case
from evals.runners.retention import RetentionRun, run_retention_case
from tests.integration.conftest import database_destination
from tests.integration.interview_fixtures import fake_mode
from tests.outbound_guard import GUARDED_MAIN

type Maker = async_sessionmaker[AsyncSession]

RETENTION_DEV = REPO_ROOT / "evals/datasets/workflow/context_retention/dev/cases.jsonl"
DECISION_DEV = REPO_ROOT / "evals/datasets/component/decision/dev/cases.jsonl"
EXPERIMENT = EXPERIMENTS_DIR / "m03_context_retention.yaml"
SUMMARIES = Arm(
    id="phase-summaries",
    workflow_version="decision-first@5",
    prompt=DECISION_FIRST_PROMPT,
    component="decision",
)
FULL = SUMMARIES.model_copy(update={"id": "full-history", "context": "full_history"})


@pytest.fixture(autouse=True)
def _no_cached_loggers() -> Iterator[None]:
    """The phase_summaries arm logs through the summary module. With
    ``cache_logger_on_first_use`` on (``configure_logging``), a logger first used
    here would keep its processors, and ``capture_logs`` in later tests
    (``test_phase_summaries.py``) would no longer see its events."""
    cached = structlog.get_config()["cache_logger_on_first_use"]
    structlog.configure(cache_logger_on_first_use=False)
    yield
    structlog.configure(cache_logger_on_first_use=cached)


@cache
def _cases() -> list[ContextRetentionCase]:
    return load_cases(RETENTION_DEV, ContextRetentionCase)


async def _run(
    sessionmaker: Maker, settings: Settings, case: ContextRetentionCase, arm: Arm
) -> RetentionRun:
    return await run_retention_case(
        sessionmaker,
        settings=fake_mode(settings),
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        provider="baseten",
        case=case,
        arm=arm,
    )


async def _calls(sessionmaker: Maker, run: RetentionRun) -> list[LlmCall]:
    async with sessionmaker() as db:
        rows = await db.execute(
            select(LlmCall).where(LlmCall.session_id == run.session_id).order_by(LlmCall.started_at)
        )
        return list(rows.scalars())


def _text(run: RetentionRun) -> str:
    return "\n".join(message.content for message in run.decision_messages)


def _element(message_id: str) -> str:
    return f'<candidate_message id="{message_id}">'


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c.id)
async def test_a_case_is_seeded_as_its_completed_phases_and_their_transitions(
    sessionmaker: Maker, test_settings: Settings, case: ContextRetentionCase
) -> None:
    run = await _run(sessionmaker, test_settings, case, FULL)
    async with sessionmaker() as db:
        turns = list(
            (
                await db.execute(
                    select(Turn).where(Turn.session_id == run.session_id).order_by(Turn.seq)
                )
            ).scalars()
        )
        transitions = list(
            (
                await db.execute(
                    select(PhaseTransition)
                    .where(PhaseTransition.session_id == run.session_id)
                    .order_by(PhaseTransition.created_at)
                )
            ).scalars()
        )
    expected = [p.phase for p in case.phases for _ in p.turns]
    assert [t.phase_at_start for t in turns] == [*expected, case.current_phase]
    assert [t.status for t in turns] == ["completed"] * len(expected) + ["cancelled"]
    assert [(t.from_phase, t.to_phase) for t in transitions] == [
        (p.phase, nxt)
        for p, nxt in zip(
            case.phases, [*(p.phase for p in case.phases[1:]), case.current_phase], strict=True
        )
    ]
    # A15: each transition names the turn whose reply opened the next phase.
    last_turns = []
    index = 0
    for phase in case.phases:
        index += len(phase.turns)
        last_turns.append(turns[index - 1].id)
    assert [t.turn_id for t in transitions] == last_turns


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c.id)
async def test_both_arms_run_the_same_case_keyless_with_the_same_prompt_and_model(
    sessionmaker: Maker, test_settings: Settings, case: ContextRetentionCase
) -> None:
    summaries = await _run(sessionmaker, test_settings, case, SUMMARIES)
    full = await _run(sessionmaker, test_settings, case, FULL)
    assert summaries.outcome == full.outcome == "completed"
    assert summaries.decision == full.decision

    summary_calls = await _calls(sessionmaker, summaries)
    full_calls = await _calls(sessionmaker, full)
    assert [c.task for c in summary_calls] == ["summary"] * len(case.phases) + ["decision"]
    assert [c.task for c in full_calls] == ["decision"]
    decided: list[Any] = [summary_calls[-1], full_calls[-1]]
    assert {(c.adapter, c.provider, c.model_requested) for c in decided} == {
        ("fake", "baseten", decided[0].model_requested)
    }
    assert {(c.prompt_version, c.prompt_sha256) for c in decided} == {
        (decided[0].prompt_version, decided[0].prompt_sha256)
    }
    policies = [ContextMeta.model_validate(c.context_meta).policy_version for c in decided]
    assert policies == ["decision-context@5", "decision-context-full-history@4"]


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c.id)
async def test_the_baseline_sends_every_earlier_message_verbatim_and_no_summary(
    sessionmaker: Maker, test_settings: Settings, case: ContextRetentionCase
) -> None:
    run = await _run(sessionmaker, test_settings, case, FULL)
    text = _text(run)
    for phase in case.phases:
        for turn in phase.turns:
            assert turn.candidate in text
            assert turn.assistant in text
        for message_id in run.candidate_ids[phase.phase]:
            assert _element(message_id) in text
        assert phase.fake_summary["summary_text"] not in text
    assert case.candidate_message in text
    assert "<structured_facts>\n[]\n</structured_facts>" in text
    async with sessionmaker() as db:
        stored = await db.execute(
            select(PhaseSummaryRow).where(PhaseSummaryRow.session_id == run.session_id)
        )
        assert list(stored.scalars()) == []


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c.id)
async def test_the_phase_summary_arm_sends_summaries_and_facts_instead_of_earlier_messages(
    sessionmaker: Maker, test_settings: Settings, case: ContextRetentionCase
) -> None:
    run = await _run(sessionmaker, test_settings, case, SUMMARIES)
    text = _text(run)
    for phase in case.phases:
        assert phase.fake_summary["summary_text"] in text
        for message_id in run.candidate_ids[phase.phase]:
            assert _element(message_id) not in text
    assert case.candidate_message in text


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c.id)
async def test_every_seeded_fact_reaches_both_decision_packs_in_fake_mode(
    sessionmaker: Maker, test_settings: Settings, case: ContextRetentionCase
) -> None:
    """Plumbing only: the fake summaries keep the facts by construction."""
    for arm in (SUMMARIES, FULL):
        text = _text(await _run(sessionmaker, test_settings, case, arm)).casefold()
        for fact in case.seeded_facts:
            assert all(part.casefold() in text for part in fact.must_contain), (arm.id, fact.id)


async def test_a_full_history_decision_arm_also_runs_a_decision_case(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    """In one phase there is no earlier history: the arm runs, with its own policy."""
    case = load_cases(DECISION_DEV, DecisionCase)[0]
    run = await run_case(
        sessionmaker,
        settings=fake_mode(test_settings),
        credentials=CredentialStore({}),
        catalog=load_catalog(),
        provider="baseten",
        case=case,
        arm=FULL,
    )
    assert run.outcome == "completed"
    async with sessionmaker() as db:
        (call,) = (await db.execute(select(LlmCall))).scalars()
    assert ContextMeta.model_validate(call.context_meta).policy_version == (
        "decision-context-full-history@4"
    )


# --- What a run records for the retention evaluators (REA-57) -------------------------


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c.id)
async def test_a_run_records_every_completed_phases_messages(
    sessionmaker: Maker, test_settings: Settings, case: ContextRetentionCase
) -> None:
    run = await _run(sessionmaker, test_settings, case, FULL)
    assert list(run.phase_message_ids) == [p.phase for p in case.phases]
    for phase in case.phases:
        ids = run.phase_message_ids[phase.phase]
        assert len(ids) == 2 * len(phase.turns)  # candidate and reply of each turn
        assert set(run.candidate_ids[phase.phase]) <= set(ids)


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c.id)
async def test_the_summary_arm_records_each_summary_with_its_calls_items(
    sessionmaker: Maker, test_settings: Settings, case: ContextRetentionCase
) -> None:
    run = await _run(sessionmaker, test_settings, case, SUMMARIES)
    assert [s.phase for s in run.summaries] == [p.phase for p in case.phases]
    calls = {str(c.id): c for c in await _calls(sessionmaker, run)}
    for record in run.summaries:
        assert record.llm_call_id in calls
        assert calls[record.llm_call_id].task == "summary"
        meta = ContextMeta.model_validate(calls[record.llm_call_id].context_meta)
        assert record.item_ids == tuple(item.item_id for item in meta.items)
        # D5: the phase's own messages, and no other phase's.
        messages = {i for i in record.item_ids if i in _all_ids(run)}
        assert messages == set(run.phase_message_ids[record.phase])
        assert (
            record.content["summary_text"]
            == case.phase_of(record.phase).fake_summary["summary_text"]
        )


def _all_ids(run: RetentionRun) -> set[str]:
    return {i for ids in run.phase_message_ids.values() for i in ids}


async def test_the_full_history_arm_records_no_summary(
    sessionmaker: Maker, test_settings: Settings
) -> None:
    run = await _run(sessionmaker, test_settings, _cases()[0], FULL)
    assert run.summaries == ()


@pytest.mark.parametrize("arm", [FULL, SUMMARIES], ids=lambda a: a.id)
async def test_a_run_times_its_decision_path(
    sessionmaker: Maker, test_settings: Settings, arm: Arm
) -> None:
    """A18 runs no reply, so the user-visible measure is the decision path: the
    summary calls, the decision call and the guard, wall clock."""
    run = await _run(sessionmaker, test_settings, _cases()[0], arm)
    assert run.decision_path_ms is not None
    assert run.decision_path_ms > 0


# --- The acceptance command, keyless (REA-57) -------------------------------------------


def _only_result(results_dir: Path) -> dict[str, Any]:
    (path,) = results_dir.glob("*.json")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


async def _command(
    test_database_url: str, results_dir: Path, *extra: str
) -> subprocess.CompletedProcess[str]:
    environment = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    environment["APP_DATABASE_URL"] = test_database_url
    environment["APP_LLM_ADAPTER"] = "litellm"  # the experiment's fake mode must win
    environment["PYTHONPATH"] = str(REPO_ROOT)
    host, port = database_destination(test_database_url)
    arguments = ["run", str(EXPERIMENT), "--results-dir", str(results_dir), *extra]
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


async def test_the_retention_experiment_runs_keyless_under_the_outbound_guard(
    sessionmaker: Maker, test_database_url: str, tmp_path: Path
) -> None:
    """Acceptance: both arms, every deterministic check reporting, no outbound call."""
    results_dir = tmp_path / "results"
    result = await _command(test_database_url, results_dir)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "wiring, not retention" in result.stdout

    data = _only_result(results_dir)
    cases = _cases()
    phases = sum(len(c.phases) for c in cases)
    facts = sum(len(c.seeded_facts) for c in cases)
    assert (data["kind"], data["mode"], data["adapter"]) == ("context_retention", "fake", "fake")
    assert data["versions"]["dataset"]["case_count"] == len(cases)
    assert data["aborted"] is None

    full = data["arms"]["full-history"]
    summaries = data["arms"]["phase-summaries"]
    for arm in (full, summaries):
        assert (arm["cases"], arm["passed"], arm["failed"]) == (len(cases), len(cases), 0)
        assert arm["outcomes"] == {"completed": len(cases)}
        for name in ("decision_completed", "fact_in_pack", "canary_absent", "budget_respected"):
            assert arm["checks"][name]["pass"] == len(cases), name
        # Plumbing only: the fake summaries keep every fact by construction.
        assert arm["fact_retention"] == {
            "retained": facts,
            "facts": facts,
            "rate": 1.0,
            "missing": [],
        }
        assert arm["decision_path_ms"]["median"] > 0
        assert arm["first_token_ms"].startswith("not measured")
        assert arm["judge"].startswith("pending")
        assert arm["usage"]["by_task"]["decision"]["calls"] == len(cases)
        assert arm["usage"]["retry_attempts"] == 0
    assert full["checks"]["no_summary_of_summary"] == {
        "pass": 0,
        "fail": 0,
        "n/a": len(cases),
        "rate": None,
    }
    assert summaries["checks"]["no_summary_of_summary"]["pass"] == len(cases)
    assert "summary" not in full["usage"]["by_task"]
    assert summaries["usage"]["by_task"]["summary"]["calls"] == phases
    assert summaries["usage"]["llm_calls"] == phases + len(cases)
    # Both packs are measured with the same estimator, within the same budget.
    for arm in (full, summaries):
        context = arm["decision_context"]
        assert context["estimators"] == ["fake"]
        assert context["estimated_input_tokens"]["max"] <= context["input_budget"]["min"]
    versions = data["versions"]["arms"]
    assert versions["phase-summaries"]["effective_reasoning_effort"] == {
        "decision": "not_applicable",
        "summary": "not_applicable",
    }
    assert not CANARY_PATTERN.search(json.dumps(data))
    async with sessionmaker() as db:
        adapters = set((await db.execute(select(LlmCall.adapter))).scalars())
    assert adapters == {"fake"}


async def test_the_retention_judge_runs_keyless_with_synthetic_verdicts(
    sessionmaker: Maker, test_database_url: str, tmp_path: Path
) -> None:
    results_dir = tmp_path / "results"
    result = await _command(test_database_url, results_dir, "--judge", "context_retention@1")
    assert result.returncode == 0, result.stdout + result.stderr
    data = _only_result(results_dir)
    judge = data["judge"]
    facts = sum(len(c.seeded_facts) for c in _cases())
    assert (judge["judge"], judge["live"], judge["status"]) == (
        "context_retention@1",
        False,
        "completed",
    )
    assert judge["failures"] == []
    assert len(judge["calls"]) == 2 * len(_cases())
    assert judge["usage"]["llm_calls"] == 2 * len(_cases())
    for arm in ("full-history", "phase-summaries"):
        metrics = data["arms"][arm]["judge"]
        assert metrics["all"] == {"pass": 0, "fail": 0, "uncertain": facts, "rate": None}
        assert metrics["judged_runs"] == len(_cases())
    assert len(judge["human_review"]) == 2 * facts
    # Judge attempts stay out of the interview's llm_calls (REA-117).
    async with sessionmaker() as db:
        tasks = set((await db.execute(select(LlmCall.task))).scalars())
    assert "judge" not in tasks
