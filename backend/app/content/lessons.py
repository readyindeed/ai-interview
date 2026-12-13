"""Loads and validates the static lessons under ``content/lessons/`` (REA-83, M07 D8).

A lesson is a read-only Markdown page a candidate can study before choosing a
scenario. It never enters AI context and is not part of a session snapshot, so
editing a lesson changes nothing in any session.

File rules:

* ``content/lessons/<id>.md``: only ``.md`` files; hidden entries (``.DS_Store``)
  are ignored; anything else is an error;
* the file starts with YAML front matter between two ``---`` lines, validated by
  ``LessonMeta``; ``id`` equals the file name without ``.md``;
* the body after the front matter is not blank and contains no reference-design
  canary marker (a lesson is shown to the candidate);
* every scenario has exactly one lesson, and every lesson names a known scenario.

The lifespan calls ``load_lessons`` once, after the scenarios. Any error raises
``LessonContentError`` and startup fails, as for scenarios.
"""

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from app.content.loader import (
    CANARY_PATTERN,
    ScenarioCatalog,
    ScenarioContentError,
    describe_validation_error,
)
from app.content.schemas import ContentModel, NonEmptyText, Slug, exact_int

LESSONS_DIR_NAME = "lessons"
LESSON_SUFFIX = ".md"

# ``---`` alone on the first line, the YAML, then ``---`` alone on a line.
# ``\r?`` accepts a file checked out with CRLF line endings.
_FRONT_MATTER = re.compile(r"\A---\r?\n(?P<yaml>.*?)\r?\n---\r?\n(?P<body>.*)\Z", re.DOTALL)


class LessonContentError(ScenarioContentError):
    """A lesson is missing, malformed or invalid. The message names the file and
    is safe to log (content is ours, not user input)."""


class LessonMeta(ContentModel):
    """The front matter of a lesson."""

    schema_version: Annotated[Literal[1], BeforeValidator(exact_int)]
    id: Slug
    scenario_id: Slug
    version: Annotated[int, Field(ge=1)]
    title: NonEmptyText


class Lesson(BaseModel):
    """One validated lesson. ``markdown`` is the body after the front matter."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    meta: LessonMeta
    markdown: str


class LessonCatalog:
    """The lessons loaded at startup, by scenario id. Read-only after construction."""

    def __init__(self, lessons: Iterable[Lesson]) -> None:
        self._by_scenario = {
            lesson.meta.scenario_id: lesson
            for lesson in sorted(lessons, key=lambda lesson: lesson.meta.scenario_id)
        }

    def for_scenario(self, scenario_id: str) -> Lesson | None:
        return self._by_scenario.get(scenario_id)

    def all(self) -> tuple[Lesson, ...]:
        """All lessons, sorted by scenario id."""
        return tuple(self._by_scenario.values())


def load_lessons(content_dir: Path, scenarios: ScenarioCatalog) -> LessonCatalog:
    """Loads every lesson under ``<content_dir>/lessons`` and checks that each
    scenario of ``scenarios`` has exactly one."""
    lessons_dir = content_dir / LESSONS_DIR_NAME
    if not lessons_dir.is_dir():
        raise LessonContentError(f"lessons directory not found: {lessons_dir}")

    by_scenario: dict[str, Lesson] = {}
    for entry in sorted(lessons_dir.iterdir()):
        if entry.name.startswith("."):
            continue
        if entry.suffix != LESSON_SUFFIX or not entry.is_file():
            raise LessonContentError(
                f"unexpected entry in {lessons_dir}: {entry.name!r} (only <id>.md files)"
            )
        lesson = load_lesson(entry)
        scenario_id = lesson.meta.scenario_id
        if scenarios.get(scenario_id) is None:
            raise LessonContentError(f"lesson {entry.name!r}: unknown scenario {scenario_id!r}")
        if scenario_id in by_scenario:
            raise LessonContentError(f"more than one lesson for scenario {scenario_id!r}")
        by_scenario[scenario_id] = lesson

    missing = [s.meta.id for s in scenarios.all() if s.meta.id not in by_scenario]
    if missing:
        raise LessonContentError(
            "no lesson for scenario " + ", ".join(repr(scenario_id) for scenario_id in missing)
        )
    return LessonCatalog(by_scenario.values())


def load_lesson(path: Path) -> Lesson:
    """Reads and validates one lesson file."""
    where = f"lesson {path.name!r}"
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LessonContentError(f"{where}: not valid UTF-8 (byte {exc.start})") from None

    match = _FRONT_MATTER.match(text)
    if match is None:
        raise LessonContentError(
            f"{where}: expected front matter between two '---' lines at the start"
        )
    meta = _parse_front_matter(where, match["yaml"])
    if meta.id != path.stem:
        raise LessonContentError(f"{where}: id {meta.id!r} must equal the file name")

    body = match["body"]
    if not body.strip():
        raise LessonContentError(f"{where}: the body is empty")
    if CANARY_PATTERN.search(text):
        raise LessonContentError(f"{where}: contains a reference-design canary marker")
    return Lesson(meta=meta, markdown=body)


def _parse_front_matter(where: str, source: str) -> LessonMeta:
    try:
        data: Any = yaml.safe_load(source)
    except yaml.YAMLError:
        raise LessonContentError(f"{where}: malformed YAML in the front matter") from None
    if not isinstance(data, dict):
        raise LessonContentError(f"{where}: the front matter must be a mapping")
    try:
        return LessonMeta.model_validate(data)
    except ValidationError as exc:
        raise LessonContentError(f"{where}: {describe_validation_error(exc)}") from None
