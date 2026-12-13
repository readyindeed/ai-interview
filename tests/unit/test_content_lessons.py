"""Static lessons under ``content/lessons/`` (REA-83, M07 D8).

A lesson is a read-only Markdown page with YAML front matter. It never enters
AI context, so it is not part of a session snapshot.
"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.content.lessons import (
    LessonContentError,
    load_lessons,
)
from app.content.loader import CONTENT_DIR, ScenarioContentError, load_catalog
from tests.content_fixtures import SCENARIO_ID, copy_content

LESSON = f"""---
schema_version: 1
id: {SCENARIO_ID}
scenario_id: {SCENARIO_ID}
version: 1
title: Short links
---

# Short links

A body.
"""


@pytest.fixture
def content_root(tmp_path: Path) -> Path:
    """A copy of ``content/`` with only the ``url-shortener`` scenario and one
    simple lesson for it."""
    root = copy_content(tmp_path)
    for folder in (root / "scenarios").iterdir():
        if folder.name != SCENARIO_ID:
            _remove_tree(folder)
    lessons = root / "lessons"
    for lesson in lessons.iterdir():
        lesson.unlink()
    _write(lessons / f"{SCENARIO_ID}.md", LESSON)
    return root


def _remove_tree(folder: Path) -> None:
    for entry in folder.iterdir():
        entry.unlink()
    folder.rmdir()


def _write(path: Path, text: str) -> None:
    # Bytes, so Windows never turns the newlines into CRLF.
    path.write_bytes(text.encode("utf-8"))


def _load(root: Path) -> object:
    return load_lessons(root, load_catalog(root))


def _assert_rejected(root: Path, *fragments: str) -> None:
    with pytest.raises(LessonContentError) as info:
        _load(root)
    message = str(info.value)
    for fragment in fragments:
        assert fragment in message, message


# --- The real content ---------------------------------------------------------


def test_every_scenario_has_exactly_one_valid_lesson() -> None:
    scenarios = load_catalog(CONTENT_DIR)
    lessons = load_lessons(CONTENT_DIR, scenarios)
    for scenario in scenarios.all():
        lesson = lessons.for_scenario(scenario.meta.id)
        assert lesson is not None, scenario.meta.id
        assert lesson.meta.scenario_id == scenario.meta.id
        assert lesson.markdown.strip()
    assert len(lessons.all()) == len(scenarios.all())


def test_a_lesson_error_is_a_content_error() -> None:
    # The lifespan logs every content error as content_load_failed.
    assert issubclass(LessonContentError, ScenarioContentError)


# --- Parsing ------------------------------------------------------------------


def test_reads_the_front_matter_and_the_body(content_root: Path) -> None:
    lessons = load_lessons(content_root, load_catalog(content_root))
    lesson = lessons.for_scenario(SCENARIO_ID)
    assert lesson is not None
    assert lesson.meta.id == SCENARIO_ID
    assert lesson.meta.title == "Short links"
    assert lesson.meta.version == 1
    assert lesson.markdown == "\n# Short links\n\nA body.\n"


def test_accepts_crlf_line_endings(content_root: Path) -> None:
    _write(content_root / "lessons" / f"{SCENARIO_ID}.md", LESSON.replace("\n", "\r\n"))
    lesson = load_lessons(content_root, load_catalog(content_root)).for_scenario(SCENARIO_ID)
    assert lesson is not None
    assert lesson.meta.title == "Short links"


def test_the_lesson_is_immutable(content_root: Path) -> None:
    lesson = load_lessons(content_root, load_catalog(content_root)).for_scenario(SCENARIO_ID)
    assert lesson is not None
    with pytest.raises(ValidationError, match="frozen"):
        lesson.markdown = "changed"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("# No front matter\n", "front matter"),
        ("---\nschema_version: 1\n# never closed\n", "front matter"),
        ("---\nkey: [unclosed\n---\nbody\n", "malformed YAML"),
        ("---\n- a list\n---\nbody\n", "mapping"),
        (LESSON.replace("schema_version: 1", "schema_version: 2"), "schema_version"),
        (LESSON.replace("schema_version: 1", "schema_version: true"), "schema_version"),
        (LESSON.replace("version: 1\ntitle", "version: 0\ntitle"), "version"),
        (LESSON.replace("title: Short links", "title: '  '"), "title"),
        (LESSON.replace("title: Short links", "title: Short links\nowner: x"), "owner"),
        (LESSON.replace("# Short links\n\nA body.\n", "  \n"), "empty"),
        (LESSON.replace("A body.", "See REFDESIGN-CANARY-0123456789abcdef."), "canary"),
        (LESSON.replace("title: Short links", "title: !!python/name:os.system x"), "YAML"),
    ],
)
def test_rejects_an_invalid_lesson(content_root: Path, text: str, fragment: str) -> None:
    _write(content_root / "lessons" / f"{SCENARIO_ID}.md", text)
    _assert_rejected(content_root, f"{SCENARIO_ID}.md", fragment)


def test_rejects_an_id_that_differs_from_the_file_name(content_root: Path) -> None:
    _write(
        content_root / "lessons" / f"{SCENARIO_ID}.md",
        LESSON.replace(f"id: {SCENARIO_ID}\nscenario_id", "id: other\nscenario_id"),
    )
    _assert_rejected(content_root, "id 'other' must equal the file name")


def test_rejects_a_lesson_for_an_unknown_scenario(content_root: Path) -> None:
    _write(
        content_root / "lessons" / "extra.md",
        LESSON.replace(f"\nid: {SCENARIO_ID}\n", "\nid: extra\n").replace(
            f"scenario_id: {SCENARIO_ID}", "scenario_id: no-such-scenario"
        ),
    )
    _assert_rejected(content_root, "unknown scenario 'no-such-scenario'")


def test_rejects_two_lessons_for_one_scenario(content_root: Path) -> None:
    _write(
        content_root / "lessons" / "extra.md",
        LESSON.replace(f"\nid: {SCENARIO_ID}\n", "\nid: extra\n"),
    )
    _assert_rejected(content_root, f"more than one lesson for scenario {SCENARIO_ID!r}")


def test_rejects_a_scenario_without_a_lesson(content_root: Path) -> None:
    (content_root / "lessons" / f"{SCENARIO_ID}.md").unlink()
    _assert_rejected(content_root, f"no lesson for scenario {SCENARIO_ID!r}")


def test_rejects_a_missing_lessons_directory(content_root: Path) -> None:
    (content_root / "lessons" / f"{SCENARIO_ID}.md").unlink()
    (content_root / "lessons").rmdir()
    _assert_rejected(content_root, "lessons directory not found")


@pytest.mark.parametrize("name", ["notes.txt", "README"])
def test_rejects_a_file_that_is_not_markdown(content_root: Path, name: str) -> None:
    _write(content_root / "lessons" / name, "text\n")
    _assert_rejected(content_root, name)


def test_rejects_a_subdirectory(content_root: Path) -> None:
    (content_root / "lessons" / "drafts.md").mkdir()
    _assert_rejected(content_root, "drafts.md")


def test_ignores_hidden_entries(content_root: Path) -> None:
    _write(content_root / "lessons" / ".DS_Store", "x")
    assert load_lessons(content_root, load_catalog(content_root)).for_scenario(SCENARIO_ID)


def test_rejects_text_that_is_not_utf8(content_root: Path) -> None:
    (content_root / "lessons" / f"{SCENARIO_ID}.md").write_bytes(LESSON.encode("utf-8") + b"\xff")
    _assert_rejected(content_root, "UTF-8")
