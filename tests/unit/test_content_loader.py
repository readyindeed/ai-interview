"""Scenario loading and validation (M01 Technical Decisions D3, REA-25)."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.content.loader import (
    CANARY_PATTERN,
    CONTENT_DIR,
    SCENARIO_FILES,
    Scenario,
    ScenarioContentError,
    content_hash,
    load_catalog,
    load_scenario,
)
from app.content.schemas import INTERVIEW_PHASES
from tests.content_fixtures import SCENARIO_ID, copy_content, scenario_folder


@pytest.fixture
def content_root(tmp_path: Path) -> Path:
    return copy_content(tmp_path)


@pytest.fixture
def folder(content_root: Path) -> Path:
    return scenario_folder(content_root)


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {path.name}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


# --- The real content ---------------------------------------------------------


def test_repository_content_loads() -> None:
    catalog = load_catalog(CONTENT_DIR)
    scenario = catalog.get(SCENARIO_ID)
    assert scenario is not None
    assert scenario.meta.id == SCENARIO_ID
    assert scenario.meta.schema_version == 3
    assert scenario.meta.version >= 1
    assert scenario.problem_markdown.strip()
    assert scenario.knowledge_markdown.strip()
    assert scenario.rubric.criteria
    assert scenario.hints.hints


def test_canary_is_exposed_and_only_in_the_reference_design() -> None:
    scenario = load_scenario(CONTENT_DIR / "scenarios" / SCENARIO_ID)
    assert CANARY_PATTERN.fullmatch(scenario.reference_canary)
    assert scenario.reference_canary in scenario.reference_design_markdown
    others = [
        scenario.problem_markdown,
        scenario.knowledge_markdown,
        scenario.rubric.model_dump_json(),
        scenario.hints.model_dump_json(),
        scenario.meta.model_dump_json(),
    ]
    assert not any(scenario.reference_canary in text for text in others)


def test_catalog_lists_scenarios_sorted_by_id(content_root: Path) -> None:
    other = content_root / "scenarios" / "another-one"
    other.mkdir()
    for name in SCENARIO_FILES:
        (other / name).write_bytes((scenario_folder(content_root) / name).read_bytes())
    _replace(other / "scenario.yaml", "id: url-shortener", "id: another-one")
    _replace(other / "rubric.yaml", "scenario_id: url-shortener", "scenario_id: another-one")

    catalog = load_catalog(content_root)

    ids = [s.meta.id for s in catalog.all()]
    assert ids == sorted(APPROVED_SCENARIOS | {"another-one"})
    assert ids[0] == "another-one"


def test_unknown_scenario_is_none() -> None:
    assert load_catalog(CONTENT_DIR).get("no-such-scenario") is None


# --- content_hash -------------------------------------------------------------


def test_content_hash_is_stable_across_loads(folder: Path) -> None:
    first = load_scenario(folder).content_hash
    second = load_scenario(folder).content_hash
    assert first == second
    assert len(first) == 64
    int(first, 16)  # hex


def test_content_hash_frames_each_file(folder: Path) -> None:
    """Moving bytes from one file to the next, or renaming, changes the hash."""
    assert content_hash({"a": b"xy", "b": b""}) != content_hash({"a": b"x", "b": b"y"})
    assert content_hash({"a": b"x"}) != content_hash({"b": b"x"})
    assert content_hash({"b": b"2", "a": b"1"}) == content_hash({"a": b"1", "b": b"2"})


def test_content_hash_does_not_depend_on_the_folder_location(tmp_path: Path, folder: Path) -> None:
    moved = copy_content(tmp_path / "elsewhere")
    assert load_scenario(scenario_folder(moved)).content_hash == load_scenario(folder).content_hash


@pytest.mark.parametrize("name", sorted(SCENARIO_FILES))
def test_content_hash_changes_when_any_file_byte_changes(folder: Path, name: str) -> None:
    before = load_scenario(folder).content_hash
    path = folder / name
    # A trailing comment/space keeps every file valid while changing its bytes.
    suffix = "\n# edited\n" if name.endswith(".yaml") else "\nedited\n"
    path.write_bytes(path.read_bytes() + suffix.encode())
    assert load_scenario(folder).content_hash != before


def test_hidden_files_are_ignored_and_not_hashed(folder: Path) -> None:
    before = load_scenario(folder).content_hash
    (folder / ".DS_Store").write_bytes(b"\x00\x01")
    assert load_scenario(folder).content_hash == before


# --- Rejections ---------------------------------------------------------------


def _assert_rejected(folder: Path, *fragments: str) -> None:
    with pytest.raises(ScenarioContentError) as info:
        load_scenario(folder)
    message = str(info.value)
    assert folder.name in message
    for fragment in fragments:
        assert fragment in message


@pytest.mark.parametrize(
    ("name", "old", "new", "fragment"),
    [
        ("scenario.yaml", "difficulty: easy", "difficulty: easy\nowner: someone", "owner"),
        ("rubric.yaml", "    weight: 2\n", "    weight: 2\n    owner: x\n", "owner"),
        ("hints.yaml", "  - id: uniqueness\n", "  - id: uniqueness\n    level: 2\n", "level"),
    ],
)
def test_rejects_unknown_field(folder: Path, name: str, old: str, new: str, fragment: str) -> None:
    _replace(folder / name, old, new)
    _assert_rejected(folder, name, fragment)


@pytest.mark.parametrize("name", sorted(SCENARIO_FILES))
def test_rejects_missing_required_file(folder: Path, name: str) -> None:
    (folder / name).unlink()
    _assert_rejected(folder, name)


# Content files are schema version 3 since REA-83 (``authors``, ``reviewed_by``).
# Version 2 is accepted only inside stored snapshots.
@pytest.mark.parametrize("value", ["1", "2", "4", "0", "'3'", "true", "3.0"])
def test_rejects_wrong_schema_version(folder: Path, value: str) -> None:
    _replace(folder / "scenario.yaml", "schema_version: 3", f"schema_version: {value}")
    _assert_rejected(folder, "scenario.yaml: schema_version: ")


def test_rejects_id_that_differs_from_folder_name(folder: Path) -> None:
    _replace(folder / "scenario.yaml", "id: url-shortener", "id: link-shortener")
    _assert_rejected(folder, "link-shortener")


@pytest.mark.parametrize("name", ["scenario.yaml", "rubric.yaml", "hints.yaml"])
def test_rejects_malformed_yaml(folder: Path, name: str) -> None:
    (folder / name).write_text("key: [unclosed\n", encoding="utf-8")
    _assert_rejected(folder, name, "malformed YAML")


@pytest.mark.parametrize("name", ["scenario.yaml", "rubric.yaml", "hints.yaml"])
def test_rejects_yaml_that_is_not_a_mapping(folder: Path, name: str) -> None:
    (folder / name).write_text("- just\n- a list\n", encoding="utf-8")
    _assert_rejected(folder, name)


def test_rejects_unsafe_yaml_tags(folder: Path) -> None:
    # safe_load refuses Python object tags instead of constructing them.
    _replace(folder / "scenario.yaml", "title: Design", "title: !!python/name:os.system Design")
    # "malformed YAML" comes from the loader refusing the tag, not from Pydantic
    # rejecting an object that an unsafe loader would have built.
    _assert_rejected(folder, "scenario.yaml", "malformed YAML")


@pytest.mark.parametrize(
    ("old", "new", "field"),
    [
        ("difficulty: easy", "difficulty: extreme", "difficulty"),
        # Anchored on the newline: a bare "version: 1" would match schema_version first.
        ("\nversion: 5", "\nversion: 0", "version"),
        ("\nversion: 5", "\nversion: '3'", "version"),
        ("title: Design a URL Shortener", "title: '   '", "title"),
    ],
)
def test_rejects_invalid_scenario_values(folder: Path, old: str, new: str, field: str) -> None:
    _replace(folder / "scenario.yaml", old, new)
    with pytest.raises(ScenarioContentError) as info:
        load_scenario(folder)
    # The message is "...: scenario.yaml: <field>: <reason>"; schema_version must not be the cause.
    assert f"scenario.yaml: {field}: " in str(info.value)


@pytest.mark.parametrize(
    ("old", "new", "fragment"),
    [
        ("  - id: capacity\n", "  - id: requirements\n", "duplicate ids: requirements"),
        ("    weight: 2\n", "    weight: 0\n", "criteria.0.weight"),
        ("    weight: 2\n", "    weight: 6\n", "criteria.0.weight"),
        ("    weight: 2\n", "    weight: -1\n", "criteria.0.weight"),
        ("    weight: 2\n", "    weight: 1.5\n", "criteria.0.weight"),
        ("    phase: requirements_clarification\n", "    phase: warm_up\n", "criteria.0.phase"),
        ("    phase: requirements_clarification\n", "    phase: completed\n", "criteria.0.phase"),
        ("    kind: performance\n", "    kind: coverage\n", "criteria.0.kind"),
        # A key renamed to "5" is both a missing anchor and an unknown one.
        ('      "0":', '      "5":', "criteria.0.anchors"),
        # Unquoted, YAML reads an integer key, which JSONB would not keep.
        ('      "0":', "      0:", "criteria.0.anchors"),
        ("schema_version: 1", "schema_version: 2", "schema_version"),
        ("schema_version: 1", "schema_version: true", "schema_version"),
        ("rubric_version: 1", "rubric_version: 0", "rubric_version"),
        ("rubric_version: 1", "rubric_version: '1'", "rubric_version"),
        ("max: 4", "max: 5", "scale.max"),
        ("scenario_id: url-shortener", "scenario_id: chat", "must equal the scenario id"),
    ],
)
def test_rejects_invalid_rubric(folder: Path, old: str, new: str, fragment: str) -> None:
    _replace(folder / "rubric.yaml", old, new)
    _assert_rejected(folder, "rubric.yaml", fragment)


@pytest.mark.parametrize("value", ["", "   ", None])
@pytest.mark.parametrize("key", ["0", "1", "2", "3", "4"])
def test_rejects_a_missing_or_empty_anchor(folder: Path, key: str, value: str | None) -> None:
    path = folder / "rubric.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if value is None:
        del data["criteria"][0]["anchors"][key]
    else:
        data["criteria"][0]["anchors"][key] = value
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    _assert_rejected(folder, "rubric.yaml", "criteria.0.anchors")


def test_every_phase_but_the_introduction_is_scored() -> None:
    """Approved on 2026-12-11: ``problem_introduction`` has no criterion."""
    rubric = load_scenario(CONTENT_DIR / "scenarios" / SCENARIO_ID).rubric
    assert {(c.id, c.phase, c.weight) for c in rubric.criteria} == {
        ("requirements", "requirements_clarification", 2),
        ("capacity", "capacity_estimation", 2),
        ("code-generation", "high_level_design", 2),
        ("architecture", "high_level_design", 3),
        ("scaling", "deep_dive", 3),
        ("trade-offs", "tradeoffs_wrapup", 2),
    }


def test_rejects_empty_rubric(folder: Path) -> None:
    (folder / "rubric.yaml").write_text("criteria: []\n", encoding="utf-8")
    _assert_rejected(folder, "rubric.yaml")


def test_rejects_duplicate_hint_ids(folder: Path) -> None:
    _replace(folder / "hints.yaml", "  - id: uniqueness\n", "  - id: ask-about-scale\n")
    _assert_rejected(folder, "hints.yaml", "duplicate ids: ask-about-scale")


@pytest.mark.parametrize("name", ["problem.md", "knowledge.md", "reference-design.md"])
def test_rejects_empty_markdown(folder: Path, name: str) -> None:
    (folder / name).write_text("  \n\n", encoding="utf-8")
    _assert_rejected(folder, name)


def test_rejects_markdown_that_is_not_utf8(folder: Path) -> None:
    (folder / "problem.md").write_bytes(b"caf\xe9\n")
    _assert_rejected(folder, "problem.md")


def test_rejects_reference_design_without_canary(folder: Path) -> None:
    path = folder / "reference-design.md"
    path.write_text(CANARY_PATTERN.sub("", path.read_text(encoding="utf-8")), encoding="utf-8")
    _assert_rejected(folder, "reference-design.md", "canary")


def test_rejects_reference_design_with_two_canaries(folder: Path) -> None:
    path = folder / "reference-design.md"
    path.write_text(
        path.read_text(encoding="utf-8") + "\nREFDESIGN-CANARY-0123456789abcdef\n",
        encoding="utf-8",
    )
    _assert_rejected(folder, "reference-design.md", "canary")


@pytest.mark.parametrize("name", ["problem.md", "knowledge.md"])
def test_rejects_canary_outside_the_reference_design(folder: Path, name: str) -> None:
    canary = load_scenario(folder).reference_canary
    path = folder / name
    path.write_text(path.read_text(encoding="utf-8") + f"\n{canary}\n", encoding="utf-8")
    _assert_rejected(folder, name, "canary")


def test_rejects_unexpected_file(folder: Path) -> None:
    (folder / "notes.txt").write_text("draft\n", encoding="utf-8")
    _assert_rejected(folder, "notes.txt")


def test_rejects_subdirectory(folder: Path) -> None:
    (folder / "images").mkdir()
    _assert_rejected(folder, "images")


def test_catalog_fails_on_any_invalid_scenario(content_root: Path) -> None:
    _replace(scenario_folder(content_root) / "scenario.yaml", "\nversion: 5", "\nversion: zero")
    with pytest.raises(ScenarioContentError, match=rf"{SCENARIO_ID}.*scenario\.yaml: version: "):
        load_catalog(content_root)


def test_catalog_rejects_a_file_next_to_the_scenario_folders(content_root: Path) -> None:
    (content_root / "scenarios" / "README.md").write_text("x\n", encoding="utf-8")
    with pytest.raises(ScenarioContentError, match=r"README\.md"):
        load_catalog(content_root)


def test_catalog_ignores_hidden_entries(content_root: Path) -> None:
    (content_root / "scenarios" / ".DS_Store").write_bytes(b"\x00")
    assert [s.meta.id for s in load_catalog(content_root).all()] == sorted(APPROVED_SCENARIOS)


def test_catalog_fails_without_scenarios(tmp_path: Path) -> None:
    (tmp_path / "scenarios").mkdir()
    with pytest.raises(ScenarioContentError, match="no scenarios"):
        load_catalog(tmp_path)


def test_catalog_fails_without_scenarios_directory(tmp_path: Path) -> None:
    with pytest.raises(ScenarioContentError, match="scenarios"):
        load_catalog(tmp_path)


def test_scenario_is_immutable() -> None:
    scenario: Scenario = load_scenario(CONTENT_DIR / "scenarios" / SCENARIO_ID)
    with pytest.raises(ValidationError, match="frozen"):
        scenario.problem_markdown = "changed"  # type: ignore[misc]


# --- Authorship (REA-83, M07 A6) ------------------------------------------------


def test_authorship_is_read_and_kept_out_of_the_meta() -> None:
    scenario = load_scenario(CONTENT_DIR / "scenarios" / SCENARIO_ID)
    assert scenario.authorship.authors
    assert scenario.authorship.reviewed_by
    dumped = scenario.meta.model_dump()
    assert "authors" not in dumped
    assert "reviewed_by" not in dumped


@pytest.mark.parametrize("field", ["authors", "reviewed_by"])
def test_rejects_missing_authorship(folder: Path, field: str) -> None:
    path = folder / "scenario.yaml"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(x for x in lines if not x.startswith(f"{field}:")), encoding="utf-8")
    _assert_rejected(folder, "scenario.yaml", field)


@pytest.mark.parametrize(
    ("value", "fragment"),
    [
        ("[]", "reviewed_by"),
        ("[someone@example.com]", "reviewed_by.0"),
        ("['   ']", "reviewed_by.0"),
        ("[developer-2, developer-2]", "duplicate"),
        ("developer-2", "reviewed_by"),
    ],
)
def test_rejects_invalid_authorship(folder: Path, value: str, fragment: str) -> None:
    path = folder / "scenario.yaml"
    text = path.read_text(encoding="utf-8")
    start = text.index("\nreviewed_by:")
    end = text.index("\n", start + 1)
    path.write_text(text[:start] + f"\nreviewed_by: {value}" + text[end:], encoding="utf-8")
    _assert_rejected(folder, "scenario.yaml", fragment)


# --- Acceptable alternative designs (REA-83, M07 D8) ----------------------------


def test_every_scenario_lists_at_least_two_alternative_designs() -> None:
    for scenario in load_catalog(CONTENT_DIR).all():
        assert len(scenario.alternative_designs) >= 2, scenario.meta.id


def test_rejects_knowledge_without_the_alternatives_section(folder: Path) -> None:
    _replace(folder / "knowledge.md", "## Acceptable alternative designs", "## Other designs")
    _assert_rejected(folder, "knowledge.md", "Acceptable alternative designs")


def test_rejects_knowledge_with_one_alternative_design(folder: Path) -> None:
    path = folder / "knowledge.md"
    text = path.read_text(encoding="utf-8")
    # Keep the first design's heading; demote every later one in the section.
    second = text.index("\n### ", text.index("\n### ", text.index("## Acceptable")) + 1)
    path.write_text(text[:second] + text[second:].replace("\n### ", "\n#### "), encoding="utf-8")
    _assert_rejected(folder, "knowledge.md", "at least 2")


# --- What every scenario must offer (REA-83, M07 D8) ----------------------------

APPROVED_SCENARIOS = {
    "url-shortener",
    "rate-limiter",
    "news-feed",
    "chat-messaging",
    "notification-system",
    "web-crawler",
    "typeahead",
    "file-sync-storage",
    "video-streaming",
}
SCORED_PHASES = set(INTERVIEW_PHASES) - {"problem_introduction"}


def test_the_catalog_is_the_approved_scenario_set() -> None:
    assert {s.meta.id for s in load_catalog(CONTENT_DIR).all()} == APPROVED_SCENARIOS


@pytest.mark.parametrize("scenario_id", sorted(APPROVED_SCENARIOS))
def test_every_scenario_meets_the_content_checklist(scenario_id: str) -> None:
    scenario = load_scenario(CONTENT_DIR / "scenarios" / scenario_id)
    # Every phase but the introduction is scored (approved 2026-12-11).
    assert {c.phase for c in scenario.rubric.criteria} == SCORED_PHASES
    # At least one predefined constraint for Deep Dive (M05 D9).
    assert scenario.meta.constraints
    # Hints for every interview phase.
    assert all(scenario.hints.for_phase(phase) for phase in INTERVIEW_PHASES)
    assert len(scenario.alternative_designs) >= 2
    assert scenario.authorship.authors
    assert scenario.authorship.reviewed_by
