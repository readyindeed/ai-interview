"""Supply-chain checks on the synced environment and the lockfile.

* No interpreter startup hooks: the litellm 1.107.0 attack ran code from a
  ``.pth`` file at every Python start, so any ``.pth`` / ``sitecustomize`` /
  ``usercustomize`` other than the known kinds is a blocker.
* Every direct pin is locked at its exact version with sha256 hashes.
* Every license is permissive (MIT, BSD, Apache) or a recorded exception.
"""

import re
import site
import sys
import sysconfig
import tomllib
from importlib.metadata import Distribution, distributions
from pathlib import Path

import pytest

SPIKE_ROOT = Path(__file__).resolve().parents[1]
LOCK = tomllib.loads((SPIKE_ROOT / "uv.lock").read_text(encoding="utf-8"))

DIRECT_PINS = {
    "litellm": "1.111.0",
    "langchain-core": "1.8.4",
    "langchain-litellm": "0.11.2",
    "langgraph": "1.2.24",
    "langgraph-checkpoint-postgres": "3.2.1",
    "psycopg": "3.3.9",
    "psycopg-binary": "3.3.9",
    "psycopg-pool": "3.3.3",
    "sqlalchemy": "2.1.9",
    "asyncpg": "0.32.0",
    "httpx": "0.29.0",
}

# Startup files that are expected in a venv. Anything else needs a human look.
KNOWN_PTH = re.compile(r"^(distutils-precedence|_virtualenv|__editable__\..+)\.pth$")

PERMISSIVE = {"MIT", "MIT-0", "BSD-2-Clause", "BSD-3-Clause", "BSD", "Apache-2.0", "ISC"}

# Not MIT/BSD/Apache: recorded for the M07 license review (REA-12 findings doc).
RECORDED_EXCEPTIONS = {
    "psycopg": "LGPL-3.0-only",
    "psycopg-binary": "LGPL-3.0-only",
    "psycopg-pool": "LGPL-3.0-only",
    "certifi": "MPL-2.0",
    "orjson": "MPL-2.0 AND (Apache-2.0 OR MIT)",
    "tqdm": "MPL-2.0 AND MIT",
    "aiohappyeyeballs": "PSF-2.0",
    "typing-extensions": "PSF-2.0",
    "greenlet": "MIT AND PSF-2.0",
    "regex": "Apache-2.0 AND CNRI-Python",
}

_ALIASES = {
    "apache 2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "mit license": "MIT",
    "the mit license (mit)": "MIT",
    "bsd license": "BSD",
    "python software foundation license": "PSF-2.0",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
}


def _name(dist: Distribution) -> str:
    return re.sub(r"[-_.]+", "-", dist.metadata["Name"]).lower()


def license_of(dist: Distribution) -> str:
    """SPDX expression if declared (PEP 639), else the License field, else classifiers."""
    meta = dist.metadata
    if expression := meta.get("License-Expression"):
        return str(expression)
    field = (meta.get("License") or "").strip()
    first_line = field.splitlines()[0].strip() if field else ""
    if first_line.lower() in _ALIASES:  # also covers a full license text (tiktoken)
        return _ALIASES[first_line.lower()]
    if field and "\n" not in field and len(field) <= 60 and field.lower() != "dual license":
        return field
    classifiers = [
        c.split(" :: ")[-1] for c in meta.get_all("Classifier") or [] if c.startswith("License ::")
    ]
    return " OR ".join(_ALIASES.get(c.lower(), c) for c in classifiers) or "UNKNOWN"


def is_permissive(expression: str) -> bool:
    """Evaluate an SPDX expression: AND binds tighter than OR, parentheses group.

    True if the licenses it requires can all be permissive ones. Operators match
    in any case. ``X WITH exception`` counts as ``X``: an exception only grants
    extra permissions. Raises ValueError if the expression cannot be parsed.
    """
    tokens = re.findall(r"\(|\)|[^\s()]+", expression)
    position = 0

    def peek() -> str | None:
        if position >= len(tokens):
            return None
        token = tokens[position]
        return token.upper() if token.upper() in {"AND", "OR", "WITH"} else token

    def take() -> str:
        nonlocal position
        if position >= len(tokens):
            raise ValueError(f"incomplete license expression: {expression!r}")
        position += 1
        return tokens[position - 1]

    def term() -> bool:
        if peek() == "(":
            take()
            value = either()
            if take() != ")":
                raise ValueError(f"unbalanced license expression: {expression!r}")
            return value
        license_id = take()
        if peek() == "WITH":
            take()
            take()  # the exception id
        return license_id in PERMISSIVE

    def both() -> bool:
        value = term()
        while peek() == "AND":
            take()
            value = term() and value  # evaluate the right side even if value is False
        return value

    def either() -> bool:
        value = both()
        while peek() == "OR":
            take()
            value = both() or value
        return value

    result = either()
    if peek() is not None:
        raise ValueError(f"unparsed license expression: {expression!r}")
    return result


def _site_dirs() -> list[Path]:
    dirs = {Path(sysconfig.get_paths()["purelib"]), Path(sysconfig.get_paths()["platlib"])}
    dirs.update(Path(p) for p in site.getsitepackages())
    return sorted(d for d in dirs if d.is_dir())


def test_runs_inside_the_spike_venv() -> None:
    assert Path(sys.prefix).resolve() == (SPIKE_ROOT / ".venv").resolve()


def test_no_unexpected_startup_hooks() -> None:
    found = {
        str(path.relative_to(d))
        for d in _site_dirs()
        for path in d.iterdir()
        if path.suffix == ".pth" or path.name in {"sitecustomize.py", "usercustomize.py"}
    }
    print(f"EVIDENCE startup hook files in site-packages: {sorted(found)}")
    unexpected = {name for name in found if not KNOWN_PTH.match(name)}
    assert unexpected == set()


@pytest.mark.parametrize(("package", "version"), sorted(DIRECT_PINS.items()))
def test_direct_pin_is_locked_with_hashes(package: str, version: str) -> None:
    entries = [p for p in LOCK["package"] if p["name"] == package]
    assert [p["version"] for p in entries] == [version]
    artifacts = [
        *entries[0].get("wheels", []),
        *([entries[0]["sdist"]] if "sdist" in entries[0] else []),
    ]
    assert artifacts, "no artifacts in the lock"
    assert all(a["hash"].startswith("sha256:") for a in artifacts)
    if package == "litellm":
        for artifact in artifacts:
            filename = artifact["url"].rsplit("/", 1)[-1]
            print(f"EVIDENCE litellm lock artifact: {filename} {artifact['hash']}")


# Releases younger than 7 days, each exempted for one exact version (AGENTS.md
# §8). A package cutoff admits every release up to its time, so this pins what
# it may admit. The reasons are in pyproject.toml and the findings doc.
YOUNG_RELEASE_EXEMPTIONS = {"httpx": "0.29.0", "litellm": "1.111.0"}


@pytest.mark.parametrize(("package", "version"), sorted(YOUNG_RELEASE_EXEMPTIONS.items()))
def test_exempted_package_is_locked_at_its_exempted_version(package: str, version: str) -> None:
    assert package in LOCK["options"]["exclude-newer-package"]
    assert [p["version"] for p in LOCK["package"] if p["name"] == package] == [version]


def test_every_exemption_is_recorded() -> None:
    assert set(LOCK["options"]["exclude-newer-package"]) == set(YOUNG_RELEASE_EXEMPTIONS)


def test_lock_enforces_the_seven_day_rule() -> None:
    assert LOCK["options"]["exclude-newer"] == "2026-11-21T00:00:00Z"
    # The only exemptions, each for one exact version (see pyproject.toml).
    assert LOCK["options"]["exclude-newer-package"] == {
        "httpx": "2026-11-27T00:00:00Z",
        "litellm": "2026-11-25T02:00:00Z",
    }


def test_installed_versions_match_the_lock() -> None:
    locked = {p["name"]: p["version"] for p in LOCK["package"]}
    installed = {_name(d): d.version for d in distributions()}
    mismatched = {
        name: (version, locked.get(name))
        for name, version in installed.items()
        if locked.get(name) != version
    }
    assert mismatched == {}


def test_licenses_are_permissive_or_recorded() -> None:
    licenses = {_name(d): license_of(d) for d in distributions()}
    for name in sorted(licenses):
        print(f"EVIDENCE license {name}: {licenses[name]}")

    def flagged_as(lic: str) -> str | None:
        try:
            return None if is_permissive(lic) else lic
        except ValueError:
            return f"UNPARSABLE: {lic}"  # reported like any other flagged license

    flagged = {name: f for name, lic in licenses.items() if (f := flagged_as(lic)) is not None}
    assert flagged == RECORDED_EXCEPTIONS


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("MIT", True),
        ("Apache-2.0 OR BSD-3-Clause", True),
        ("Apache-2.0 AND MIT", True),
        ("MPL-2.0 AND (Apache-2.0 OR MIT)", False),
        ("LGPL-3.0-only", False),
        ("MIT OR GPL-3.0-only", True),
        ("(MIT OR LGPL-3.0-only) AND BSD-3-Clause", True),
        ("Apache-2.0 AND CNRI-Python", False),
        ("Apache-2.0 WITH LLVM-exception", True),
        ("GPL-2.0-only WITH Classpath-exception-2.0", False),
        ("MIT or Apache-2.0", True),
        ("(MIT and BSD-3-Clause)", True),
        ("UNKNOWN", False),
    ],
)
def test_license_classifier(expression: str, expected: bool) -> None:
    assert is_permissive(expression) is expected


@pytest.mark.parametrize("bad", ["MIT AND", "(MIT", "MIT WITH", "MIT Apache-2.0"])
def test_license_classifier_rejects_malformed_expressions(bad: str) -> None:
    with pytest.raises(ValueError, match="license expression"):
        is_permissive(bad)
