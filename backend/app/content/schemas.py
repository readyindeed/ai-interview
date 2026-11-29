"""Pydantic models for the YAML files of a scenario (M01 Technical Decisions D3).

Every model forbids unknown fields and is frozen. Validation is strict: YAML
already produces real ints and strings, so ``version: '1'`` is an error, not a
silent conversion. The rubric and hints schemas are deliberately minimal; M06
refines them.
"""

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

# Lowercase words joined by single hyphens, e.g. "url-shortener".
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)]
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Difficulty = Literal["easy", "medium", "hard"]
ContentHash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]  # sha256, lowercase hex
# Markdown keeps its exact text (no stripping); it must just not be blank.
Markdown = Annotated[str, StringConstraints(pattern=r"\S")]


def _exact_int(value: Any) -> Any:
    """``Literal[1]`` alone also accepts ``True`` and ``1.0``, which equal 1 in Python."""
    if type(value) is not int:
        raise ValueError("must be an integer")
    return value


# Schema versions are compared by value, so only a real int is accepted.
SchemaVersion1 = Annotated[Literal[1], BeforeValidator(_exact_int)]


class ContentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ScenarioMeta(ContentModel):
    """``scenario.yaml``. ``id`` must equal the folder name (checked by the loader)."""

    schema_version: SchemaVersion1
    id: Slug
    version: Annotated[int, Field(ge=1)]
    title: NonEmptyText
    summary: NonEmptyText
    difficulty: Difficulty


class RubricCriterion(ContentModel):
    id: Slug
    title: NonEmptyText
    description: NonEmptyText
    weight: Annotated[float, Field(gt=0)]


class Rubric(ContentModel):
    """``rubric.yaml``."""

    # strict=False only lets the YAML list become a tuple; each item stays strict.
    criteria: Annotated[tuple[RubricCriterion, ...], Field(min_length=1, strict=False)]

    @field_validator("criteria")
    @classmethod
    def _unique_ids(cls, criteria: tuple[RubricCriterion, ...]) -> tuple[RubricCriterion, ...]:
        _require_unique_ids([c.id for c in criteria])
        return criteria


class Hint(ContentModel):
    id: Slug
    text: NonEmptyText


class Hints(ContentModel):
    """``hints.yaml``."""

    hints: Annotated[tuple[Hint, ...], Field(min_length=1, strict=False)]

    @field_validator("hints")
    @classmethod
    def _unique_ids(cls, hints: tuple[Hint, ...]) -> tuple[Hint, ...]:
        _require_unique_ids([h.id for h in hints])
        return hints


def _require_unique_ids(ids: list[str]) -> None:
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate ids: {', '.join(duplicates)}")
