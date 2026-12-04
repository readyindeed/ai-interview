"""Structured facts of a completed phase (M03 D6).

The summary call (M03-T02) returns up to 20 facts with the evidence they rest
on. The backend never invents a fact: T02 removes evidence ids that are not
candidate messages of the summarized input, and drops a fact left with none.

Facts are context, not evidence: reports quote original messages only. They
are model output derived from candidate text, so a pack carries them as
untrusted items.
"""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

type FactKind = Literal[
    "functional_req",
    "nonfunctional_req",
    "constraint",
    "assumption",
    "estimate",
    "candidate_decision",
]

MAX_STATEMENT_CHARS = 300


class StructuredFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: FactKind
    statement: str = Field(min_length=1, max_length=MAX_STATEMENT_CHARS)
    # Optional structured value (a number, a unit pair...); null when absent.
    value: JsonValue = None
    evidence_message_ids: tuple[uuid.UUID, ...] = Field(min_length=1)
