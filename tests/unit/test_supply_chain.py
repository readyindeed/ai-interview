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
    # REA-99: 4.2.12 has 30 advisories fixed in 4.3.0 (GHSA-7mx6-8qvh-pvc4 among
    # them); 4.3.3 (2026-12-04) is the 4.3 patch at least 7 days old.
    "filelock": ("2026-12-05T00:00:00Z", "4.3.3"),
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


# M02 D14: the LangChain family enters with exact pins on the latest patch that
# was at least 7 days old on 2026-12-02 (REA-19). langchain-litellm is not used
# in T03 (D14 amendment of 2026-11-30), so it must not be locked.
M02_PINS = {"langchain-core": "1.8.4", "langgraph": "1.2.24"}


@pytest.mark.parametrize(("package", "version"), sorted(M02_PINS.items()))
def test_m02_packages_have_exact_pins_and_are_locked_once(package: str, version: str) -> None:
    assert f"{package}=={version}" in PYPROJECT["project"]["dependencies"]
    assert [p["version"] for p in _locked(package)] == [version]


def test_langchain_litellm_is_not_locked() -> None:
    assert _locked("langchain-litellm") == []


def test_langsmiths_pytest_plugin_is_not_loaded(pytestconfig: pytest.Config) -> None:
    """LangSmith stays off (M00 D10): its pytest plugin never runs in our test sessions."""
    assert pytestconfig.pluginmanager.get_plugin("langsmith_plugin") is None


# M06 D13 (REA-64): the checkpointer packages, the versions the REA-28 spike
# resolved under the app's cutoffs. langgraph-checkpoint-postgres has an exact
# pin; psycopg and psycopg-pool stay on the 3.3 line.
M06_LOCKED = {
    "langgraph-checkpoint-postgres": "3.2.1",
    "psycopg": "3.3.9",
    "psycopg-binary": "3.3.9",
    "psycopg-pool": "3.3.3",
}
M06_REQUIREMENTS = (
    "langgraph-checkpoint-postgres==3.2.1",
    "psycopg[binary]>=3.3.9,<3.4",
    "psycopg-pool>=3.3.3,<3.4",
)


@pytest.mark.parametrize("requirement", M06_REQUIREMENTS)
def test_m06_checkpointer_requirements_are_declared(requirement: str) -> None:
    assert requirement in PYPROJECT["project"]["dependencies"]


@pytest.mark.parametrize(("package", "version"), sorted(M06_LOCKED.items()))
def test_m06_checkpointer_packages_are_locked_once(package: str, version: str) -> None:
    assert [p["version"] for p in _locked(package)] == [version]
