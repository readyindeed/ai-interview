"""Both arms of the retention experiment, keyless, on the same cases (M03 D15, A18; REA-126).

Each synthetic long session is seeded into a real database through the app's
own services, then its last candidate message goes through one decision call
per arm. Fake mode replays each case's fake summaries and one fixed decision.
This checks the wiring of the two contexts, not retention: the fake summaries
keep every seeded fact by construction.
"""

from collections.abc import Iterator
from functools import cache
from typing import Any

import pytest
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.content.loader import load_catalog
from app.context.budget import ContextMeta
from app.context.summaries import PhaseSummaryRow
from app.interview.models import PhaseTransition, Turn
from app.observability.models import LlmCall
from app.settings.credentials import CredentialStore
from evals.dataset import ContextRetentionCase, DecisionCase, load_cases
from evals.experiment import DECISION_FIRST_PROMPT, REPO_ROOT, Arm
from evals.runners.decision import run_case
from evals.runners.retention import RetentionRun, run_retention_case
from tests.integration.interview_fixtures import fake_mode

type Maker = async_sessionmaker[AsyncSession]

RETENTION_DEV = REPO_ROOT / "evals/datasets/workflow/context_retention/dev/cases.jsonl"
DECISION_DEV = REPO_ROOT / "evals/datasets/component/decision/dev/cases.jsonl"
SUMMARIES = Arm(
    id="phase-summaries",
    workflow_version="decision-first@3",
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
    assert policies == ["decision-context@2", "decision-context-full-history@1"]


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
        "decision-context-full-history@1"
    )
