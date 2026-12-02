"""The decision and response prompts of a decision-first turn (M02 D10).

**Files.** Git-versioned Markdown under ``backend/app/prompts/``: the shared
rules, one task file per call and one rules file per phase and call. A call's
system message is the three files joined in that order. ``ChatPromptTemplate``
(f-string format) fills the task file's ``{variables}``; a test keeps every
other ``{`` out of the files. Each call records its prompt as
``decision@2+rules@2+phase.<phase>@1`` (``prompt_id`` ``decision``, the rest as
``prompt_version``), so an ``llm_calls`` row names every file it used.

**Versions.** Every file has its own version (``FILE_VERSIONS``). A change to a
file adds a new ``.v<n>.md`` next to the old one instead of editing it, so an
``llm_calls`` row keeps naming the text that was sent. REA-27 hardened the
shared rules and both task files (v2); the phase files are still v1.

**Information policy (D10).**

* The decision sees the problem, ``knowledge.md``, the current phase's
  checklist with each item's status, the phase's limits and the whole
  transcript.
* The response sees only the shared rules, the rules of the phase it speaks
  for, the approved action, the response brief, the approved hint text and the
  messages of the current phase. Never ``knowledge.md``, the checklist or the
  reference design: what the candidate hears comes from the brief.
* On a turn that advances, the response uses the **next** phase's rules; on the
  turn that completes the interview it uses the ``tradeoffs_wrapup`` rules and
  the ``close_interview`` action (module spec §13).

**Untrusted text is data (D10, REA-27).** Two inputs are untrusted:

* candidate text, which only ever appears in ``user`` messages, wrapped in
  ``<candidate_message id="...">``. The id is what coverage evidence cites;
* the response brief, model output written after reading candidate text, which
  appears in the response's system message inside ``<response_brief>``. For an
  untrusted intent the guard has already replaced it with a fixed text.

Both go through ``escape_untrusted_text``, the one escaping helper, so neither
can open or close a tag. The shared rules say that tagged text is data.
"""

from functools import cache
from pathlib import Path
from typing import Literal

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from app.content.schemas import PhaseConfig
from app.interview.domain.decision import ApprovedAction
from app.interview.domain.phases import Phase, content_phase
from app.interview.service import TranscriptEntry
from app.interview.workflow.context import TurnContext
from app.llm.contracts import ChatMessage, PromptRef

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"
# The version of each file in use: ``shared/rules.v2.md``, ``decision/decision.v2.md``...
FILE_VERSIONS: dict[str, int] = {"rules": 2, "decision": 2, "response": 2, "phase": 1}

type Call = Literal["decision", "response"]

PHASE_TITLES: dict[Phase, str] = {
    Phase.PROBLEM_INTRODUCTION: "Problem introduction",
    Phase.REQUIREMENTS_CLARIFICATION: "Requirements clarification",
    Phase.CAPACITY_ESTIMATION: "Capacity estimation",
    Phase.HIGH_LEVEL_DESIGN: "High-level design",
    Phase.DEEP_DIVE: "Deep dive",
    Phase.TRADEOFFS_WRAPUP: "Trade-offs and wrap-up",
}


@cache
def _read(relative: str) -> str:
    return (PROMPTS_DIR / relative).read_text(encoding="utf-8").strip()


@cache
def _template(call: Call, phase: Phase) -> ChatPromptTemplate:
    system = "\n\n".join(
        (
            _read(f"shared/rules.v{FILE_VERSIONS['rules']}.md"),
            _read(f"{call}/{call}.v{FILE_VERSIONS[call]}.md"),
            _read(f"{call}/phases/{phase}.v{FILE_VERSIONS['phase']}.md"),
        )
    )
    return ChatPromptTemplate.from_messages(
        [("system", system), MessagesPlaceholder("transcript")], template_format="f-string"
    )


def _prompt_ref(call: Call, phase: Phase) -> PromptRef:
    return PromptRef(
        prompt_id=call,
        prompt_version=(
            f"{FILE_VERSIONS[call]}+rules@{FILE_VERSIONS['rules']}"
            f"+phase.{phase}@{FILE_VERSIONS['phase']}"
        ),
    )


def escape_untrusted_text(text: str) -> str:
    """``&`` and ``<`` escaped, so the text cannot open or close a tag.

    The only escaping of untrusted text in both prompts. Escaping ``<`` is
    enough: without it no tag, and no ``<|...|>`` role marker, can be written.
    """
    return text.replace("&", "&amp;").replace("<", "&lt;")


def _transcript(entries: tuple[TranscriptEntry, ...]) -> list[BaseMessage]:
    messages: list[BaseMessage] = []
    for entry in entries:
        if entry.role == "candidate":
            tagged = (
                f'<candidate_message id="{entry.message_id}">'
                f"{escape_untrusted_text(entry.content)}</candidate_message>"
            )
            messages.append(HumanMessage(content=tagged))
        else:
            messages.append(AIMessage(content=entry.content))
    return messages


_ROLES: dict[str, Literal["system", "user", "assistant"]] = {
    "system": "system",
    "human": "user",
    "ai": "assistant",
}


def _chat_messages(messages: list[BaseMessage]) -> list[ChatMessage]:
    """LangChain messages as the gateway's provider-neutral ones."""
    return [ChatMessage(role=_ROLES[m.type], content=str(m.content)) for m in messages]


def _checklist(config: PhaseConfig, context: TurnContext) -> str:
    lines = []
    for item in config.checklist:
        need = "required" if item.required else "optional"
        status = context.domain_state.status(context.phase, item.id)
        lines.append(f"- {item.id} ({need}, {status}): {item.label}")
    return "\n".join(lines)


def decision_prompt(context: TurnContext) -> tuple[list[ChatMessage], PromptRef]:
    phase = context.phase
    snapshot = context.snapshot
    config = snapshot.scenario.phases.for_phase(content_phase(phase))
    time_note = (
        "This phase is past its soft time target; nothing ends because of it, but keep moving."
        if context.over_soft_target
        else "This phase is within its soft time target."
    )
    messages = _template("decision", phase).format_messages(
        scenario_title=snapshot.scenario.title,
        problem=snapshot.problem_markdown.strip(),
        knowledge=snapshot.knowledge_markdown.strip(),
        phase_title=PHASE_TITLES[phase],
        turn_number=context.phase_turn_count + 1,
        max_turns=context.limits.max_turns,
        time_note=time_note,
        hints_used=context.domain_state.hints_used_in(phase),
        checklist=_checklist(config, context),
        transcript=_transcript(context.transcript),
    )
    return _chat_messages(messages), _prompt_ref("decision", phase)


def response_prompt(
    context: TurnContext, approved: ApprovedAction
) -> tuple[list[ChatMessage], PromptRef]:
    action: str = approved.action
    rules_phase = context.phase
    if approved.action == "advance_phase" and approved.to_phase is not None:
        if approved.to_phase is Phase.COMPLETED:
            action = "close_interview"  # the closing reply keeps the last phase's rules
        else:
            rules_phase = approved.to_phase
    messages = _template("response", rules_phase).format_messages(
        action=action,
        response_brief=escape_untrusted_text(approved.response_brief.strip()) or "(none)",
        hint_text=approved.hint_text or "(none)",
        transcript=_transcript(context.phase_messages()),
    )
    return _chat_messages(messages), _prompt_ref("response", rules_phase)
