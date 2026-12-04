"""How a call's context was built, for ``llm_calls.context_meta`` (M03 D8, D13).

The budget step (M03-T03) fills ``ContextMeta``; the turn graph (M03-T04)
stores it on each call's row. The keys follow D13 literally: ``W`` is the
model's input window, ``R`` the output reserve, ``m`` the safety margin.
``schema_version`` is stored inside the document.

Every item that was not ``kept`` appears with its action: nothing leaves a pack
without a record (D10).
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.context.models import Priority

type ItemAction = Literal["kept", "condensed", "elided", "dropped"]


class ContextMetaItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    item_id: str = Field(min_length=1)
    priority: Priority
    tokens: int = Field(ge=0)
    action: ItemAction


class ContextMeta(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    policy_version: str = Field(min_length=1)
    W: int = Field(ge=1)
    R: int = Field(ge=1)
    m: float = Field(ge=0, lt=1)
    input_budget: int = Field(ge=0)
    estimated_input_tokens: int = Field(ge=0)
    estimator: Literal["litellm_local"]
    tokenizer_fallback: bool
    items: tuple[ContextMetaItem, ...]
