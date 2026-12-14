"""The license notes (REA-134; M07 D11, M06 A17) match the lock files and the
packages' own license data.

``docs/development/third-party-licenses.md`` lists packages with their locked
version and license. This test reads that table and checks each row against:

* npm: ``frontend/package-lock.json`` (version, ``license``; a runtime package,
  not dev-only). ``node_modules`` is not needed, so it runs in the backend job;
  the LICENSE files were checked by hand and are named in the table.
* PyPI: ``uv.lock`` (version) and the installed distribution's metadata
  (``License-Expression``).

A license outside the D11 allowlist must have an entry in
``docs/development/license-exceptions.md``.
"""

import json
import re
import sys
import tomllib
from importlib.metadata import metadata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NOTES = ROOT / "docs" / "development" / "third-party-licenses.md"
EXCEPTIONS = ROOT / "docs" / "development" / "license-exceptions.md"

# M07 D11.
ALLOWLIST = {"MIT", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC", "PSF-2.0", "MPL-2.0"}

# The packages REA-134 asks for: the M04 canvas packages and the M06 checkpointer.
REQUIRED = {
    ("npm", name)
    for name in (
        "@xyflow/react",
        "@xyflow/system",
        "zustand",
        "classcat",
        "react-compiler-runtime",
        "d3-color",
        "d3-dispatch",
        "d3-drag",
        "d3-ease",
        "d3-interpolate",
        "d3-selection",
        "d3-timer",
        "d3-transition",
        "d3-zoom",
    )
} | {
    ("PyPI", name)
    for name in (
        "psycopg",
        "psycopg-binary",
        "psycopg-pool",
        "langgraph-checkpoint-postgres",
        # REA-99: the audit's exception and the package M06 A27 left out.
        "regex",
        "tzdata",
    )
}

# Locked for one platform only (a uv.lock marker): elsewhere it is not installed, so
# only the locked version is checked. Its license was read from PyPI's metadata.
PLATFORM_ONLY = {"tzdata": "win32"}

_ROW = re.compile(
    r"^\|\s*`(?P<name>[^`]+)`\s*\|\s*(?P<eco>npm|PyPI)\s*\|\s*(?P<version>[^|\s]+)\s*\|"
    r"\s*(?P<license>[^|]*[^|\s])\s*\|"
)


def rows() -> list[dict[str, str]]:
    found = [
        m.groupdict()
        for line in NOTES.read_text(encoding="utf-8").splitlines()
        if (m := _ROW.match(line))
    ]
    assert found, "no package rows found"
    return found


def listed(eco: str) -> list[dict[str, str]]:
    """The rows of one ecosystem, for parametrize. A missing file gives none here;
    ``test_every_required_package_is_listed_once`` then fails on it."""
    return [r for r in rows() if r["eco"] == eco] if NOTES.exists() else []


def npm_lock() -> dict[str, dict[str, object]]:
    lock = json.loads((ROOT / "frontend" / "package-lock.json").read_text(encoding="utf-8"))
    packages: dict[str, dict[str, object]] = lock["packages"]
    return packages


def uv_versions() -> dict[str, str]:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    return {p["name"]: p["version"] for p in lock["package"]}


def test_every_required_package_is_listed_once() -> None:
    names = [(r["eco"], r["name"]) for r in rows()]
    assert len(names) == len(set(names)), "a package is listed twice"
    assert set(names) >= REQUIRED, f"missing: {sorted(REQUIRED - set(names))}"


@pytest.mark.parametrize("row", listed("npm"), ids=lambda r: r["name"])
def test_an_npm_row_matches_the_lock(row: dict[str, str]) -> None:
    entry = npm_lock().get(f"node_modules/{row['name']}")
    assert entry is not None, "not in frontend/package-lock.json"
    assert (row["version"], row["license"]) == (entry["version"], entry["license"])
    assert not entry.get("dev"), "a dev-only package: not shipped"


@pytest.mark.parametrize("row", listed("PyPI"), ids=lambda r: r["name"])
def test_a_python_row_matches_the_lock_and_the_installed_metadata(row: dict[str, str]) -> None:
    assert row["version"] == uv_versions().get(row["name"]), "version differs from uv.lock"
    platform = PLATFORM_ONLY.get(row["name"])
    if platform is not None and sys.platform != platform:
        return  # not installed here; the version check above still holds
    installed = metadata(row["name"])
    assert installed["Version"] == row["version"]
    assert (installed.get("License-Expression") or installed.get("License")) == row["license"]


def test_every_license_outside_the_allowlist_has_an_exception() -> None:
    text = EXCEPTIONS.read_text(encoding="utf-8")
    outside = sorted({r["name"] for r in rows() if r["license"] not in ALLOWLIST})
    assert outside, "the psycopg packages are LGPL-3.0-only: the check found none"
    missing = [name for name in outside if f"`{name}`" not in text]
    assert missing == []


# --- Bundled components of tokenizers 0.23.3 (REA-102) ------------------------------
#
# The wheel statically links Rust crates and lists them in a CycloneDX SBOM in its
# dist-info. pip-licenses cannot see them. Two have terms outside the allowlist; the
# exception (license-exceptions.md section 3) covers exactly those two, at these
# versions, inside the locked tokenizers 0.23.3 wheel, and nothing else.

TOKENIZERS_VERSION = "0.23.3"
TOKENIZERS_EXCEPTED = {
    ("target-lexicon", "0.13.5", "Apache-2.0 WITH LLVM-exception"),
    ("unicode-ident", "1.0.24", "(MIT OR Apache-2.0) AND Unicode-3.0"),
}
_COMPONENT_ROW = re.compile(
    r"^\|\s*`(?P<name>[^`]+)`\s*\|\s*(?P<version>[^|\s]+)\s*\|\s*`(?P<expression>[^`]+)`\s*\|"
)


def _tokenizers_exception_section() -> str:
    text = EXCEPTIONS.read_text(encoding="utf-8")
    match = re.search(r"^## 3\. tokenizers .*?(?=^## |\Z)", text, re.M | re.S)
    assert match, "license-exceptions.md has no section 3 for tokenizers"
    return match.group(0)


def _tokenizers_sbom_components() -> list[tuple[str, str, str]]:
    from importlib.metadata import distribution

    dist = distribution("tokenizers")
    sboms = [f for f in dist.files or [] if "/sboms/" in f.as_posix() and f.suffix == ".json"]
    assert sboms, "the installed tokenizers wheel has no SBOM: the exception cannot be checked"
    found = []
    for sbom in sboms:
        data = json.loads(Path(str(dist.locate_file(sbom))).read_text(encoding="utf-8"))
        for component in data.get("components", []):
            for entry in component.get("licenses") or []:
                expression = entry.get("expression") or (entry.get("license") or {}).get("id")
                if expression:
                    found.append((component["name"], component["version"], expression))
    return found


def test_the_tokenizers_exception_is_bound_to_the_locked_version() -> None:
    """A bump of tokenizers must fail here: the exception does not carry forward."""
    assert uv_versions()["tokenizers"] == TOKENIZERS_VERSION, (
        "tokenizers changed in uv.lock: re-review its bundled components and "
        "license-exceptions.md section 3 before accepting the new version"
    )
    section = _tokenizers_exception_section()
    assert f"`tokenizers` {TOKENIZERS_VERSION}" in section
    recorded = {
        (m["name"], m["version"], m["expression"])
        for line in section.splitlines()
        if (m := _COMPONENT_ROW.match(line))
    }
    assert recorded == TOKENIZERS_EXCEPTED


def test_the_installed_tokenizers_sbom_has_no_other_component_outside_the_allowlist() -> None:
    from tests.unit.test_check_licenses import _load

    check = _load()
    assert metadata("tokenizers")["Version"] == TOKENIZERS_VERSION
    components = _tokenizers_sbom_components()
    assert len(components) > 100, "the SBOM lists the bundled crates"
    outside = {c for c in components if not check.is_allowed(c[2])}
    assert outside == TOKENIZERS_EXCEPTED
