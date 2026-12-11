"""The worst case of the context that is never compressed (M03 A16, REA-127).

Some context is never compressed (D10): the structured facts (P0), the last
``KEEP_LAST_MESSAGES`` current-phase messages (P2 keeps them verbatim) and the
whole transcript of the phase a summary is made of (D5). These tests build that
context at the largest size the input limits allow and fit it with the real
mechanism (``fit_pack``), counted three ways, all local and keyless:

* the fake estimate (``ceil(chars / 4)`` + 4 per message), as in CI fake mode;
* LiteLLM's local counter for the two default models (``gpt-5.4-mini``,
  ``DeepSeek-V4.1-Flash-1017``), with their windows from the pinned model map.

**The worst case, by construction.**

* Decision and response, on the last turn the phase allows: every earlier
  phase with a 1500-character summary and 20 facts of 300 characters (the D6
  limits), and every current-phase message at its limit (8000-character
  candidate messages, D7; interviewer replies the size of the 1024-token
  response limit), starting with the reply that opened the phase (A15). Two
  phases: the last one (Trade-offs and wrap-up) has the most facts and is the
  largest pack; the deep dive has the most messages (12 turns), so P2 elides
  the older ones there. The 2048-token summary output limit keeps real facts
  below the D6 limits (one phase at the limits is about 2,150 tokens), so this
  is above what a session can store.
* Summary: a deep dive at its 12-turn limit with every message at its limit,
  and the earlier phases' facts at the D6 limits.

**The decision (A16).** The task caps cover this worst case: decision and
response 40,000, summary 64,000 tokens. Under the caps before A16 (24,000 /
12,000 / 32,000) the last-phase response and the summary failed with
``context_budget_exceeded``. When a
pack still cannot fit (a smaller model window, text that tokenizes badly), the
error is not retryable and its user action is ``none``: the overflow is usually
earlier-phase data that no edit of the message can shrink, so the text names
every way out instead of "shorten your message".
"""

import dataclasses
import uuid
from collections.abc import Callable

import pytest

from app.content.loader import CONTENT_DIR, load_catalog
from app.content.projection import ScenarioSnapshot, TurnProjection
from app.context.budget import Budget, compute_budget
from app.context.compression import FittedPack, fit_pack
from app.context.facts import MAX_STATEMENT_CHARS, StructuredFact
from app.context.limits import TASK_INPUT_CAPS, BudgetTask
from app.context.models import ContextPack, Priority
from app.context.ports import TokenEstimate
from app.context.summaries import MAX_FACTS, MAX_SUMMARY_CHARS, PhaseSummaryContent
from app.interview.context_policy import (
    PriorPhaseSummary,
    decision_pack,
    response_pack,
    summary_pack,
)
from app.interview.domain.decision import MAX_RESPONSE_BRIEF_CHARS, ApprovedAction
from app.interview.domain.phases import DEFAULT_LIMITS, INTERVIEW_PHASE_ORDER, Phase
from app.interview.events import error_data
from app.interview.service import MAX_CONTENT_CHARS, TranscriptEntry
from app.interview.workflow.prompts import render_pack
from app.llm.adapters import litellm_common
from app.llm.contracts import ChatMessage, ModelWindow
from app.llm.errors import LlmError
from app.llm.fake import FAKE_MODEL_WINDOW, FakeLlmAdapter
from tests.content_fixtures import SCENARIO_ID
from tests.unit.test_context_policy import turn_context

SNAPSHOT = ScenarioSnapshot.from_scenario(load_catalog(CONTENT_DIR).get(SCENARIO_ID))  # type: ignore[arg-type]
# The turn's view (M03 A17): what the packs get. SNAPSHOT stays for leak checks.
SCENARIO = TurnProjection.from_snapshot(SNAPSHOT)
PHASES = list(INTERVIEW_PHASE_ORDER)
LAST = Phase.TRADEOFFS_WRAPUP

# An interviewer reply the size of the 1024-token response limit (about 4 characters a token).
REPLY_CHARS = 4400
# The caps before A16, to show the worst case did not fit them.
CAPS_BEFORE_A16: dict[BudgetTask, int] = {"decision": 24_000, "response": 12_000, "summary": 32_000}
# REA-36: a structured call costs up to about 425 tokens more than the estimate
# (its JSON schema); the budget does not reserve it, so the worst case must leave it free.
STRUCTURED_OVERHEAD = 425

PROSE = (
    "We keep the write path simple: the API node validates the request, assigns a 64-bit id "
    "from the sequence service and writes the row to the primary region. Reads go through a "
    "regional cache with a five minute TTL, and a miss falls back to the nearest replica. "
    "During a regional outage we fail over by DNS, accept a short window of stale reads and "
    "replay the write-ahead log once the primary is back. Analytics events go to a queue so "
    "the redirect itself never waits on them; consumers aggregate per link every minute. "
)


def prose(chars: int) -> str:
    return (PROSE * (chars // len(PROSE) + 1))[:chars]


# --- Counters (local, keyless) -----------------------------------------------------------


class FakeCounter:
    """The fake adapter's estimate, as fake mode counts."""

    async def count(self, *, model: str, messages: list[ChatMessage]) -> TokenEstimate:
        count = FakeLlmAdapter("openai", script=[]).count_tokens(model, messages)
        return TokenEstimate(count.tokens, count.estimator, count.tokenizer_fallback)


class LocalCounter:
    """LiteLLM's local ``token_counter`` for one provider: no network, no key."""

    def __init__(self, provider: str) -> None:
        self._provider = provider

    async def count(self, *, model: str, messages: list[ChatMessage]) -> TokenEstimate:
        count = litellm_common.count_message_tokens(model, messages, provider=self._provider)
        return TokenEstimate(count.tokens, count.estimator, count.tokenizer_fallback)


@dataclasses.dataclass(frozen=True)
class Setup:
    provider: str
    model: str
    window: Callable[[], ModelWindow]
    counter: Callable[[], FakeCounter | LocalCounter]


SETUPS = {
    "fake": Setup("openai", "fake-model", lambda: FAKE_MODEL_WINDOW, FakeCounter),
    "gpt-5.4-mini": Setup(
        "openai",
        "openai/gpt-5.4-mini",
        lambda: litellm_common.model_window("openai/gpt-5.4-mini"),
        lambda: LocalCounter("openai"),
    ),
    "deepseek": Setup(
        "baseten",
        "baseten/deepseek-ai/DeepSeek-V4.1-Flash-1017",
        lambda: litellm_common.model_window("baseten/deepseek-ai/DeepSeek-V4.1-Flash-1017"),
        lambda: LocalCounter("baseten"),
    ),
}


def budget_of(setup: Setup, task: BudgetTask) -> Budget:
    return compute_budget(
        task=task, provider=setup.provider, window=setup.window(), configured_max_input_tokens=None
    )


async def fit(setup: Setup, pack: ContextPack, budget: Budget) -> FittedPack:
    return await fit_pack(
        pack, budget=budget, model=setup.model, counter=setup.counter(), render=render_pack
    )


# --- The worst case ---------------------------------------------------------------------


def summaries_at_the_limits(phase: Phase) -> list[PriorPhaseSummary]:
    """Every phase before ``phase``: a full ``summary_text`` and the D6 maximum of facts."""
    return [
        PriorPhaseSummary(
            phase=earlier,
            content=PhaseSummaryContent(
                summary_text=prose(MAX_SUMMARY_CHARS),
                facts=tuple(
                    StructuredFact(
                        kind="nonfunctional_req",
                        statement=prose(MAX_STATEMENT_CHARS),
                        evidence_message_ids=(uuid.uuid4(),),
                    )
                    for _ in range(MAX_FACTS)
                ),
            ),
        )
        for earlier in PHASES[: PHASES.index(phase)]
    ]


def turns_at_the_limits(phase: Phase, turns: int, *, opening_reply: bool) -> list[TranscriptEntry]:
    """``turns`` turns of ``phase`` with every message at its limit, in order."""
    entries: list[TranscriptEntry] = []
    if opening_reply:  # A15: the reply that opened the phase
        entries.append(TranscriptEntry(uuid.uuid4(), "assistant", prose(REPLY_CHARS), phase.value))
    for n in range(turns):
        entries.append(
            TranscriptEntry(uuid.uuid4(), "candidate", prose(MAX_CONTENT_CHARS), phase.value)
        )
        if n < turns - 1 or not opening_reply:
            entries.append(
                TranscriptEntry(uuid.uuid4(), "assistant", prose(REPLY_CHARS), phase.value)
            )
    return entries


def worst_turn_packs(phase: Phase = LAST) -> dict[BudgetTask, ContextPack]:
    """The decision and response packs of the last turn ``phase`` allows."""
    transcript = turns_at_the_limits(phase, DEFAULT_LIMITS[phase].max_turns, opening_reply=True)
    context = turn_context(phase, transcript)
    summaries = summaries_at_the_limits(phase)
    hint = SNAPSHOT.hints.hints[0]
    approved = ApprovedAction.model_validate(
        {
            "action": "give_hint",
            "exit_reason": None,
            "from_phase": None,
            "to_phase": None,
            "unmet_item_ids": [],
            "coverage_updates": [],
            "hint_id": hint.id,
            "hint_text": hint.text,
            "focus_item_id": None,
            "response_brief": prose(MAX_RESPONSE_BRIEF_CHARS),
        }
    )
    return {
        "decision": decision_pack(context, summaries=summaries),
        "response": response_pack(context, approved, summaries=summaries),
    }


def worst_summary_pack(turns: int) -> ContextPack:
    """The summary of a deep dive of ``turns`` turns, every message at its limit."""
    return summary_pack(
        scenario=SCENARIO,
        phase=Phase.DEEP_DIVE,
        messages=turns_at_the_limits(Phase.DEEP_DIVE, turns, opening_reply=False),
        facts=[
            fact
            for summary in summaries_at_the_limits(Phase.DEEP_DIVE)
            for fact in summary.content.facts
        ],
    )


def assert_essential_kept(fitted: FittedPack, pack: ContextPack) -> None:
    """D10: P0 and P1 are sent byte for byte; only P2 to P5 carry another action."""
    actions = {entry.item_id: entry.action for entry in fitted.meta.items}
    for item in pack.items:
        if item.priority in (Priority.P0, Priority.P1):
            assert actions[item.id] == "kept", item.id
            assert fitted.pack.item(item.id) == item


# --- Tests -------------------------------------------------------------------------------


def test_the_caps_after_a16() -> None:
    """The report caps are tested in ``test_report_evaluation``."""
    interview = {task: cap for task, cap in TASK_INPUT_CAPS.items() if "report" not in task}
    assert interview == {"decision": 40_000, "response": 40_000, "summary": 64_000}


@pytest.mark.parametrize("name", list(SETUPS))
@pytest.mark.parametrize("task", ["decision", "response"])
@pytest.mark.parametrize("phase", [LAST, Phase.DEEP_DIVE])
async def test_the_worst_turn_pack_fits(name: str, task: BudgetTask, phase: Phase) -> None:
    """The last phase has the most facts (five phases of them); the deep dive has
    the most messages (12 turns), so only there P2 has to elide older ones."""
    setup = SETUPS[name]
    pack = worst_turn_packs(phase)[task]
    budget = budget_of(setup, task)
    assert budget.input_budget == TASK_INPUT_CAPS[task]  # the cap binds, not the window

    fitted = await fit(setup, pack, budget)

    assert_essential_kept(fitted, pack)
    assert fitted.meta.estimated_input_tokens + STRUCTURED_OVERHEAD <= budget.input_budget
    if phase is Phase.DEEP_DIVE:
        elided = [entry for entry in fitted.meta.items if entry.action == "elided"]
        assert elided  # the older messages went first, each with a record


@pytest.mark.parametrize("name", list(SETUPS))
async def test_the_worst_response_pack_did_not_fit_the_cap_before_a16(name: str) -> None:
    setup = SETUPS[name]
    budget = dataclasses.replace(
        budget_of(setup, "response"), input_budget=CAPS_BEFORE_A16["response"]
    )
    with pytest.raises(LlmError) as raised:
        await fit(setup, worst_turn_packs()["response"], budget)
    assert raised.value.code == "context_budget_exceeded"


@pytest.mark.parametrize("name", list(SETUPS))
async def test_the_worst_summary_pack_fits_and_did_not_fit_before_a16(name: str) -> None:
    setup = SETUPS[name]
    pack = worst_summary_pack(DEFAULT_LIMITS[Phase.DEEP_DIVE].max_turns)
    budget = budget_of(setup, "summary")
    assert budget.input_budget == TASK_INPUT_CAPS["summary"]

    fitted = await fit(setup, pack, budget)
    assert_essential_kept(fitted, pack)
    assert {entry.action for entry in fitted.meta.items} == {"kept"}  # all P0, sent whole
    assert fitted.meta.estimated_input_tokens + STRUCTURED_OVERHEAD <= budget.input_budget

    before = dataclasses.replace(budget, input_budget=CAPS_BEFORE_A16["summary"])
    with pytest.raises(LlmError) as raised:
        await fit(setup, pack, before)
    assert raised.value.code == "context_budget_exceeded"


async def test_context_that_still_cannot_fit_points_past_the_message() -> None:
    """A deep dive far over its turn limit (a scenario may raise it) outgrows the
    summary cap: the turn fails, and the user is not told to shorten the message."""
    setup = SETUPS["fake"]
    with pytest.raises(LlmError) as raised:
        await fit(setup, worst_summary_pack(24), budget_of(setup, "summary"))
    assert raised.value.code == "context_budget_exceeded"

    data = error_data("context_budget_exceeded")
    assert (data.retryable, data.user_action) == (False, "none")
    assert "finish the interview" in data.message
    assert "start a new session" in data.message
