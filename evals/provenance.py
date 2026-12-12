"""Where each eval case came from and who admitted it (REA-97, M07 D10, A8).

Every split folder of a dataset has a ``provenance.jsonl`` beside its
``cases.jsonl``: one line per case, joined by case id.

| Field | Value |
|---|---|
| ``id`` | the case id |
| ``origin`` | ``synthetic`` (drafted by an agent or a model) or ``curated`` (by a developer) |
| ``reviewed_by`` | the reviewer's role: ``developer`` or ``developer-<n>``, never a name |
| ``reviewed_at`` | the ISO date of the review |
| ``review_ref`` | where the review is recorded (an issue or PR), e.g. ``REA-45`` |

A synthetic case is admitted only after a human review (AGENTS.md §7), so it
needs ``reviewed_by`` and ``reviewed_at``. A real interview session is never a
case: ``origin: real_session`` is refused with its own message.

**Why a file beside the cases, not fields in them.** Stored results name their
dataset by SHA-256, and ``relabel`` and ``rejudge`` refuse a result whose
dataset changed. Fields inside ``cases.jsonl`` would change every dataset's
hash and orphan every stored run; a separate file keeps them comparable.
"""

import json
from datetime import date
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from evals.experiment import describe

PROVENANCE_FILE = "provenance.jsonl"
ORIGINS = ("synthetic", "curated")
# A role, as in the label files; ``developer`` alone when the record does not say which.
REVIEWER_PATTERN = r"^developer(-[1-9][0-9]*)?$"


class Provenance(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    origin: str
    reviewed_by: str | None = Field(default=None, pattern=REVIEWER_PATTERN)
    reviewed_at: date | None = None
    review_ref: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _admitted(self) -> Self:
        if self.origin == "real_session":
            raise ValueError("origin real_session: real interview sessions are never eval cases")
        if self.origin not in ORIGINS:
            raise ValueError(f"origin must be one of {', '.join(ORIGINS)}")
        if (self.reviewed_by is None) != (self.reviewed_at is None):
            raise ValueError("reviewed_by and reviewed_at go together")
        if self.origin == "synthetic" and self.reviewed_by is None:
            raise ValueError("a synthetic case needs reviewed_by and reviewed_at (not reviewed)")
        return self


class ProvenanceError(ValueError):
    """The provenance file is missing or a line is invalid. The message names the line."""


def load_provenance(path: Path) -> dict[str, Provenance]:
    """The provenance lines of ``path`` by case id."""
    if not path.is_file():
        raise ProvenanceError(f"{path.name}: missing (every split needs one)")
    found: dict[str, Provenance] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        where = f"{path.name}:{number}"
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ProvenanceError(f"{where}: invalid JSON: {exc.msg}") from None
        case_id = data.get("id") if isinstance(data, dict) else None
        try:
            entry = Provenance.model_validate(data)
        except ValidationError as exc:
            raise ProvenanceError(f"{where}: case {case_id!r}: {describe(exc)}") from None
        if entry.id in found:
            raise ProvenanceError(f"{where}: duplicate case id {entry.id!r}")
        found[entry.id] = entry
    return found
