"""The prompt manifest and lock (M03 D2, A2).

Which files each task sends, and proof that none of them changed silently.

**Layout.** Every prompt is a Git-versioned Markdown file under
``backend/app/prompts/<directory>/``, named ``<name>.v<N>.md``. A changed text
gets a new ``.v<N>.md`` next to the old one; the old file stays, so a stored
``llm_calls`` row keeps naming text that still exists.

**``manifest.yaml``** gives each task an integer ``version``, the ``directory``
it owns and its ordered ``parts``. A part with ``{phase}`` in its path stands
for one file per interview phase; a task with such a part needs a phase to be
rendered. A task may use another task's files: ``decision`` and ``response``
both start with the ``shared`` rules.

**``lock.json``** pins every ``*.md`` file under the root, the retained v1
files included: its sha256, the task that owns it (by directory) and that
task's version when it was locked. It also pins each task's version and the
digest of its expanded parts (``parts_sha256``), so a change to a shared file
or to a parts list is seen as a change of every task that uses it.

**Checks.**

* ``load_registry`` (startup, ``app.factory``): the manifest is valid, every
  part exists, the files on disk are exactly the locked ones, each hash and
  each task version matches. Any mismatch raises ``PromptManifestError``
  (``prompt_manifest_invalid``) and the app does not start.
* ``write_lock`` (``uv run python -m app.content.prompts --write-lock``):
  rewrites the lock after an intended change. It refuses when a file or a
  task's parts changed but the task kept its version, so "edit a prompt, forget
  the bump" fails in review and in CI (the lock test compares the writer's
  output with the committed lock).

**Hashes** are over the file bytes with ``\\r\\n`` turned into ``\\n``, so a
Windows checkout with CRLF line endings hashes like the LF one in Git. A call's
``prompt_sha256`` is the sha256 of the template it actually used: the stripped
parts joined by a blank line, before any variable is filled. Variables carry
session data, so they never enter the digest.

The lock cannot stop someone from editing ``lock.json`` by hand; it catches the
usual mistake, not a determined one.
"""

import argparse
import hashlib
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.content.schemas import INTERVIEW_PHASES

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"
MANIFEST_FILE = "manifest.yaml"
LOCK_FILE = "lock.json"
PHASE_PLACEHOLDER = "{phase}"

type Sha256 = str
_SHA256 = r"^[0-9a-f]{64}$"


class PromptManifestError(Exception):
    """The manifest or the lock is invalid or out of step with the files (D14)."""

    code: Literal["prompt_manifest_invalid"] = "prompt_manifest_invalid"

    def __init__(self, problems: list[str] | str) -> None:
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        super().__init__(f"{self.code}: " + "; ".join(self.problems))


# --- File formats ------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TaskEntry(_Strict):
    version: int = Field(ge=1)
    directory: str = Field(min_length=1)
    parts: tuple[str, ...] = Field(min_length=1)


class Manifest(_Strict):
    schema_version: Literal[1]
    tasks: dict[str, TaskEntry] = Field(min_length=1)


class LockedFile(_Strict):
    sha256: Sha256 = Field(pattern=_SHA256)
    task: str
    task_version: int = Field(ge=1)


class LockedTask(_Strict):
    version: int = Field(ge=1)
    parts_sha256: Sha256 = Field(pattern=_SHA256)


class Lock(_Strict):
    schema_version: Literal[1]
    tasks: dict[str, LockedTask]
    files: dict[str, LockedFile]


# --- What a call uses --------------------------------------------------------------------


@dataclass(frozen=True)
class PromptPart:
    path: str  # relative to the root, POSIX separators
    owner: str  # the task whose directory holds the file
    phase_specific: bool
    text: str  # stripped


@dataclass(frozen=True)
class PromptSource:
    """The trusted template of one call: the task's parts for one phase, joined."""

    task: str
    version: int
    phase: str | None
    parts: tuple[PromptPart, ...]
    template: str
    sha256: Sha256

    @property
    def prompt_id(self) -> str:
        return self.task

    @property
    def prompt_version(self) -> str:
        return f"{self.task}@{self.version}"


def file_sha256(path: Path) -> Sha256:
    """The digest of a prompt file, line endings normalized to LF."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _read_part(path: Path) -> str:
    # Universal newlines: CRLF reads as LF, as in file_sha256.
    return path.read_text(encoding="utf-8").strip()


class PromptRegistry:
    """A validated manifest over a prompt root. Build it with ``load_registry``."""

    def __init__(self, root: Path, manifest: Manifest) -> None:
        self.root = root
        self._manifest = manifest

    def versions(self) -> dict[str, int]:
        return {name: task.version for name, task in self._manifest.tasks.items()}

    def version_label(self, task: str) -> str:
        """``<task>@<N>``, the ``prompt_version`` of the task's calls."""
        return f"{task}@{self._task(task).version}"

    def _task(self, task: str) -> TaskEntry:
        entry = self._manifest.tasks.get(task)
        if entry is None:
            raise ValueError(f"unknown prompt task {task!r}")
        return entry

    def source(self, task: str, phase: str | None = None) -> PromptSource:
        entry = self._task(task)
        phased = any(PHASE_PLACEHOLDER in part for part in entry.parts)
        if phased and phase is None:
            raise ValueError(f"prompt task {task!r} needs a phase")
        if not phased and phase is not None:
            raise ValueError(f"prompt task {task!r} has no phase parts")
        if phase is not None and phase not in INTERVIEW_PHASES:
            raise ValueError(f"{phase!r} is not an interview phase")
        return _source(self, task, phase)

    def owner_of(self, relative: str) -> str | None:
        top = PurePosixPath(relative).parts[0]
        for name, task in self._manifest.tasks.items():
            if task.directory == top:
                return name
        return None


@cache
def _source(registry: PromptRegistry, task: str, phase: str | None) -> PromptSource:
    entry = registry._task(task)
    parts = []
    for template in entry.parts:
        relative = template.replace(PHASE_PLACEHOLDER, phase or "")
        parts.append(
            PromptPart(
                path=relative,
                owner=registry.owner_of(relative) or "",
                phase_specific=PHASE_PLACEHOLDER in template,
                text=_read_part(registry.root / relative),
            )
        )
    joined = "\n\n".join(part.text for part in parts)
    return PromptSource(
        task=task,
        version=entry.version,
        phase=phase,
        parts=tuple(parts),
        template=joined,
        sha256=hashlib.sha256(joined.encode("utf-8")).hexdigest(),
    )


# --- Loading and checking ----------------------------------------------------------------


def _load_yaml(path: Path) -> Manifest:
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        return Manifest.model_validate(data)
    except OSError as exc:
        raise PromptManifestError(f"{path.name}: cannot be read ({type(exc).__name__})") from None
    except yaml.YAMLError:
        raise PromptManifestError(f"{path.name}: invalid YAML") from None
    except ValidationError as exc:
        raise PromptManifestError(f"{path.name}: {_describe(exc)}") from None


def _load_lock(path: Path) -> Lock:
    try:
        return Lock.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except OSError as exc:
        raise PromptManifestError(f"{path.name}: cannot be read ({type(exc).__name__})") from None
    except json.JSONDecodeError:
        raise PromptManifestError(f"{path.name}: invalid JSON") from None
    except ValidationError as exc:
        raise PromptManifestError(f"{path.name}: {_describe(exc)}") from None


def _describe(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(item) for item in error['loc']) or 'value'}: {error['msg']}"
        for error in exc.errors()
    )


def _expand(part: str) -> list[str]:
    """The files a part stands for: one per interview phase for a ``{phase}`` part."""
    if PHASE_PLACEHOLDER in part:
        return [part.replace(PHASE_PLACEHOLDER, phase) for phase in INTERVIEW_PHASES]
    return [part]


def _expanded_parts(entry: TaskEntry) -> list[str]:
    """Every file a task can use, in order."""
    return [relative for part in entry.parts for relative in _expand(part)]


def _is_safe(relative: str) -> bool:
    path = PurePosixPath(relative)
    return (
        not path.is_absolute()
        and ".." not in path.parts
        and "\\" not in relative
        and path.suffix == ".md"
        and len(path.parts) >= 2
    )


def _check_manifest(root: Path, manifest: Manifest) -> list[str]:
    problems: list[str] = []
    directories: dict[str, str] = {}
    for name, task in manifest.tasks.items():
        if task.directory in directories:
            problems.append(f"tasks {directories[task.directory]!r} and {name!r} own one directory")
        directories[task.directory] = name
    for name, task in manifest.tasks.items():
        for template in task.parts:
            if not _is_safe(template.replace(PHASE_PLACEHOLDER, "x")):
                problems.append(f"{name}: part {template!r} is outside the prompt root")
                continue
            for relative in _expand(template):
                if PurePosixPath(relative).parts[0] not in directories:
                    problems.append(f"{name}: part {relative} is in no task's directory")
                elif not (root / relative).is_file():
                    problems.append(f"{name}: part {relative} does not exist")
    return problems


def _files_on_disk(root: Path) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*.md"))


def _parts_sha256(root: Path, entry: TaskEntry) -> Sha256:
    digest = hashlib.sha256()
    for relative in _expanded_parts(entry):
        digest.update(f"{relative}\0{file_sha256(root / relative)}\n".encode())
    return digest.hexdigest()


def _owners(manifest: Manifest) -> Mapping[str, str]:
    return {task.directory: name for name, task in manifest.tasks.items()}


def _compute_lock(root: Path, manifest: Manifest) -> tuple[Lock, list[str]]:
    """The lock the files and the manifest call for, and the problems in the way."""
    problems = _check_manifest(root, manifest)
    owners = _owners(manifest)
    files: dict[str, LockedFile] = {}
    for relative in _files_on_disk(root):
        owner = owners.get(PurePosixPath(relative).parts[0])
        if owner is None:
            problems.append(f"{relative} is in no task's directory")
            continue
        files[relative] = LockedFile(
            sha256=file_sha256(root / relative),
            task=owner,
            task_version=manifest.tasks[owner].version,
        )
    tasks: dict[str, LockedTask] = {}
    if not problems:
        for name, entry in manifest.tasks.items():
            tasks[name] = LockedTask(version=entry.version, parts_sha256=_parts_sha256(root, entry))
    return Lock(schema_version=1, tasks=tasks, files=files), problems


def load_registry(root: Path = PROMPTS_DIR) -> PromptRegistry:
    """The validated registry of ``root``. Raises ``PromptManifestError``."""
    manifest = _load_yaml(root / MANIFEST_FILE)
    lock = _load_lock(root / LOCK_FILE)
    expected, problems = _compute_lock(root, manifest)
    if problems:
        raise PromptManifestError(problems)

    for relative in sorted(set(expected.files) - set(lock.files)):
        problems.append(f"{relative} is not in {LOCK_FILE}")
    for relative in sorted(set(lock.files) - set(expected.files)):
        problems.append(f"{LOCK_FILE} names {relative}, which does not exist")
    for relative in sorted(set(expected.files) & set(lock.files)):
        want, have = expected.files[relative], lock.files[relative]
        if want.sha256 != have.sha256:
            problems.append(f"{relative}: sha256 differs from {LOCK_FILE}")
        if (want.task, want.task_version) != (have.task, have.task_version):
            problems.append(
                f"{relative}: locked as {have.task}@{have.task_version},"
                f" the manifest says {want.task}@{want.task_version}"
            )
    if set(expected.tasks) != set(lock.tasks):
        problems.append(f"the tasks of {MANIFEST_FILE} and {LOCK_FILE} differ")
    for name in sorted(set(expected.tasks) & set(lock.tasks)):
        if expected.tasks[name] != lock.tasks[name]:
            problems.append(f"task {name}: parts or version differ from {LOCK_FILE}")
    if problems:
        raise PromptManifestError(problems)
    return PromptRegistry(root, manifest)


def _changed_without_bump(root: Path, manifest: Manifest, old: Lock, new: Lock) -> list[str]:
    """Tasks whose files or parts changed while their version stayed the same."""
    changed: dict[str, list[str]] = {}

    def note(task: str, reason: str) -> None:
        old_task = old.tasks.get(task)
        if old_task is not None and manifest.tasks[task].version <= old_task.version:
            changed.setdefault(task, []).append(reason)

    using: dict[str, list[str]] = {}
    for name, entry in manifest.tasks.items():
        for relative in _expanded_parts(entry):
            using.setdefault(relative, []).append(name)

    for relative in sorted(set(old.files) | set(new.files)):
        before, after = old.files.get(relative), new.files.get(relative)
        if before is not None and after is not None and before.sha256 == after.sha256:
            continue
        users = {*(using.get(relative, [])), *(f.task for f in (before, after) if f is not None)}
        for name in sorted(u for u in users if u in manifest.tasks):
            note(name, f"{relative} changed")
    for name, locked in new.tasks.items():
        old_task = old.tasks.get(name)
        if old_task is not None and old_task.parts_sha256 != locked.parts_sha256:
            note(name, "its parts changed")

    return [
        f"{task}@{manifest.tasks[task].version} needs a version bump: " + ", ".join(reasons)
        for task, reasons in sorted(changed.items())
    ]


def write_lock(root: Path = PROMPTS_DIR) -> None:
    """Rewrites ``lock.json`` for the current files and manifest.

    Refuses (``PromptManifestError``) when a file or a task's parts changed since
    the old lock but the tasks that use them kept their version.
    """
    manifest = _load_yaml(root / MANIFEST_FILE)
    new, problems = _compute_lock(root, manifest)
    if problems:
        raise PromptManifestError(problems)
    lock_path = root / LOCK_FILE
    if lock_path.exists():
        problems = _changed_without_bump(root, manifest, _load_lock(lock_path), new)
        if problems:
            raise PromptManifestError(problems)
    text = json.dumps(new.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
    lock_path.write_bytes(text.encode("utf-8"))


@cache
def default_registry() -> PromptRegistry:
    """The registry of the app's own prompt root, validated on first use."""
    return load_registry(PROMPTS_DIR)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.content.prompts",
        description="Check the prompt manifest and lock, or rewrite the lock after a change.",
    )
    parser.add_argument(
        "--write-lock", action="store_true", help="rewrite lock.json (refuses a missing bump)"
    )
    args = parser.parse_args(argv)
    try:
        if args.write_lock:
            write_lock(PROMPTS_DIR)
        registry = load_registry(PROMPTS_DIR)
    except PromptManifestError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    versions = ", ".join(f"{t}@{v}" for t, v in sorted(registry.versions().items()))
    print(f"prompts ok: {versions}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
