"""The fixed synthetic pack set, built with the app's own policies (REA-36).

Each pack is what the app would build for that call: ``decision_pack``,
``response_pack`` or ``summary_pack`` from ``app.interview.context_policy``,
over the url-shortener scenario of this checkout and the synthetic
conversation in ``data/conversation.json``. Ids are fixed integers turned into
UUIDs, so a pack is the same on every run and every machine.
"""

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from itertools import cycle, islice
from pathlib import Path
from typing import Any, Literal

from app.content.loader import CONTENT_DIR, load_catalog
from app.content.projection import ScenarioSnapshot
from app.context.facts import StructuredFact
from app.context.models import ContextPack
from app.context.summaries import PhaseSummaryContent
from app.interview.context_policy import decision_pack, response_pack, summary_pack
from app.interview.domain.decision import ApprovedAction
from app.interview.domain.phases import INTERVIEW_PHASE_ORDER, Phase
from app.interview.domain.state import DomainState
from app.interview.service import TranscriptEntry, TurnInputs
from app.interview.workflow.context import PriorPhaseSummary, TurnContext, build_turn_context

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
PACK_SET_FILE = DATA_DIR / "pack_set.json"
CONVERSATION_FILE = DATA_DIR / "conversation.json"

type Task = Literal["decision", "response", "summary"]

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
PHASES: tuple[Phase, ...] = tuple(INTERVIEW_PHASE_ORDER)
# Every pack's approved action for the response task: a plain follow-up question.
RESPONSE_BRIEF = "Ask how the redirect path stays fast when a single link suddenly goes viral."


@dataclass(frozen=True)
class PackSpec:
    id: str
    task: Task
    phase: Phase
    # Current-phase messages (decision, response) or the completed phase's raw
    # messages (summary), interviewer and candidate in turn, ending with the candidate.
    messages: int


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@cache
def _set() -> dict[str, Any]:
    data: dict[str, Any] = _read(PACK_SET_FILE)
    return data


@cache
def _conversation() -> dict[str, Any]:
    phases: dict[str, Any] = _read(CONVERSATION_FILE)["phases"]
    return phases


def load_pack_set() -> tuple[PackSpec, ...]:
    specs = []
    for raw in _set()["packs"]:
        spec = PackSpec(raw["id"], raw["task"], Phase(raw["phase"]), int(raw["messages"]))
        if spec.messages < 2 or spec.messages % 2:
            raise ValueError(f"{spec.id}: messages must be an even number of at least 2")
        specs.append(spec)
    return tuple(specs)


@cache
def snapshot() -> ScenarioSnapshot:
    scenario = load_catalog(CONTENT_DIR).get(_set()["scenario_id"])
    if scenario is None:
        raise ValueError("the pack set's scenario is not in content/")
    return ScenarioSnapshot.from_scenario(scenario)


class _Ids:
    """Fixed ids: 1, 2, 3, ... as UUIDs, in the order the pack is built."""

    def __init__(self) -> None:
        self._next = 0

    def __call__(self) -> uuid.UUID:
        self._next += 1
        return uuid.UUID(int=self._next)


def _messages(phase: Phase, count: int, ids: _Ids) -> list[TranscriptEntry]:
    """``count`` messages of ``phase``, cycling through its exchanges in order."""
    exchanges = _conversation()[phase.value]["exchanges"]
    entries = []
    for exchange in islice(cycle(exchanges), count // 2):
        entries.append(TranscriptEntry(ids(), "assistant", exchange["assistant"], phase.value))
        entries.append(TranscriptEntry(ids(), "candidate", exchange["candidate"], phase.value))
    return entries


def _summary(phase: Phase, evidence: uuid.UUID) -> PhaseSummaryContent:
    raw = _conversation()[phase.value]["summary"]
    return PhaseSummaryContent(
        summary_text=raw["summary_text"],
        facts=tuple(
            StructuredFact(
                kind=fact["kind"],
                statement=fact["statement"],
                value=fact["value"],
                evidence_message_ids=(evidence,),
            )
            for fact in raw["facts"]
        ),
    )


def _earlier(phase: Phase, ids: _Ids) -> tuple[list[TranscriptEntry], list[PriorPhaseSummary]]:
    """One exchange and the summary of every phase before ``phase``."""
    transcript: list[TranscriptEntry] = []
    summaries = []
    for earlier in PHASES[: PHASES.index(phase)]:
        exchange = _messages(earlier, 2, ids)
        transcript += exchange
        summaries.append(PriorPhaseSummary(earlier, _summary(earlier, exchange[1].message_id)))
    return transcript, summaries


def _turn(spec: PackSpec, ids: _Ids) -> tuple[TurnContext, list[PriorPhaseSummary]]:
    transcript, summaries = _earlier(spec.phase, ids)
    transcript += _messages(spec.phase, spec.messages, ids)
    current = [e for e in transcript if e.phase == spec.phase.value and e.role == "candidate"]
    inputs = TurnInputs(
        session_id=uuid.UUID(int=10**9),
        turn_id=uuid.UUID(int=10**9 + 1),
        candidate_message_id=transcript[-1].message_id,
        snapshot=snapshot(),
        current_phase=spec.phase.value,
        phase_turn_count=len(current) - 1,
        phase_active_ms=0,
        active_since=NOW,
        domain_state=DomainState(),
        transcript=transcript,
        evidence_message_ids=frozenset(str(e.message_id) for e in current),
    )
    return build_turn_context(inputs, now=NOW), summaries


def _approved() -> ApprovedAction:
    return ApprovedAction(
        action="ask_question",
        exit_reason=None,
        from_phase=None,
        to_phase=None,
        unmet_item_ids=[],
        coverage_updates=[],
        hint_id=None,
        hint_text=None,
        focus_item_id=None,
        response_brief=RESPONSE_BRIEF,
    )


def build_pack(spec: PackSpec) -> ContextPack:
    ids = _Ids()
    if spec.task == "summary":
        _, summaries = _earlier(spec.phase, ids)
        return summary_pack(
            snapshot=snapshot(),
            phase=spec.phase,
            messages=_messages(spec.phase, spec.messages, ids),
            facts=[fact for summary in summaries for fact in summary.content.facts],
        )
    context, summaries = _turn(spec, ids)
    if spec.task == "decision":
        return decision_pack(context, summaries=summaries)
    return response_pack(context, _approved(), summaries=summaries)
