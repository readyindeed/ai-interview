"""The prompt manifest and lock (M03 D2, A2; REA-18).

``manifest.yaml`` gives each task an integer version and its ordered parts;
``lock.json`` pins the sha256 of every prompt file under the root and the task
version it was locked at. Startup refuses a mismatch (``prompt_manifest_invalid``),
and the lock writer refuses a changed file whose tasks did not bump their version.
"""

import hashlib
import json
import logging
import shutil
from pathlib import Path

import pytest
import yaml

from app.config import Settings
from app.content.prompts import (
    PROMPTS_DIR,
    PromptManifestError,
    default_registry,
    load_registry,
    write_lock,
)
from app.content.schemas import INTERVIEW_PHASES
from app.factory import create_app
from app.readiness import ReadinessResult


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A copy of the real prompt root that a test may break."""
    copy = tmp_path / "prompts"
    shutil.copytree(PROMPTS_DIR, copy)
    return copy


def _manifest(root: Path) -> dict[str, object]:
    data = yaml.safe_load((root / "manifest.yaml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _bump(root: Path, task: str) -> None:
    data = _manifest(root)
    data["tasks"][task]["version"] += 1  # type: ignore[index]
    (root / "manifest.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _append(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


# --- The real manifest ------------------------------------------------------------------


def test_the_real_manifest_and_lock_are_valid() -> None:
    registry = load_registry(PROMPTS_DIR)
    assert registry.versions() == {
        "shared": 4,
        "decision": 6,
        "response": 5,
        "baseline_response": 1,
        "summary": 1,
        "report_criterion_eval": 1,
        "report_single_pass_eval": 1,
        "report_synthesis": 1,
    }


def test_every_prompt_file_is_locked_including_the_retained_v1_files() -> None:
    lock = json.loads((PROMPTS_DIR / "lock.json").read_text(encoding="utf-8"))
    on_disk = sorted(p.relative_to(PROMPTS_DIR).as_posix() for p in PROMPTS_DIR.rglob("*.md"))
    assert sorted(lock["files"]) == on_disk
    for retained in (
        "shared/rules.v1.md",
        "decision/decision.v1.md",
        "response/response.v1.md",
        "baseline/interviewer.v1.md",
    ):
        assert retained in lock["files"]


def test_the_lock_on_disk_is_what_the_writer_would_write(root: Path) -> None:
    """Nobody edited a prompt file and forgot to run the writer."""
    before = (root / "lock.json").read_bytes()
    write_lock(root)
    assert (root / "lock.json").read_bytes() == before


def test_decision_parts_are_the_m05_files_in_order() -> None:
    source = default_registry().source("decision", "deep_dive")
    assert [part.path for part in source.parts] == [
        "shared/rules.v4.md",
        "decision/decision.v6.md",
        "decision/phases/deep_dive.v1.md",
    ]
    assert source.prompt_id == "decision"
    assert source.prompt_version == "decision@6"


@pytest.mark.parametrize("phase", INTERVIEW_PHASES)
def test_the_sha256_pins_the_joined_template_of_each_phase(phase: str) -> None:
    source = default_registry().source("response", phase)
    texts = [(PROMPTS_DIR / part.path).read_text(encoding="utf-8").strip() for part in source.parts]
    joined = "\n\n".join(texts)
    assert source.template == joined
    assert source.sha256 == hashlib.sha256(joined.encode("utf-8")).hexdigest()


def test_each_phase_has_its_own_digest() -> None:
    registry = default_registry()
    digests = {registry.source("decision", phase).sha256 for phase in INTERVIEW_PHASES}
    assert len(digests) == len(INTERVIEW_PHASES)


def test_a_phase_task_needs_a_phase_and_a_plain_task_refuses_one() -> None:
    registry = default_registry()
    with pytest.raises(ValueError, match="needs a phase"):
        registry.source("decision")
    with pytest.raises(ValueError, match="has no phase"):
        registry.source("baseline_response", "deep_dive")
    with pytest.raises(ValueError, match="unknown prompt task"):
        registry.source("no_such_task")


# --- Lock: a file change needs a version bump ---------------------------------------


def test_a_changed_file_without_a_version_bump_is_refused(root: Path) -> None:
    _append(root, "decision/decision.v6.md", "\nOne more rule.\n")
    with pytest.raises(
        PromptManifestError,
        match=r"decision@6 needs a version bump: decision/decision\.v6\.md changed",
    ):
        write_lock(root)


def test_a_changed_file_passes_after_the_bump(root: Path) -> None:
    _append(root, "decision/decision.v6.md", "\nOne more rule.\n")
    _bump(root, "decision")
    write_lock(root)
    assert load_registry(root).source("decision", "deep_dive").prompt_version == "decision@7"


def test_a_shared_file_needs_a_bump_of_every_task_that_uses_it(root: Path) -> None:
    _append(root, "shared/rules.v4.md", "\nAnother shared rule.\n")
    _bump(root, "shared")
    with pytest.raises(PromptManifestError) as raised:
        write_lock(root)
    for task in ("decision@6", "response@5"):
        assert task in str(raised.value)
    # The summary task still joins ``rules.v2.md`` (summary@1, REA-31): not affected.
    assert "summary@" not in str(raised.value)
    _bump(root, "decision")
    _bump(root, "response")
    write_lock(root)
    assert load_registry(root).versions()["response"] == 6


def test_a_retained_shared_file_still_in_use_needs_its_users_bump(root: Path) -> None:
    _append(root, "shared/rules.v2.md", "\nAnother shared rule.\n")
    with pytest.raises(PromptManifestError, match=r"summary@1 needs a version bump"):
        write_lock(root)


def test_a_retained_file_cannot_change_silently(root: Path) -> None:
    _append(root, "response/response.v1.md", "\nEdited history.\n")
    with pytest.raises(PromptManifestError, match=r"response/response\.v1\.md"):
        write_lock(root)


def test_changing_the_parts_list_needs_a_bump(root: Path) -> None:
    data = _manifest(root)
    data["tasks"]["response"]["parts"][1] = "response/response.v2.md"  # type: ignore[index]
    (root / "manifest.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(PromptManifestError, match="response@5"):
        write_lock(root)


def test_crlf_and_lf_files_lock_to_the_same_hash(root: Path) -> None:
    """A Windows checkout with CRLF line endings must not look like a change."""
    path = root / "decision" / "phases" / "deep_dive.v1.md"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    registry = load_registry(root)
    assert registry.source("decision", "deep_dive") == default_registry().source(
        "decision", "deep_dive"
    )


# --- Startup validation --------------------------------------------------------------


def test_an_edited_file_without_relocking_is_invalid(root: Path) -> None:
    _append(root, "response/phases/deep_dive.v1.md", "\nSneaky.\n")
    with pytest.raises(PromptManifestError, match="sha256"):
        load_registry(root)


def test_a_bump_without_relocking_is_invalid(root: Path) -> None:
    _bump(root, "baseline_response")
    with pytest.raises(PromptManifestError, match="baseline_response"):
        load_registry(root)


def test_an_unlocked_file_is_invalid(root: Path) -> None:
    (root / "decision" / "decision.v3.md").write_text("draft", encoding="utf-8")
    with pytest.raises(PromptManifestError, match=r"decision/decision\.v3\.md"):
        load_registry(root)


def test_a_missing_part_is_invalid(root: Path) -> None:
    (root / "response" / "phases" / "deep_dive.v1.md").unlink()
    with pytest.raises(PromptManifestError, match=r"response/phases/deep_dive\.v1\.md"):
        load_registry(root)


@pytest.mark.parametrize(
    "corruption",
    [
        "tasks: [not, a, mapping",  # invalid YAML
        "schema_version: 1\ntasks: {}\n",  # no tasks
        "schema_version: 2\ntasks: {}\n",  # unknown schema
        "just text",
    ],
)
def test_a_corrupted_manifest_is_invalid(root: Path, corruption: str) -> None:
    (root / "manifest.yaml").write_text(corruption, encoding="utf-8")
    with pytest.raises(PromptManifestError) as raised:
        load_registry(root)
    assert raised.value.code == "prompt_manifest_invalid"


def test_a_part_outside_the_root_is_invalid(root: Path) -> None:
    data = _manifest(root)
    data["tasks"]["shared"]["parts"] = ["../outside.md"]  # type: ignore[index]
    (root / "manifest.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(PromptManifestError, match="outside"):
        load_registry(root)


def test_a_corrupted_lock_is_invalid(root: Path) -> None:
    (root / "lock.json").write_text("{", encoding="utf-8")
    with pytest.raises(PromptManifestError, match=r"lock\.json"):
        load_registry(root)


async def _ready() -> ReadinessResult:
    return ReadinessResult(ready=True)


async def test_a_corrupted_manifest_stops_startup(
    root: Path, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    (root / "manifest.yaml").write_text("tasks: [", encoding="utf-8")
    application = create_app(settings, readiness_check=_ready, prompts_dir=root)
    caplog.set_level(logging.ERROR)
    with pytest.raises(PromptManifestError):
        async with application.router.lifespan_context(application):
            pass  # pragma: no cover - startup must fail first
    assert "prompt_manifest_invalid" in caplog.text


async def test_a_valid_manifest_lets_startup_continue(root: Path, settings: Settings) -> None:
    default_registry.cache_clear()
    application = create_app(settings, readiness_check=_ready, prompts_dir=root)
    async with application.router.lifespan_context(application):
        assert application.state.prompts.versions()["decision"] == 6
        # The registry the calls use is loaded at startup, not by the first turn.
        assert default_registry.cache_info().currsize == 1
