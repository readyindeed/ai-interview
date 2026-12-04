"""Context items and packs (M03 D1, D10).

A ``ContextPack`` is everything one call may see, as an ordered tuple of
``ContextItem`` values. Each item says:

* ``priority``: how essential it is (D10). P0 and P1 are never compressed; P2
  to P5 may be shortened or dropped, in that order from P5 up, by the budget
  step (M03-T03), which records every action it takes.
* ``role``: where it goes in the chat: ``system`` items build the system
  message, ``user`` and ``assistant`` items are transcript messages.
* ``trusted``: whether the text is the app's own (prompt files, scenario
  content, phase state) or data a model must never follow: candidate text and
  model output derived from it (the response brief, summaries, facts). Untrusted
  text is escaped and delimited when rendered (A1).
* ``source``: the information-policy input it came from (D4), named by the
  workflow that built the pack.

The pack is what is sent: nothing outside it reaches the model, and the
reference design is never one of its inputs (D4).
"""

from enum import IntEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

type Role = Literal["system", "user", "assistant"]


class Priority(IntEnum):
    """D10: lower is more essential. Compression runs from P5 up to P2."""

    P0 = 0  # rules, instructions, facts, problem, current message, approved action
    P1 = 1  # essential grounding: current-phase knowledge
    P2 = 2  # current-phase messages (the last 8 stay verbatim)
    P3 = 3  # prior-phase summaries
    P4 = 4  # knowledge sections of other phases
    P5 = 5  # hints not in use


class ContextItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    priority: Priority
    role: Role
    content: str
    trusted: bool
    source: str = Field(min_length=1)


class ContextPack(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    task: str = Field(min_length=1)
    # The policy that built the pack, recorded in ``context_meta`` (D13).
    policy_version: str = Field(min_length=1)
    items: tuple[ContextItem, ...]

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        ids = [item.id for item in self.items]
        if len(set(ids)) != len(ids):
            raise ValueError("item ids must be unique within a pack")
        return self

    def sources(self) -> frozenset[str]:
        return frozenset(item.source for item in self.items)

    def by_source(self, source: str) -> tuple[ContextItem, ...]:
        return tuple(item for item in self.items if item.source == source)

    def item(self, item_id: str) -> ContextItem:
        for item in self.items:
            if item.id == item_id:
                return item
        raise KeyError(item_id)
