"""The input budget of a call, and how its context was built (M03 D8, D9, D13).

**The formula (D8).** ``input_budget = min(task_cap, floor((W - R) * (1 - m)))``:

* ``W``, the model's input window: ``max_input_tokens`` from LiteLLM's local
  model map; else the setting ``APP_<PROVIDER>_MAX_INPUT_TOKENS``; else the
  call fails with ``context_window_unknown`` (not retryable). A setting never
  overrides a window the map knows.
* ``R``, the output reserve: min(the ``max_output_tokens`` the call sends, the
  model's ``max_output_tokens``). When the model's limit is unknown, ``R`` is
  the call's limit (A7: both come from ``app.context.limits``).
* ``m``, the safety margin of the provider (``SAFETY_MARGIN_PERCENT``).

A window no larger than the reserve leaves an input budget of 0, so every pack
then fails with ``context_budget_exceeded`` (``app.context.compression``).

**Counting (D9).** ``GatewayTokenCounter`` is the ``TokenCounter`` port over
the session's gateway: LiteLLM's local ``token_counter`` (in
``app.llm.adapters.litellm_common``, the only module that imports LiteLLM), or
the fake adapter's heuristic in fake mode. Text longer than
``THREAD_COUNT_CHARS`` is counted in ``asyncio.to_thread``, so a large input
does not block the event loop.

**The record (D13).** ``ContextMeta`` is what ``llm_calls.context_meta``
holds: the call sends it with its request and every attempt row stores it
(REA-31). The keys follow D13 literally: ``W``, ``R`` and ``m``.
``schema_version`` is stored inside the document. Every item that was not
``kept`` appears with its action: nothing leaves a pack without a record (D10).
``estimate_error_ratio`` is ``None`` when the call is sent; the recorder fills
it per attempt, once the reported usage is known (``app.observability.llm_calls``).

**Events (M04 D12, REA-75).** ``events`` lists what was done to an item before
the D10 compression ran. Today that is only ``canvas_projection_degraded``: the
canvas projection was over its token target and a smaller detail level was
sent. The field is additive with an empty default, so rows written before it
still validate and ``schema_version`` stays 1. ``from`` and ``to`` are the JSON
keys (D12); in Python they are ``from_level`` and ``to_level``, because
``from`` is a keyword.
"""

import asyncio
from dataclasses import dataclass
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.context.limits import (
    SAFETY_MARGIN_PERCENT,
    TASK_INPUT_CAPS,
    TASK_MAX_OUTPUT_TOKENS,
    THREAD_COUNT_CHARS,
    BudgetTask,
)
from app.context.models import Priority
from app.context.ports import TokenEstimate
from app.llm.contracts import ChatMessage, ModelWindow, TokenEstimator
from app.llm.errors import LlmError
from app.llm.gateway import LlmGateway

type ItemAction = Literal["kept", "condensed", "elided", "dropped"]


class ContextMetaItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    item_id: str = Field(min_length=1)
    priority: Priority
    # Kept and condensed items: the tokens of the text sent. Dropped and elided
    # items: the tokens of the text removed.
    tokens: int = Field(ge=0)
    action: ItemAction


class CanvasProjectionDegraded(BaseModel):
    """The canvas projection was sent at a smaller detail level than ``full`` (D12)."""

    # Written as ``from`` / ``to``; read from either name.
    model_config = ConfigDict(frozen=True, extra="forbid", serialize_by_alias=True)

    type: Literal["canvas_projection_degraded"] = "canvas_projection_degraded"
    item_id: str = Field(min_length=1)
    from_level: str = Field(
        min_length=1,
        validation_alias=AliasChoices("from", "from_level"),
        serialization_alias="from",
    )
    to_level: str = Field(
        min_length=1, validation_alias=AliasChoices("to", "to_level"), serialization_alias="to"
    )
    # The projection alone, as one system message, before and after.
    tokens_before: int = Field(ge=0)
    tokens_after: int = Field(ge=0)
    target: int = Field(ge=0)


class ContextMeta(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    policy_version: str = Field(min_length=1)
    W: int = Field(ge=1)
    R: int = Field(ge=1)
    m: float = Field(ge=0, lt=1)
    input_budget: int = Field(ge=0)
    estimated_input_tokens: int = Field(ge=0)
    # ``fake`` only in fake mode, which never loads LiteLLM (approved for REA-24).
    estimator: TokenEstimator
    tokenizer_fallback: bool
    items: tuple[ContextMetaItem, ...]
    events: tuple[CanvasProjectionDegraded, ...] = ()
    # M05 D15 (REA-80): tokens held back from ``input_budget`` for the tool
    # messages of later decision steps. Additive, left out when 0, so rows and
    # calls without tools keep the M03 shape.
    reserved_tokens: int = Field(default=0, ge=0, exclude_if=lambda value: value == 0)
    # D13: estimated / reported input tokens of the attempt; null while unknown, never 0.
    estimate_error_ratio: float | None = Field(default=None, gt=0)


# --- The formula ---------------------------------------------------------------------


@dataclass(frozen=True)
class Budget:
    """The D8 numbers of one call."""

    task: BudgetTask
    provider: str
    W: int
    R: int
    m: float
    input_budget: int


def compute_budget(
    *,
    task: BudgetTask,
    provider: str,
    window: ModelWindow,
    configured_max_input_tokens: int | None,
) -> Budget:
    """The D8 budget of ``task`` on a model with ``window``; see the module docstring.

    An unknown task or provider is a programming error (``ValueError``).
    """
    if task not in TASK_INPUT_CAPS:
        raise ValueError(f"no context budget for task {task!r}")
    if provider not in SAFETY_MARGIN_PERCENT:
        raise ValueError(f"no safety margin for provider {provider!r}")
    w = window.max_input_tokens or configured_max_input_tokens
    if w is None:
        raise LlmError("the model's input window is unknown", code="context_window_unknown")
    task_output = TASK_MAX_OUTPUT_TOKENS[task]
    r = min(task_output, window.max_output_tokens or task_output)
    percent = SAFETY_MARGIN_PERCENT[provider]
    # floor((W - R) * (1 - m)) in integers: m is a whole percentage.
    formula = (w - r) * (100 - percent) // 100
    return Budget(
        task=task,
        provider=provider,
        W=w,
        R=r,
        m=percent / 100,
        input_budget=max(0, min(TASK_INPUT_CAPS[task], formula)),
    )


# --- Counting --------------------------------------------------------------------------


class GatewayTokenCounter:
    """The ``TokenCounter`` port over the session's gateway (D9, A3)."""

    def __init__(self, gateway: LlmGateway) -> None:
        self._gateway = gateway

    async def count(self, *, model: str, messages: list[ChatMessage]) -> TokenEstimate:
        if sum(len(message.content) for message in messages) > THREAD_COUNT_CHARS:
            count = await asyncio.to_thread(
                self._gateway.count_input_tokens, model=model, messages=messages
            )
        else:
            count = self._gateway.count_input_tokens(model=model, messages=messages)
        return TokenEstimate(
            tokens=count.tokens,
            estimator=count.estimator,
            tokenizer_fallback=count.tokenizer_fallback,
        )
