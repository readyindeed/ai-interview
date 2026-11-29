"""Supply-chain rules for the LLM stack (M00 D10, M01 D2 and its 2026-11-29 amendment).

* litellm has an exact ``==`` pin and is locked once, with sha256 hashes.
* The releases with known malicious code are never locked.
* The 7-day rule covers transitive packages too: ``exclude-newer`` is a cutoff,
  and each younger release is exempted for one exact version only.
* No unexpected interpreter startup hooks: the litellm 1.107.0 attack ran code
  from a ``.pth`` file at every Python start.
"""

import re
import site
import sysconfig
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
LOCK = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))

LITELLM_PIN = "1.111.0"
BANNED_LITELLM = {"1.107.0", "1.82.7", "1.82.8"}

# The 7-day cutoff, and the one-version exemptions from it (AGENTS.md §8). A
# package cutoff admits every release up to its time, so each exemption is also
# pinned to the version it was granted for. Reasons: pyproject.toml comments.
CUTOFF = "2026-11-22T00:00:00Z"
EXEMPTIONS = {
    "httpx": ("2026-11-27T00:00:00Z", "0.29.0"),  # M00 D3
    "litellm": ("2026-11-25T02:00:00Z", LITELLM_PIN),  # GHSA-w5h5-479w-p5hx
}

# Startup files that are expected in a venv. Anything else needs a human look.
# ``_editable_impl_ai_interview.pth`` is uv's editable install of this project.
KNOWN_PTH = re.compile(r"^(distutils-precedence|_virtualenv|_editable_impl_ai_interview)\.pth$")


def _locked(name: str) -> list[dict[str, object]]:
    return [p for p in LOCK["package"] if p["name"] == name]


def test_litellm_has_an_exact_pin() -> None:
    assert f"litellm=={LITELLM_PIN}" in PYPROJECT["project"]["dependencies"]


def test_litellm_is_locked_once_with_hashes() -> None:
    entries = _locked("litellm")
    assert [p["version"] for p in entries] == [LITELLM_PIN]
    artifacts = [*entries[0]["wheels"], *([entries[0]["sdist"]] if "sdist" in entries[0] else [])]  # type: ignore[misc]
    assert artifacts
    assert all(a["hash"].startswith("sha256:") for a in artifacts)


def test_banned_litellm_releases_are_never_locked() -> None:
    assert {p["version"] for p in _locked("litellm")}.isdisjoint(BANNED_LITELLM)


def test_the_lock_enforces_the_seven_day_cutoff() -> None:
    assert PYPROJECT["tool"]["uv"]["exclude-newer"] == CUTOFF
    assert LOCK["options"]["exclude-newer"] == CUTOFF


def test_every_exemption_is_recorded_and_nothing_else() -> None:
    expected = {name: cutoff for name, (cutoff, _) in EXEMPTIONS.items()}
    assert PYPROJECT["tool"]["uv"]["exclude-newer-package"] == expected
    assert LOCK["options"]["exclude-newer-package"] == expected


@pytest.mark.parametrize(("package", "version"), [(n, v) for n, (_, v) in EXEMPTIONS.items()])
def test_exempted_package_is_locked_at_its_exempted_version(package: str, version: str) -> None:
    assert [p["version"] for p in _locked(package)] == [version]


def test_no_unexpected_startup_hooks() -> None:
    paths = sysconfig.get_paths()
    dirs = {Path(paths["purelib"]), Path(paths["platlib"]), *map(Path, site.getsitepackages())}
    found = {
        path.name
        for d in dirs
        if d.is_dir()
        for path in d.iterdir()
        if path.suffix == ".pth" or path.name in {"sitecustomize.py", "usercustomize.py"}
    }
    assert {name for name in found if not KNOWN_PTH.match(name)} == set()
