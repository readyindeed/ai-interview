"""Structured facts of a completed phase (M03 D6, A4).

The summary call (M03-T02) returns up to 20 facts with the evidence they rest
on. The backend never invents or repairs a fact: ``validate_facts`` removes
evidence ids that are not candidate messages the call saw, and drops a fact
left with none. The caller logs how many were dropped.

Two shapes:

* ``FactOutput`` is what the model sends (strict, for structured output).
  Evidence ids are plain strings here, so one id that is not a message of the
  summarized input is removed by ``validate_facts``, not a schema failure of the
  whole summary. ``value`` is a number, a string or null: a strict JSON schema
  cannot describe free JSON (approved for REA-20).
* ``StructuredFact`` is what is stored in ``phase_summaries.content``: evidence
  as UUIDs, each one a validated candidate message of that phase.

Facts are context, not evidence: reports quote original messages only. They
are model output derived from candidate text, so a pack carries them as
untrusted items.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Annotated, Literal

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


class FactOutput(BaseModel):
    """One fact as the summary call writes it (strict: ``"1"`` is not ``1``)."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    kind: FactKind
    statement: Annotated[str, Field(min_length=1, max_length=MAX_STATEMENT_CHARS)]
    value: int | float | str | None
    evidence_message_ids: Annotated[list[str], Field(min_length=1)]


@dataclass(frozen=True)
class FactValidation:
    kept: tuple[StructuredFact, ...]
    # Facts left with no valid evidence id, so not kept (D6: counted in the log).
    dropped: int


def _as_uuid(text: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(text)
    except ValueError:
        return None


def validate_facts(facts: Iterable[FactOutput], *, seen: frozenset[uuid.UUID]) -> FactValidation:
    """The facts whose evidence is among ``seen``, each id kept once, in order.

    ``seen`` are the candidate messages the summary call was given (A4). An id
    outside them (another phase, another session, a failed or cancelled turn,
    an interviewer message, or no id at all) is removed; a fact with no id left
    is dropped.
    """
    kept: list[StructuredFact] = []
    dropped = 0
    for fact in facts:
        ids: list[uuid.UUID] = []
        for text in fact.evidence_message_ids:
            message_id = _as_uuid(text)
            if message_id is not None and message_id in seen and message_id not in ids:
                ids.append(message_id)
        if not ids:
            dropped += 1
            continue
        kept.append(
            StructuredFact(
                kind=fact.kind,
                statement=fact.statement,
                value=fact.value,
                evidence_message_ids=tuple(ids),
            )
        )
    return FactValidation(kept=tuple(kept), dropped=dropped)
