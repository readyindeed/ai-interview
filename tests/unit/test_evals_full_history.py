"""The full-history baseline of the retention experiment (M03 D15, amendment A18; REA-126).

The baseline is an eval-only decision pack on the app's own ``decision@3``
prompt: every completed phase's messages verbatim, no summaries, no facts. It
lives in ``evals/``; nothing here reaches a database or a provider.
"""

import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.content.loader import CONTENT_DIR, load_catalog
from app.content.projection import ScenarioSnapshot, TurnProjection
from app.context.budget import Budget
from app.context.compression import fit_pack
from app.context.facts import StructuredFact
from app.context.models import Priority
from app.context.ports import TokenEstimate
from app.context.summaries import PhaseSummaryContent
from app.context.untrusted import candidate_message
from app.interview.context_policy import DECISION_POLICY, PriorPhaseSummary, decision_pack
from app.interview.domain.phases import INTERVIEW_PHASE_ORDER, Phase
from app.interview.domain.state import DomainState
from app.interview.service import TranscriptEntry, TurnInputs
from app.interview.workflow.context import TurnContext, build_turn_context
from app.interview.workflow.prompts import prompt_ref_for, render_pack
from app.llm.contracts import ChatMessage, ModelConfig
from app.llm.errors import LlmError
from app.llm.fake import FakeLlmAdapter
from app.llm.gateway import LlmGateway
from evals.runners.full_history import (
    FULL_HISTORY_DECISION_POLICY,
    full_history_decision_pack,
    prepare_full_history_decision,
)
from tests.content_fixtures import SCENARIO_ID

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
SCENARIO = TurnProjection.from_snapshot(
    ScenarioSnapshot.from_scenario(load_catalog(CONTENT_DIR).get(SCENARIO_ID))  # type: ignore[arg-type]
)
PHASES = list(INTERVIEW_PHASE_ORDER)
LATER_PHASES = PHASES[1:]


def _id(n: int) -> uuid.UUID:
    return uuid.UUID(int=n)


def _transcript(phase: Phase, *, per_phase: int = 2) -> list[TranscriptEntry]:
    """``per_phase`` turns in each earlier phase (the last reply opens the next
    phase, A15), then one candidate message in ``phase``."""
    entries: list[TranscriptEntry] = []
    n = 1
    earlier = PHASES[: PHASES.index(phase)]
    for index, done in enumerate(earlier):
        following = PHASES[index + 1]
        for turn in range(per_phase):
            entries.append(
                TranscriptEntry(_id(n), "candidate", f"Answer {turn} in {done}.", done.value)
            )
            opens = following.value if turn == per_phase - 1 else None
            entries.append(
                TranscriptEntry(
                    _id(n + 1), "assistant", f"Reply {turn} ({done}).", done.value, opens
                )
            )
            n += 2
    entries.append(TranscriptEntry(_id(n), "candidate", "The current answer.", phase.value))
    return entries


def _context(phase: Phase, *, per_phase: int = 2) -> TurnContext:
    transcript = _transcript(phase, per_phase=per_phase)
    current = transcript[-1].message_id
    inputs = TurnInputs(
        session_id=uuid.uuid4(),
        turn_id=uuid.uuid4(),
        candidate_message_id=current,
        scenario=SCENARIO,
        current_phase=phase.value,
        phase_turn_count=0,
        phase_active_ms=0,
        active_since=NOW,
        domain_state=DomainState(),
        transcript=transcript,
        evidence_message_ids=frozenset({str(current)}),
    )
    return build_turn_context(inputs, now=NOW)


def _summaries(phase: Phase) -> tuple[PriorPhaseSummary, ...]:
    return tuple(
        PriorPhaseSummary(
            phase=done,
            content=PhaseSummaryContent(
                summary_text=f"SUMMARY-OF-{done.value}",
                facts=(
                    StructuredFact(
                        kind="constraint",
                        statement=f"FACT-OF-{done.value}",
                        evidence_message_ids=(_id(1),),
                    ),
                ),
            ),
        )
        for done in PHASES[: PHASES.index(phase)]
    )


# --- The policy -------------------------------------------------------------------------


def test_the_policy_is_the_decision_policy_with_the_raw_transcript_instead_of_summaries() -> None:
    expected = {
        kind: priority
        for kind, priority in DECISION_POLICY.inputs.items()
        if kind != "prior_phase_summaries"
    }
    expected["completed_phase_transcript"] = Priority.P0
    assert dict(FULL_HISTORY_DECISION_POLICY.inputs) == expected
    assert FULL_HISTORY_DECISION_POLICY.task == "decision"
    assert FULL_HISTORY_DECISION_POLICY.version == "decision-context-full-history@2"


# --- The pack ---------------------------------------------------------------------------


@pytest.mark.parametrize("phase", LATER_PHASES, ids=lambda p: p.value)
def test_the_pack_holds_every_message_of_the_session_in_order(phase: Phase) -> None:
    context = _context(phase)
    pack = full_history_decision_pack(context)
    messages = [item for item in pack.items if item.role in ("user", "assistant")]
    assert [item.id for item in messages] == [str(e.message_id) for e in context.transcript]
    assert [item.content for item in messages] == [e.content for e in context.transcript]


@pytest.mark.parametrize("phase", LATER_PHASES, ids=lambda p: p.value)
def test_completed_phases_are_p0_and_the_current_phase_keeps_its_runtime_priorities(
    phase: Phase,
) -> None:
    context = _context(phase)
    pack = full_history_decision_pack(context)
    current_ids = {str(e.message_id) for e in context.phase_messages()}
    for item in pack.items:
        if item.role not in ("user", "assistant"):
            continue
        if item.id in current_ids:
            assert item.source == "current_phase_messages"
            essential = item.id == str(context.candidate_message_id)
            assert item.priority is (Priority.P0 if essential else Priority.P2)
        else:
            assert item.source == "completed_phase_transcript"
            assert item.priority is Priority.P0


@pytest.mark.parametrize("phase", LATER_PHASES, ids=lambda p: p.value)
def test_the_pack_has_no_summaries_and_no_facts_even_when_the_context_has_them(
    phase: Phase,
) -> None:
    context = _context(phase)
    with_summaries = replace(context, summaries=_summaries(phase))
    pack = full_history_decision_pack(with_summaries)
    assert pack.by_source("prior_phase_summaries") == ()
    (facts,) = pack.by_source("structured_facts")
    assert facts.content == "[]"
    text = " ".join(item.content for item in pack.items)
    assert "SUMMARY-OF-" not in text
    assert "FACT-OF-" not in text


@pytest.mark.parametrize("phase", PHASES, ids=lambda p: p.value)
def test_everything_else_is_the_runtime_decision_pack(phase: Phase) -> None:
    """Same template, checklist, knowledge and problem: the arms differ only in history."""
    context = _context(phase)
    runtime = decision_pack(context)
    baseline = full_history_decision_pack(context)
    history = {"completed_phase_transcript", "current_phase_messages", "prior_phase_summaries"}
    assert [i for i in baseline.items if i.source not in history] == [
        i for i in runtime.items if i.source not in history
    ]
    assert baseline.policy_version == FULL_HISTORY_DECISION_POLICY.version


def test_in_the_first_phase_the_baseline_and_the_runtime_send_the_same_messages() -> None:
    context = _context(Phase.PROBLEM_INTRODUCTION)
    assert render_pack(full_history_decision_pack(context)) == render_pack(decision_pack(context))


@pytest.mark.parametrize("phase", LATER_PHASES, ids=lambda p: p.value)
def test_the_pack_renders_with_the_decision_prompt_and_escapes_every_candidate_message(
    phase: Phase,
) -> None:
    context = _context(phase)
    rendered = render_pack(full_history_decision_pack(context))
    system, *transcript = rendered
    assert system.role == "system"
    assert "Summaries of earlier phases:\n\n(none)" in system.content
    assert "<structured_facts>\n[]\n</structured_facts>" in system.content
    expected = [
        ChatMessage(
            role="user" if e.role == "candidate" else "assistant",
            content=(
                candidate_message(str(e.message_id), e.content)
                if e.role == "candidate"
                else e.content
            ),
        )
        for e in context.transcript
    ]
    assert transcript == expected


# --- Budget (A18: D8 unchanged, completed phases never compressed) ---------------------


class CharCounter:
    async def count(self, *, model: str, messages: list[ChatMessage]) -> TokenEstimate:
        return TokenEstimate(
            tokens=sum(len(m.content) for m in messages),
            estimator="fake",
            tokenizer_fallback=False,
        )


def _budget(input_budget: int) -> Budget:
    return Budget(
        task="decision", provider="openai", W=200_000, R=1024, m=0.15, input_budget=input_budget
    )


async def test_a_full_history_that_does_not_fit_fails_instead_of_eliding_earlier_phases() -> None:
    context = _context(Phase.DEEP_DIVE, per_phase=6)
    pack = full_history_decision_pack(context)
    rendered = sum(len(m.content) for m in render_pack(pack))
    with pytest.raises(LlmError) as raised:
        await fit_pack(
            pack, budget=_budget(rendered - 1), model="m", counter=CharCounter(), render=render_pack
        )
    assert raised.value.code == "context_budget_exceeded"


async def test_a_full_history_that_fits_is_sent_whole() -> None:
    context = _context(Phase.DEEP_DIVE, per_phase=6)
    pack = full_history_decision_pack(context)
    fitted = await fit_pack(
        pack, budget=_budget(1_000_000), model="m", counter=CharCounter(), render=render_pack
    )
    assert fitted.pack == pack
    assert all(entry.action == "kept" for entry in fitted.meta.items)


# --- The prepared call ------------------------------------------------------------------


def _gateway() -> LlmGateway:
    models = ModelConfig(fast="f", balanced="b", quality="q")
    return LlmGateway("openai", FakeLlmAdapter("openai", script=[]), model_config=models)


@pytest.mark.parametrize("phase", LATER_PHASES, ids=lambda p: p.value)
async def test_the_prepared_call_uses_the_runtime_prompt_and_current_phase_evidence(
    phase: Phase,
) -> None:
    context = _context(phase)
    prepared = await prepare_full_history_decision(_gateway(), context, log_context={})
    assert prepared.prompt_ref == prompt_ref_for("decision", phase)
    assert prepared.messages == render_pack(full_history_decision_pack(context))
    assert prepared.context_meta["policy_version"] == "decision-context-full-history@2"
    # A5: only current-phase candidate messages are coverage evidence, as at runtime.
    assert prepared.evidence_message_ids == frozenset({str(context.candidate_message_id)})
