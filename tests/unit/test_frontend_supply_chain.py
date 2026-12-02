"""Security pins in the frontend lockfile (AGENTS.md §8, REA-114).

npm has no 7-day cutoff setting here, so a younger release taken under the
security-fix rule is pinned with an exact ``overrides`` entry in
``frontend/package.json``, and these tests keep every locked copy on that version.
Other overrides (for example an approved version conflict) are not this file's
concern.

* cross-spawn 7.1.1 (released 2026-11-28, younger than 7 days on 2026-12-02):
  the oldest release that fixes GHSA-ghv9-86vm-4v8m (critical, fixed in 7.1.0)
  and GHSA-w3gc-668g-rf8f (high, published by the cross-spawn repository, fixed
  in 7.1.1; it affects 7.1.0). It is a dev-only dependency of ESLint. Recorded
  in the M02 Technical Decisions document.
"""

import json
from pathlib import Path
from typing import Any

import pytest

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
PACKAGE = json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))
LOCK = json.loads((FRONTEND / "package-lock.json").read_text(encoding="utf-8"))

# package -> exact version pinned under the security-fix rule.
SECURITY_PINS = {"cross-spawn": "7.1.1"}


def _locked(name: str) -> list[dict[str, Any]]:
    """Every copy of ``name`` in the lockfile, nested ones included."""
    suffix = f"node_modules/{name}"
    return [
        entry
        for path, entry in LOCK["packages"].items()
        if path == suffix or path.endswith("/" + suffix)
    ]


@pytest.mark.parametrize(("package", "version"), sorted(SECURITY_PINS.items()))
def test_security_pin_is_an_exact_override(package: str, version: str) -> None:
    assert PACKAGE.get("overrides", {}).get(package) == version


@pytest.mark.parametrize(("package", "version"), sorted(SECURITY_PINS.items()))
def test_every_locked_copy_is_the_pinned_version_with_a_hash(package: str, version: str) -> None:
    entries = _locked(package)
    assert entries, f"{package} is not in the lockfile"
    assert {entry["version"] for entry in entries} == {version}
    assert all(entry["integrity"].startswith("sha512-") for entry in entries)


@pytest.mark.parametrize("package", sorted(SECURITY_PINS))
def test_pinned_package_runs_no_install_script(package: str) -> None:
    """The npm counterpart of the ``.pth`` check: no lifecycle hook at install."""
    assert all(not entry.get("hasInstallScript") for entry in _locked(package))
