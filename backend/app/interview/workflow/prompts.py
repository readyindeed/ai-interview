"""The decision and response prompts of a decision-first turn (M02 D10).

**Files.** Git-versioned Markdown under ``backend/app/prompts/``: the shared
rules, one task file per call and one rules file per phase and call. A call's
system message is the three files joined in that order. ``ChatPromptTemplate``
(f-string format) fills the task file's ``{variables}``; a test keeps every
other ``{`` out of the files. Each call records its prompt as
``decision@1+rules@1+phase.<phase>@1`` (``prompt_id`` ``decision``, the rest as
``prompt_version``), so an ``llm_calls`` row names every file it used.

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

**Candidate text is data.** It only ever appears in ``user`` messages, wrapped
in ``<candidate_message id="...">``, with ``&`` and ``<`` escaped so it cannot
close its own tag. The id is what coverage evidence cites.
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
PROMPT_VERSION = "1"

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
            _read(f"shared/rules.v{PROMPT_VERSION}.md"),
            _read(f"{call}/{call}.v{PROMPT_VERSION}.md"),
            _read(f"{call}/phases/{phase}.v{PROMPT_VERSION}.md"),
        )
    )
    return ChatPromptTemplate.from_messages(
        [("system", system), MessagesPlaceholder("transcript")], template_format="f-string"
    )


def _prompt_ref(call: Call, phase: Phase) -> PromptRef:
    return PromptRef(
        prompt_id=call,
        prompt_version=f"{PROMPT_VERSION}+rules@{PROMPT_VERSION}+phase.{phase}@{PROMPT_VERSION}",
    )


def escape_candidate_text(text: str) -> str:
    """``&`` and ``<`` escaped, so the text cannot open or close a tag."""
    return text.replace("&", "&amp;").replace("<", "&lt;")


def _transcript(entries: tuple[TranscriptEntry, ...]) -> list[BaseMessage]:
    messages: list[BaseMessage] = []
    for entry in entries:
        if entry.role == "candidate":
            tagged = (
                f'<candidate_message id="{entry.message_id}">'
                f"{escape_candidate_text(entry.content)}</candidate_message>"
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
        response_brief=approved.response_brief.strip() or "(none)",
        hint_text=approved.hint_text or "(none)",
        transcript=_transcript(context.phase_messages()),
    )
    return _chat_messages(messages), _prompt_ref("response", rules_phase)
