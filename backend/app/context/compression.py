"""Fit a context pack into its budget, in the fixed D10 order (M03 D10, D13, D14).

``fit_pack`` measures the rendered pack and, while it is over
``Budget.input_budget``, takes the next step, then measures again:

1. **P5** (hints not in use): every P5 item is dropped.
2. **P4** (other phases' knowledge): every P4 item is dropped.
3. **P3** (prior-phase summaries): each is cut to its first
   ``CONDENSED_SUMMARY_CHARS`` characters. The summaries' facts are not lost:
   they are a separate P0 item (``structured_facts``) that is never compressed.
4. **P2** (current-phase messages): the last ``KEEP_LAST_MESSAGES`` messages of
   the transcript stay verbatim; the older P2 ones are replaced by one
   ``[n earlier messages elided]`` marker where the first of them was.

It stops at the first step after which the pack fits; a step with nothing to
do is skipped. Each step handles its whole priority level at once (approved
for REA-24): simple to follow and cheap, at the price of sometimes shortening
one summary more than needed.

**Never compressed.** P0 (rules, instructions, facts, problem, the current
candidate message, the approved action) and P1 (current-phase knowledge) are
sent byte for byte. A P0 message is never elided, even before the last eight.
If the pack still does not fit after step 4, the call fails with
``context_budget_exceeded`` (not retryable without user action): no essential
text is ever cut to make it fit. Condensed P3 summaries are not dropped either
(approved for REA-24).

**The marker** is an ``assistant`` item (approved for REA-24): it renders with
the M02 template as-is, and it is never a ``<candidate_message>``, so its id
can never be cited as coverage evidence (A5).

**The record.** ``FittedPack.meta`` (``ContextMeta``) lists every input item
in pack order with its tokens and action, and the marker as a ``kept`` item
right before the first elided message, where it sits in the sent pack.
``context_compressed`` is logged when any action is not ``kept``, and
``context_assembled`` for every pack that fits: counts and numbers only, never
content. The log keys avoid the word ``token`` (``estimated_input``,
``fallback_encoding``): the M00 redaction masks every key that contains it.
Both carry the caller's ``log_context`` (the session, turn and attempt ids,
REA-31), so they can be matched with the call's ``llm_calls`` row.

**A reservation (M05 D15; REA-80).** ``reserved_tokens`` holds back room
for input that is added after the pack: the tool messages of later decision
steps. The pack must then fit ``input_budget - reserved_tokens``; the same
compression order applies, and the record keeps the full ``input_budget`` and
the ``reserved_tokens``. Without a reservation (``0``) nothing changes.

``fit_for_gateway`` is the whole step for one call of a session: the D8 budget
of the session's model for the pack's task (``compute_budget``), the local
count through the gateway (``GatewayTokenCounter``) and ``fit_pack``.

Everything is deterministic: the same pack, budget and counter give the same
result. The counter is the only I/O; the caller's ``render`` turns a pack into
the messages that are counted and sent (``app.interview.workflow.prompts.render_pack``
in the app: rendering uses LangChain, which ``context`` does not import).
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

import structlog

from app.context.budget import (
    Budget,
    CanvasProjectionDegraded,
    ContextMeta,
    ContextMetaItem,
    GatewayTokenCounter,
    ItemAction,
    compute_budget,
)
from app.context.limits import (
    CONDENSED_SUMMARY_CHARS,
    KEEP_LAST_MESSAGES,
    TASK_INPUT_CAPS,
    BudgetTask,
)
from app.context.models import ContextItem, ContextPack, Priority
from app.context.ports import TokenCounter, TokenEstimate
from app.llm.contracts import ChatMessage
from app.llm.errors import LlmError
from app.llm.gateway import LlmGateway

logger = structlog.stdlib.get_logger(__name__)

type Render = Callable[[ContextPack], list[ChatMessage]]

ELISION_MARKER_ID = "elided_messages"
_TRANSCRIPT_ROLES = frozenset({"user", "assistant"})


@dataclass(frozen=True)
class FittedPack:
    """The pack to send, the messages it renders to (as counted) and its record."""

    pack: ContextPack
    messages: list[ChatMessage]
    meta: ContextMeta


@dataclass
class _Step:
    """What one step changed: the new item list and the action per changed item."""

    items: list[ContextItem]
    actions: dict[str, ItemAction]
    marker: ContextItem | None = None


def _drop(items: list[ContextItem], priority: Priority) -> _Step:
    return _Step(
        items=[item for item in items if item.priority != priority],
        actions={item.id: "dropped" for item in items if item.priority == priority},
    )


def _condense_summaries(items: list[ContextItem]) -> _Step:
    out: list[ContextItem] = []
    actions: dict[str, ItemAction] = {}
    for item in items:
        if item.priority == Priority.P3 and len(item.content) > CONDENSED_SUMMARY_CHARS:
            item = item.model_copy(update={"content": item.content[:CONDENSED_SUMMARY_CHARS]})
            actions[item.id] = "condensed"
        out.append(item)
    return _Step(items=out, actions=actions)


def _elide_messages(items: list[ContextItem]) -> _Step:
    transcript = [item for item in items if item.role in _TRANSCRIPT_ROLES]
    older = transcript[:-KEEP_LAST_MESSAGES] if len(transcript) > KEEP_LAST_MESSAGES else []
    elided = [item for item in older if item.priority == Priority.P2]
    if not elided:
        return _Step(items=items, actions={})
    marker = ContextItem(
        id=ELISION_MARKER_ID,
        priority=Priority.P2,
        role="assistant",
        content=f"[{len(elided)} earlier messages elided]",
        trusted=True,
        source=elided[0].source,
    )
    elided_ids = {item.id for item in elided}
    out: list[ContextItem] = []
    for item in items:
        if item.id == elided[0].id:
            out.append(marker)
        if item.id not in elided_ids:
            out.append(item)
    actions: dict[str, ItemAction] = {item.id: "elided" for item in elided}
    return _Step(items=out, actions=actions, marker=marker)


_STEPS: tuple[Callable[[list[ContextItem]], _Step], ...] = (
    lambda items: _drop(items, Priority.P5),
    lambda items: _drop(items, Priority.P4),
    _condense_summaries,
    _elide_messages,
)


async def fit_pack(
    pack: ContextPack,
    *,
    budget: Budget,
    model: str,
    counter: TokenCounter,
    render: Render,
    log_context: Mapping[str, object] | None = None,
    events: Sequence[CanvasProjectionDegraded] = (),
    reserved_tokens: int = 0,
) -> FittedPack:
    """``pack`` within ``budget``, compressed in the D10 order; see the module docstring.

    ``reserved_tokens`` is held back from the budget for input added later (D15).

    Raises ``LlmError(context_budget_exceeded)`` when it cannot fit.
    ``log_context`` is added to every log line (ids only, never content).
    ``events`` are what the caller did to an item before (M04 D12); they are
    copied into ``meta`` as given.
    """
    ids = dict(log_context or {})
    if pack.task != budget.task:
        raise ValueError(f"a {pack.task!r} pack cannot use the {budget.task!r} budget")
    if reserved_tokens < 0:
        raise ValueError("reserved_tokens must not be negative")
    limit = max(0, budget.input_budget - reserved_tokens)

    async def tokens_of(item: ContextItem) -> int:
        """One item's text alone, as one message of its role."""
        message = ChatMessage(role=item.role, content=item.content)
        return (await counter.count(model=model, messages=[message])).tokens

    async def measure(
        items: list[ContextItem],
    ) -> tuple[ContextPack, list[ChatMessage], TokenEstimate]:
        candidate = pack.model_copy(update={"items": tuple(items)})
        messages = render(candidate)
        return candidate, messages, await counter.count(model=model, messages=messages)

    tokens = {item.id: await tokens_of(item) for item in pack.items}
    actions: dict[str, ItemAction] = {}
    marker: ContextItem | None = None
    items = list(pack.items)
    current, messages, estimate = await measure(items)

    for step in _STEPS:
        if estimate.tokens <= limit:
            break
        result = step(items)
        if not result.actions:
            continue  # nothing at this level: no recount
        items = result.items
        actions.update(result.actions)
        sent = {item.id: item for item in items}
        for item_id, action in result.actions.items():
            if action == "condensed":
                tokens[item_id] = await tokens_of(sent[item_id])
        if result.marker is not None:
            marker = result.marker
            tokens[marker.id] = await tokens_of(marker)
        current, messages, estimate = await measure(items)

    if estimate.tokens > limit:
        logger.warning(
            "context_budget_exceeded",
            **ids,
            task=pack.task,
            policy_version=pack.policy_version,
            input_budget=budget.input_budget,
            reserved=reserved_tokens,
            estimated_input=estimate.tokens,
        )
        raise LlmError(
            "the essential context does not fit the model's input budget",
            code="context_budget_exceeded",
        )

    meta = ContextMeta(
        policy_version=pack.policy_version,
        W=budget.W,
        R=budget.R,
        m=budget.m,
        input_budget=budget.input_budget,
        estimated_input_tokens=estimate.tokens,
        estimator=estimate.estimator,
        tokenizer_fallback=estimate.tokenizer_fallback,
        items=_meta_items(pack, tokens, actions, marker),
        events=tuple(events),
        reserved_tokens=reserved_tokens,
    )
    if actions:
        counts = list(actions.values())
        logger.info(
            "context_compressed",
            **ids,
            task=pack.task,
            policy_version=pack.policy_version,
            input_budget=budget.input_budget,
            estimated_input=estimate.tokens,
            dropped=counts.count("dropped"),
            condensed=counts.count("condensed"),
            elided=counts.count("elided"),
        )
    logger.info(
        "context_assembled",
        **ids,
        task=pack.task,
        policy_version=pack.policy_version,
        W=budget.W,
        R=budget.R,
        m=budget.m,
        input_budget=budget.input_budget,
        estimated_input=estimate.tokens,
        estimator=estimate.estimator,
        fallback_encoding=estimate.tokenizer_fallback,
        items=len(meta.items),
        compressed=bool(actions),
    )
    return FittedPack(pack=current, messages=messages, meta=meta)


async def fit_for_gateway(
    pack: ContextPack,
    *,
    gateway: LlmGateway,
    render: Render,
    log_context: Mapping[str, object] | None = None,
    events: Sequence[CanvasProjectionDegraded] = (),
    reserved_tokens: int = 0,
) -> FittedPack:
    """``pack`` fitted to the D8 budget of the session's model for its task,
    less ``reserved_tokens`` (D15).

    Raises ``context_window_unknown`` when neither the model map nor the
    setting knows the window, and ``context_budget_exceeded`` as ``fit_pack``.
    """
    if pack.task not in TASK_INPUT_CAPS:
        raise ValueError(f"no context budget for task {pack.task!r}")
    task = cast(BudgetTask, pack.task)
    model = gateway.model_for(task)
    budget = compute_budget(
        task=task,
        provider=gateway.session_provider,
        window=gateway.model_window(model),
        configured_max_input_tokens=gateway.configured_max_input_tokens,
    )
    return await fit_pack(
        pack,
        budget=budget,
        model=model,
        counter=GatewayTokenCounter(gateway),
        render=render,
        log_context=log_context,
        events=events,
        reserved_tokens=reserved_tokens,
    )


def _meta_items(
    pack: ContextPack,
    tokens: dict[str, int],
    actions: dict[str, ItemAction],
    marker: ContextItem | None,
) -> tuple[ContextMetaItem, ...]:
    """Every input item in pack order; the marker right before the first elided
    message, the place it takes in the sent pack."""
    entries: list[ContextMetaItem] = []
    for item in pack.items:
        action = actions.get(item.id, "kept")
        if marker is not None and action == "elided":
            entries.append(_entry(marker, tokens, "kept"))
            marker = None
        entries.append(_entry(item, tokens, action))
    return tuple(entries)


def _entry(item: ContextItem, tokens: dict[str, int], action: ItemAction) -> ContextMetaItem:
    return ContextMetaItem(
        item_id=item.id, priority=item.priority, tokens=tokens[item.id], action=action
    )
