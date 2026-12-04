"""The decision and response prompts of a decision-first turn (M02 D10).

**Files.** Git-versioned Markdown under ``backend/app/prompts/``: the shared
rules, one task file per call and one rules file per phase and call. Which
files a call joins, and in which order, comes from ``manifest.yaml`` (M03 D2):
the system message is the task's parts for the phase, joined.
``ChatPromptTemplate`` (f-string format) fills the task file's ``{variables}``;
a test keeps every other ``{`` out of the files.

**Versions (M03 A2).** A call records ``prompt_id`` = the task (``decision``),
``prompt_version`` = ``<task>@<N>`` from the manifest and ``prompt_sha256`` =
the digest of the joined template it used. ``lock.json`` pins every file, so a
changed text without a version bump stops the app at startup. M02 rows keep
their old per-file format (``2+rules@2+phase.deep_dive@1``).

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

Both go through ``escape_untrusted_text`` (``app.context.untrusted``), the one
escaping helper, so neither can open or close a tag. The shared rules say that
tagged text is data.

**Context packs (M03).** ``render_pack`` renders a policy-built ``ContextPack``
(``app.interview.context_policy``) with the same template rules. The live turn
still uses ``decision_prompt`` and ``response_prompt`` until M03-T04 switches it
to packs; the packs' D4 inputs need template slots that only T04 adds.
"""

from functools import cache
from typing import Literal

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from app.content.prompts import PROMPTS_DIR, default_registry
from app.context.models import ContextPack
from app.context.untrusted import candidate_message, escape_untrusted_text
from app.interview.context_policy import (
    PHASE_TITLES,
    TEMPLATE_SOURCES,
    checklist_text,
    response_phase_for,
    time_note,
)
from app.interview.domain.decision import ApprovedAction
from app.interview.domain.phases import Phase
from app.interview.service import TranscriptEntry
from app.interview.workflow.context import TurnContext
from app.llm.contracts import ChatMessage, PromptRef

# Re-exported: tests, the eval judge and the call sites import them from here.
__all__ = [
    "PHASE_TITLES",
    "PROMPTS_DIR",
    "decision_prompt",
    "escape_untrusted_text",
    "render_pack",
    "response_prompt",
    "summary_prompt_ref",
]

type Call = Literal["decision", "response"]


def _chat_template(system: str) -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages(
        [("system", system), MessagesPlaceholder("transcript")], template_format="f-string"
    )


@cache
def _template(call: Call, phase: Phase) -> ChatPromptTemplate:
    return _chat_template(default_registry().source(call, phase.value).template)


def _prompt_ref(call: Call, phase: Phase) -> PromptRef:
    source = default_registry().source(call, phase.value)
    return PromptRef(
        prompt_id=source.prompt_id,
        prompt_version=source.prompt_version,
        prompt_sha256=source.sha256,
    )


def summary_prompt_ref() -> PromptRef:
    """What a phase summary call records: the manifest task ``summary`` (M03 D2)."""
    source = default_registry().source("summary")
    return PromptRef(
        prompt_id=source.prompt_id,
        prompt_version=source.prompt_version,
        prompt_sha256=source.sha256,
    )


def _transcript(entries: tuple[TranscriptEntry, ...]) -> list[BaseMessage]:
    messages: list[BaseMessage] = []
    for entry in entries:
        if entry.role == "candidate":
            messages.append(
                HumanMessage(content=candidate_message(str(entry.message_id), entry.content))
            )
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


def decision_prompt(context: TurnContext) -> tuple[list[ChatMessage], PromptRef]:
    phase = context.phase
    snapshot = context.snapshot
    messages = _template("decision", phase).format_messages(
        scenario_title=snapshot.scenario.title,
        problem=snapshot.problem_markdown.strip(),
        knowledge=snapshot.knowledge_markdown.strip(),
        phase_title=PHASE_TITLES[phase],
        turn_number=context.phase_turn_count + 1,
        max_turns=context.limits.max_turns,
        time_note=time_note(context),
        hints_used=context.domain_state.hints_used_in(phase),
        checklist=checklist_text(context),
        transcript=_transcript(context.transcript),
    )
    return _chat_messages(messages), _prompt_ref("decision", phase)


def response_prompt(
    context: TurnContext, approved: ApprovedAction
) -> tuple[list[ChatMessage], PromptRef]:
    rules_phase, action = response_phase_for(context.phase, approved)
    messages = _template("response", rules_phase).format_messages(
        action=action,
        response_brief=escape_untrusted_text(approved.response_brief.strip()) or "(none)",
        hint_text=approved.hint_text or "(none)",
        transcript=_transcript(context.phase_messages()),
    )
    return _chat_messages(messages), _prompt_ref("response", rules_phase)


def render_pack(pack: ContextPack) -> list[ChatMessage]:
    """A context pack as chat messages, with the M02 template rules (M03 D3, A1).

    * The system message is the pack's template items (rules, task and phase
      instructions) joined in pack order, as an f-string ``ChatPromptTemplate``.
      They must be trusted: an untrusted item is never template text.
    * Every other ``system`` item fills the template variable named by its id.
      An untrusted value (the response brief) is escaped first. A value is a
      variable's *value*, so ``{`` or ``}`` in it is never read as a placeholder.
    * ``user`` items are candidate messages, always untrusted: each becomes its
      own ``<candidate_message id="...">`` element, escaped. ``assistant`` items
      are interviewer messages in their own role, verbatim, as in M02.

    Strict: a variable without an item, or a value item without a variable,
    raises ``ValueError``. Nothing in a pack is dropped silently (D10).
    """
    template_items = [i for i in pack.items if i.role == "system" and i.source in TEMPLATE_SOURCES]
    if any(not item.trusted for item in template_items):
        raise ValueError("an untrusted item cannot be template text")
    template = _chat_template("\n\n".join(item.content for item in template_items))
    values = {
        item.id: item.content if item.trusted else escape_untrusted_text(item.content)
        for item in pack.items
        if item.role == "system" and item.source not in TEMPLATE_SOURCES
    }
    variables = set(template.input_variables) - {"transcript"}
    if set(values) != variables:
        missing = sorted(variables - set(values))
        unused = sorted(set(values) - variables)
        raise ValueError(f"pack and template disagree: missing {missing}, unused {unused}")
    transcript: list[BaseMessage] = []
    for item in pack.items:
        if item.role == "user":
            if item.trusted:
                raise ValueError("a user item is candidate text and must be untrusted")
            transcript.append(HumanMessage(content=candidate_message(item.id, item.content)))
        elif item.role == "assistant":
            transcript.append(AIMessage(content=item.content))
    return _chat_messages(template.format_messages(**values, transcript=transcript))
