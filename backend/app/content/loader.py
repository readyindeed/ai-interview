"""Loads and validates every scenario under ``content/scenarios/`` (M01 D3).

The app calls ``load_catalog`` once, in the lifespan; nothing is read at import
time. Any invalid scenario raises ``ScenarioContentError`` and startup fails:
a broken scenario is never skipped.

Folder rules:

* exactly the files in ``SCENARIO_FILES``; any other file or directory is an
  error, except hidden entries (names starting with ``.``, such as ``.DS_Store``),
  which are ignored;
* ``reference-design.md`` contains exactly one ``REFDESIGN-CANARY-<16 hex>``
  marker, and no other file contains it. Tests and evals search prompts and
  events for ``Scenario.reference_canary`` to detect a reference-design leak;
* ``knowledge.md`` has a ``## Acceptable alternative designs`` section with at
  least two ``### `` sub-headings, one per design (REA-83, M07 D8).
"""

import hashlib
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from app.content.schemas import (
    ContentHash,
    Hints,
    Rubric,
    ScenarioAuthorship,
    ScenarioFile,
    ScenarioMeta,
)

# The repository's content/ tree: backend/app/content/loader.py -> repo root.
# The runtime image keeps the same layout (/app/backend, /app/content).
CONTENT_DIR = Path(__file__).resolve().parents[3] / "content"

SCENARIO_YAML = "scenario.yaml"
PROBLEM_MD = "problem.md"
KNOWLEDGE_MD = "knowledge.md"
RUBRIC_YAML = "rubric.yaml"
HINTS_YAML = "hints.yaml"
REFERENCE_DESIGN_MD = "reference-design.md"
SCENARIO_FILES = frozenset(
    {SCENARIO_YAML, PROBLEM_MD, KNOWLEDGE_MD, RUBRIC_YAML, HINTS_YAML, REFERENCE_DESIGN_MD}
)

CANARY_PATTERN = re.compile(r"REFDESIGN-CANARY-[0-9a-f]{16}")

ALTERNATIVES_HEADING = "## Acceptable alternative designs"
MIN_ALTERNATIVE_DESIGNS = 2


class ScenarioContentError(Exception):
    """A scenario folder is missing, malformed or invalid. The message names the
    scenario and the file, and is safe to log (content is ours, not user input)."""


class Scenario(BaseModel):
    """One validated scenario, as loaded from disk. Frozen, so it can be shared."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    meta: ScenarioMeta
    # Not part of the session snapshot: it never changes an interview.
    authorship: ScenarioAuthorship
    problem_markdown: str
    knowledge_markdown: str
    rubric: Rubric
    hints: Hints
    reference_design_markdown: str
    content_hash: ContentHash
    reference_canary: str
    # The ``###`` headings of the knowledge file's alternatives section.
    alternative_designs: tuple[str, ...]


class ScenarioCatalog:
    """The scenarios loaded at startup, by id. Read-only after construction."""

    def __init__(self, scenarios: Iterable[Scenario]) -> None:
        self._by_id = {s.meta.id: s for s in sorted(scenarios, key=lambda s: s.meta.id)}

    def get(self, scenario_id: str) -> Scenario | None:
        return self._by_id.get(scenario_id)

    def all(self) -> tuple[Scenario, ...]:
        """All scenarios, sorted by id."""
        return tuple(self._by_id.values())


def load_catalog(content_dir: Path = CONTENT_DIR) -> ScenarioCatalog:
    """Loads every folder under ``<content_dir>/scenarios``. At least one is required."""
    scenarios_dir = content_dir / "scenarios"
    if not scenarios_dir.is_dir():
        raise ScenarioContentError(f"scenarios directory not found: {scenarios_dir}")
    scenarios = []
    for entry in sorted(scenarios_dir.iterdir()):
        if entry.name.startswith("."):
            continue
        if not entry.is_dir():
            raise ScenarioContentError(
                f"unexpected file in {scenarios_dir}: {entry.name!r} (only scenario folders)"
            )
        scenarios.append(load_scenario(entry))
    if not scenarios:
        raise ScenarioContentError(f"no scenarios found in {scenarios_dir}")
    return ScenarioCatalog(scenarios)


def load_scenario(folder: Path) -> Scenario:
    """Reads and validates one scenario folder."""
    name = folder.name
    files = _read_files(folder)

    meta, authorship = _parse_yaml(name, SCENARIO_YAML, files, ScenarioFile).split()
    if meta.id != name:
        raise ScenarioContentError(
            f"scenario {name!r}: {SCENARIO_YAML}: id {meta.id!r} must equal the folder name"
        )
    rubric = _parse_yaml(name, RUBRIC_YAML, files, Rubric)
    if rubric.scenario_id != name:
        raise ScenarioContentError(
            f"scenario {name!r}: {RUBRIC_YAML}: scenario_id {rubric.scenario_id!r} "
            "must equal the scenario id"
        )
    hints = _parse_yaml(name, HINTS_YAML, files, Hints)
    problem = _markdown(name, PROBLEM_MD, files)
    knowledge = _markdown(name, KNOWLEDGE_MD, files)
    reference = _markdown(name, REFERENCE_DESIGN_MD, files)

    return Scenario(
        meta=meta,
        authorship=authorship,
        problem_markdown=problem,
        knowledge_markdown=knowledge,
        rubric=rubric,
        hints=hints,
        reference_design_markdown=reference,
        content_hash=content_hash(files),
        reference_canary=_canary(name, files),
        alternative_designs=_alternative_designs(name, knowledge),
    )


def content_hash(files: Mapping[str, bytes]) -> str:
    """sha256 (hex) over the sorted file names and their bytes.

    Each file is framed as ``name NUL length(8 bytes) bytes``, so moving bytes
    from one file to the next, or renaming a file, always changes the hash.
    """
    digest = hashlib.sha256()
    for file_name in sorted(files):
        data = files[file_name]
        digest.update(file_name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def _read_files(folder: Path) -> dict[str, bytes]:
    name = folder.name
    if not folder.is_dir():
        raise ScenarioContentError(f"scenario {name!r}: folder not found: {folder}")
    entries = {e.name: e for e in folder.iterdir() if not e.name.startswith(".")}
    unexpected = sorted(set(entries) - SCENARIO_FILES)
    if unexpected:
        raise ScenarioContentError(
            f"scenario {name!r}: unexpected entries: {', '.join(unexpected)}"
        )
    missing = sorted(SCENARIO_FILES - set(entries))
    if missing:
        raise ScenarioContentError(f"scenario {name!r}: missing files: {', '.join(missing)}")
    not_files = sorted(n for n, e in entries.items() if not e.is_file())
    if not_files:
        raise ScenarioContentError(f"scenario {name!r}: not regular files: {', '.join(not_files)}")
    return {n: e.read_bytes() for n, e in entries.items()}


def _text(scenario: str, file_name: str, files: Mapping[str, bytes]) -> str:
    try:
        return files[file_name].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ScenarioContentError(
            f"scenario {scenario!r}: {file_name}: not valid UTF-8 (byte {exc.start})"
        ) from None


def _parse_yaml[M: BaseModel](
    scenario: str, file_name: str, files: Mapping[str, bytes], model: type[M]
) -> M:
    where = f"scenario {scenario!r}: {file_name}"
    try:
        data: Any = yaml.safe_load(_text(scenario, file_name, files))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        position = f" at line {mark.line + 1}" if mark is not None else ""
        raise ScenarioContentError(f"{where}: malformed YAML{position}") from None
    if not isinstance(data, dict):
        raise ScenarioContentError(f"{where}: expected a mapping at the top level")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ScenarioContentError(f"{where}: {describe_validation_error(exc)}") from None


def describe_validation_error(exc: ValidationError) -> str:
    """``field.path: message; ...`` without the offending input values."""
    parts = []
    for error in exc.errors(include_input=False, include_url=False):
        location = ".".join(str(part) for part in error["loc"]) or "(root)"
        parts.append(f"{location}: {error['msg']}")
    return "; ".join(parts)


def _markdown(scenario: str, file_name: str, files: Mapping[str, bytes]) -> str:
    text = _text(scenario, file_name, files)
    if not text.strip():
        raise ScenarioContentError(f"scenario {scenario!r}: {file_name}: file is empty")
    return text


def _canary(scenario: str, files: Mapping[str, bytes]) -> str:
    found = CANARY_PATTERN.findall(_text(scenario, REFERENCE_DESIGN_MD, files))
    if len(found) != 1:
        raise ScenarioContentError(
            f"scenario {scenario!r}: {REFERENCE_DESIGN_MD}: expected exactly one canary "
            f"marker REFDESIGN-CANARY-<16 hex>, found {len(found)}"
        )
    for file_name in sorted(SCENARIO_FILES - {REFERENCE_DESIGN_MD}):
        if CANARY_PATTERN.search(_text(scenario, file_name, files)):
            raise ScenarioContentError(
                f"scenario {scenario!r}: {file_name}: contains a canary marker; "
                f"only {REFERENCE_DESIGN_MD} may"
            )
    return str(found[0])


def _alternative_designs(scenario: str, knowledge: str) -> tuple[str, ...]:
    """The ``###`` headings under ``## Acceptable alternative designs``, up to
    the next ``##`` heading. At least two are required (M07 D8)."""
    lines = [line.rstrip() for line in knowledge.splitlines()]
    where = f"scenario {scenario!r}: {KNOWLEDGE_MD}"
    if ALTERNATIVES_HEADING not in lines:
        raise ScenarioContentError(f"{where}: missing the section {ALTERNATIVES_HEADING!r}")
    start = lines.index(ALTERNATIVES_HEADING) + 1
    designs: list[str] = []
    for line in lines[start:]:
        if line.startswith("## "):
            break
        if line.startswith("### ") and line[4:].strip():
            designs.append(line[4:].strip())
    if len(designs) < MIN_ALTERNATIVE_DESIGNS:
        raise ScenarioContentError(
            f"{where}: {ALTERNATIVES_HEADING!r} needs at least {MIN_ALTERNATIVE_DESIGNS} "
            f"'### ' designs, found {len(designs)}"
        )
    return tuple(designs)
