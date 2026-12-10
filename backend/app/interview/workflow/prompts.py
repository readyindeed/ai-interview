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

**Information policy (M03 D4).** What each call sees is decided by the
policies in ``app.interview.context_policy`` and the packs they build; the
live turn also fits each pack to its budget (``app.interview.workflow.packing``).
``decision_prompt`` and ``response_prompt`` render the same packs whole, without
the budget step (tests and the prompt checks use them).

* The decision sees the problem, ``knowledge.md``, the current phase's
  checklist with each item's status, the phase's limits, the earlier phases'
  facts and summaries, and the messages of the current phase.
* The response sees the shared rules, the rules of the phase it speaks for,
  the problem, the earlier phases' facts and summaries, the approved action,
  the response brief, the approved hint text and the messages of the current
  phase. Never ``knowledge.md``, the checklist or the reference design.
* On a turn that advances, the response uses the **next** phase's rules and
  names that phase (A10); on the turn that completes the interview it uses the
  ``tradeoffs_wrapup`` rules and the ``close_interview`` action (module spec §13).

**Untrusted text is data (D10, REA-27, M03 A1).** Untrusted inputs are:

* candidate text, which only ever appears in ``user`` messages, wrapped in
  ``<candidate_message id="...">``. The id is what coverage evidence cites;
* the response brief, model output written after reading candidate text, which
  appears in the response's system message inside ``<response_brief>``. For an
  untrusted intent the guard has already replaced it with a fixed text;
* the earlier phases' summaries and structured facts, model output derived from
  candidate text, inside ``<phase_summary phase="...">`` and
  ``<structured_facts>`` (REA-31).

All go through ``escape_untrusted_text`` (``app.context.untrusted``), the one
escaping helper for them, so none can open or close a tag. The shared rules say
that tagged text is data.

**The canvas (M04 D11, D12; REA-75)** is the one untrusted value that is not
escaped here: ``app.canvas.projection`` already wrote every candidate string as
a JSON string with ``<``, ``>`` and ``&`` as JSON escapes, and wrapped it in
``<candidate_canvas ...>``. Escaping it again would break the wrapper.
``render_pack`` inserts it as is, after checking that nothing between the
wrapper's tags holds a ``<`` or an ``&``, so it could not close the wrapper
even if the renderer had a bug. A turn without a revision sends the trusted
``NO_CANVAS_TEXT`` instead.

**Tools (M05 D16; REA-80).** Two more files of the ``decision`` task are read
by path, not joined into the system message; the lock pins them under
``decision@N``, so neither can change without a version bump:

* ``decision/tools.v1.md``: one ``## <tool>`` section per tool. Its text is the
  ``description`` of that tool's ``ToolDefinition``; the ``parameters`` are the
  T01 argument schema. ``tool_definitions(phase)`` gives the tools the phase
  allows (D3), in the stable ``TOOL_SPECS`` order, and none in a tool-less phase.
* ``decision/finalize.v1.md``: ``FINALIZE_NOTE``, the trusted note the D13
  finalization step adds as a last ``system`` message: tools are unavailable.

Calls record the ``decision`` task's ref; a step with tools differs from one
without only in its ``tools`` parameter and the tool messages it carries.
"""

import functools
import re
from typing import Literal

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from app.canvas.projection import CANVAS_ITEM_ID, CLOSING_TAG
from app.content.prompts import PROMPTS_DIR, default_registry
from app.context.models import ContextItem, ContextPack
from app.context.untrusted import candidate_message, escape_untrusted_text
from app.interview.context_policy import (
    NOTHING_STAGED,
    PHASE_TITLES,
    SUMMARY_ITEM_PREFIX,
    TEMPLATE_SOURCES,
    decision_pack,
    response_pack,
    response_phase_for,
)
from app.interview.domain.decision import ApprovedAction
from app.interview.domain.phases import Phase
from app.interview.tools.authorization import tools_for_phase
from app.interview.tools.contracts import StagedEffects, ToolName
from app.interview.workflow.context import TurnContext
from app.llm.contracts import ChatMessage, PromptRef, ToolDefinition

# Re-exported: tests, the eval judge and the call sites import them from here.
__all__ = [
    "FINALIZE_NOTE",
    "PHASE_TITLES",
    "PROMPTS_DIR",
    "decision_prompt",
    "escape_untrusted_text",
    "prompt_ref_for",
    "render_pack",
    "response_prompt",
    "summary_prompt_ref",
    "tool_definitions",
]

TOOLS_PROMPT = "decision/tools.v1.md"
FINALIZE_PROMPT = "decision/finalize.v1.md"
FINALIZE_NOTE = (PROMPTS_DIR / FINALIZE_PROMPT).read_text(encoding="utf-8").strip()

type Call = Literal["decision", "response"]


def _chat_template(system: str) -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages(
        [("system", system), MessagesPlaceholder("transcript")], template_format="f-string"
    )


def prompt_ref_for(call: Call, phase: Phase) -> PromptRef:
    """What a decision or response call records: its manifest task and the
    digest of the template it joined for ``phase`` (M03 D2, A2)."""
    source = default_registry().source(call, phase.value)
    return PromptRef(
        prompt_id=source.prompt_id,
        prompt_version=source.prompt_version,
        prompt_sha256=source.sha256,
    )


@functools.cache
def _tool_descriptions() -> dict[ToolName, str]:
    """The ``## <tool>`` sections of ``tools.v1.md``; exactly one per tool."""
    text = (PROMPTS_DIR / TOOLS_PROMPT).read_text(encoding="utf-8")
    sections = re.split(r"^## ", text, flags=re.MULTILINE)[1:]
    found: dict[ToolName, str] = {}
    for section in sections:
        heading, _, body = section.partition("\n")
        name = ToolName(heading.strip())
        if name in found:
            raise ValueError(f"{TOOLS_PROMPT}: {name} is described twice")
        found[name] = body.strip()
    if set(found) != set(ToolName) or not all(found.values()):
        raise ValueError(f"{TOOLS_PROMPT} must describe every tool exactly once")
    return found


def tool_definitions(phase: Phase) -> tuple[ToolDefinition, ...]:
    """The tools a decision step in ``phase`` offers (D3); empty in a tool-less phase."""
    descriptions = _tool_descriptions()
    return tuple(
        ToolDefinition(
            name=spec.name.value,
            description=descriptions[spec.name],
            parameters=spec.json_schema(),
        )
        for spec in tools_for_phase(phase)
    )


def summary_prompt_ref() -> PromptRef:
    """What a phase summary call records: the manifest task ``summary`` (M03 D2)."""
    source = default_registry().source("summary")
    return PromptRef(
        prompt_id=source.prompt_id,
        prompt_version=source.prompt_version,
        prompt_sha256=source.sha256,
    )


_ROLES: dict[str, Literal["system", "user", "assistant"]] = {
    "system": "system",
    "human": "user",
    "ai": "assistant",
}


def _chat_messages(messages: list[BaseMessage]) -> list[ChatMessage]:
    """LangChain messages as the gateway's provider-neutral ones."""
    return [ChatMessage(role=_ROLES[m.type], content=str(m.content)) for m in messages]


def decision_prompt(context: TurnContext) -> tuple[list[ChatMessage], PromptRef]:
    """The decision pack of ``context`` rendered whole (no budget step)."""
    pack = decision_pack(context, summaries=context.summaries)
    return render_pack(pack), prompt_ref_for("decision", context.phase)


def response_prompt(
    context: TurnContext, approved: ApprovedAction, *, staged: StagedEffects = NOTHING_STAGED
) -> tuple[list[ChatMessage], PromptRef]:
    """The response pack of ``context`` and ``approved`` rendered whole (no budget step)."""
    rules_phase, _ = response_phase_for(context.phase, approved)
    pack = response_pack(context, approved, summaries=context.summaries, staged=staged)
    return render_pack(pack), prompt_ref_for("response", rules_phase)


def render_pack(pack: ContextPack) -> list[ChatMessage]:
    """A context pack as chat messages, with the M02 template rules (M03 D3, A1).

    * The system message is the pack's template items (rules, task and phase
      instructions) joined in pack order, as an f-string ``ChatPromptTemplate``.
      They must be trusted: an untrusted item is never template text.
    * Every other ``system`` item fills the template variable named by its id.
      An untrusted value (the response brief, the structured facts) is escaped
      first. A value is a variable's *value*, so ``{`` or ``}`` in it is never
      read as a placeholder.
    * Prior-phase summaries (one item per phase, so P3 compression can condense
      each) fill one variable, ``prior_phase_summaries``: each escaped inside
      ``<phase_summary phase="...">``, in pack order; ``(none)`` without any.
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
        item.id: _value(item)
        for item in pack.items
        if item.role == "system"
        and item.source not in TEMPLATE_SOURCES
        and item.source != "prior_phase_summaries"
    }
    variables = set(template.input_variables) - {"transcript"}
    summaries = pack.by_source("prior_phase_summaries")
    if summaries or "prior_phase_summaries" in variables:
        values["prior_phase_summaries"] = _phase_summaries(summaries)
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


def _value(item: ContextItem) -> str:
    """A ``system`` value item's text as it fills its variable."""
    if item.trusted:
        return item.content
    if item.source == "candidate_canvas":
        return _checked_canvas(item)
    return escape_untrusted_text(item.content)


_CANVAS_OPENING = "<candidate_canvas "


def _checked_canvas(item: ContextItem) -> str:
    """The projection as rendered, once it is certain no text can close its wrapper."""
    lines = item.content.splitlines()
    opening = lines[0] if lines else ""
    well_formed = (
        item.id == CANVAS_ITEM_ID
        and len(lines) >= 3
        and opening.startswith(_CANVAS_OPENING)
        and opening.endswith(">")
        and opening.count("<") == 1
        and "&" not in opening
        and lines[-1] == CLOSING_TAG
    )
    if not well_formed or any("<" in line or "&" in line for line in lines[1:-1]):
        raise ValueError("the candidate_canvas item is not a projection that keeps its wrapper")
    return item.content


def _phase_summaries(items: tuple[ContextItem, ...]) -> str:
    if not items:
        return "(none)"
    parts = []
    for item in items:
        if item.trusted or not item.id.startswith(SUMMARY_ITEM_PREFIX):
            raise ValueError("a prior-phase summary must be an untrusted summary item")
        phase = Phase(item.id.removeprefix(SUMMARY_ITEM_PREFIX))
        parts.append(
            f'<phase_summary phase="{phase.value}">\n'
            f"{escape_untrusted_text(item.content)}\n</phase_summary>"
        )
    return "\n\n".join(parts)
