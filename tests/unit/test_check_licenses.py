"""The license gate of the ``audit`` CI job (REA-102, M07 D11).

``scripts/check_licenses.py`` reads ``pip-licenses --from=mixed --format=json`` for
the runtime dependency tree and fails on any license not proven to be on the D11
allowlist, unless ``docs/development/third-party-licenses.md`` records that exact
package, version and license as an exception. A generic trove classifier (``BSD
License`` also covers BSD-4-Clause) proves nothing by itself: such a package needs a
recorded, verified normalization for its exact version and metadata.
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_licenses.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_licenses", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_licenses"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def cl() -> ModuleType:
    return _load()


@pytest.mark.parametrize(
    "license_text",
    [
        "MIT",
        "BSD-3-Clause",
        "MIT; MIT License",
        "Apache 2.0; Apache Software License",
        "Apache License, Version 2.0; Apache Software License",
        "PSF-2.0; Python Software Foundation License",
        "MPL-2.0; Mozilla Public License 2.0 (MPL 2.0)",
        "ISC License (ISCL)",
        # A generic classifier beside a precise statement is ignored.
        "Apache Software License; MIT License",
        "Apache Software License; Apache-2.0",
        "PSF-2.0; Python Software Foundation License",
        "Apache-2.0 AND MIT",
        "MPL-2.0 AND (Apache-2.0 OR MIT)",
        "Apache-2.0 OR BSD-2-Clause",
        "Apache Software License; MIT License; MIT OR Apache-2.0",
        "MIT License\n\nCopyright (c) 2022 Someone\n\nPermission is hereby granted, free of charge",
        "MIT License; The MIT License (MIT)\n\nCopyright (c) 2014 Someone\n\nPermission is hereby",
    ],
)
def test_allowlisted_licenses_pass(cl: ModuleType, license_text: str) -> None:
    assert cl.is_allowed(license_text)


@pytest.mark.parametrize(
    "license_text",
    [
        "LGPL-3.0-only",
        "GPL-3.0-or-later",
        "Apache-2.0 AND CNRI-Python",
        "MIT AND GPL-2.0-only",
        # One statement allowlisted, another not: the package says both.
        "MIT; GNU General Public License v3 (GPLv3)",
        "UNKNOWN",
        "",
        "Dual License",
        # Generic classifiers only: no version, no variant (BSD-4-Clause is "BSD License").
        "BSD License",
        "Apache Software License",
        "Python Software Foundation License",
        "Apache Software License; BSD License; Dual License",
        # A generic classifier does not rescue a precise statement off the list.
        "BSD License; BSD-4-Clause",
        "Apache-2.0 WITH LLVM-exception",
        "(MIT",
    ],
)
def test_other_licenses_fail(cl: ModuleType, license_text: str) -> None:
    assert not cl.is_allowed(license_text)


def test_an_or_needs_only_one_allowlisted_choice(cl: ModuleType) -> None:
    assert cl.is_allowed("GPL-3.0-only OR MIT")
    assert not cl.is_allowed("GPL-3.0-only OR LGPL-3.0-only")


NOTES = (
    """
## Backend (PyPI)

| Package | Registry | Version | License | Checked against | Note |
|---|---|---|---|---|---|
| `psycopg` | PyPI | 3.3.9 | LGPL-3.0-only | metadata | **Exception**, see x |
| `regex` | PyPI | 2026.11.19 | Apache-2.0 AND CNRI-Python | metadata | **Exception**, see x |
| `zustand` | npm | 5.1.0 | LGPL-3.0-only | `package.json` | **Exception**, npm row |
| `tzdata` | PyPI | 2026.6 | Apache-2.0 | metadata | |

## License normalizations

| Package | Version | `pip-licenses` value | Verified license | Verified against |
|---|---|---|---|---|
| `Jinja2` | 3.1.6 | `BSD License` | BSD-3-Clause | `LICENSE.txt` in the wheel |
"""
    + "| `python-dateutil` | 2.9.0.post0 | `Apache Software License; BSD License; Dual License`"
    + " | Apache-2.0 AND BSD-3-Clause | `LICENSE` |\n"
    + """| `oddball` | 1.0 | `BSD License` | BSD-4-Clause | a wrong row: not allowlisted |
"""
)


def test_exceptions_are_the_pypi_rows_marked_exception(cl: ModuleType) -> None:
    assert cl.recorded_exceptions(NOTES) == {
        ("psycopg", "3.3.9", "LGPL-3.0-only"),
        ("regex", "2026.11.19", "Apache-2.0 AND CNRI-Python"),
    }


def _entry(name: str, version: str, license_text: str) -> dict[str, str]:
    return {"Name": name, "Version": version, "License": license_text}


def test_check_reports_only_unrecorded_licenses(cl: ModuleType) -> None:
    exceptions = cl.recorded_exceptions(NOTES)
    packages = [
        _entry("Psycopg", "3.3.9", "LGPL-3.0-only"),  # names compare normalized
        _entry("regex", "2026.11.19", "Apache-2.0 AND CNRI-Python"),
        _entry("fastapi", "1.0.0", "MIT"),
        # A recorded exception covers one version and one license only.
        _entry("psycopg", "3.4.0", "LGPL-3.0-only"),
        _entry("regex", "2026.11.19", "GPL-3.0-only"),
        _entry("left-pad", "1.0", "UNKNOWN"),
    ]
    assert cl.violations(packages, exceptions) == [
        "psycopg 3.4.0: LGPL-3.0-only",
        "regex 2026.11.19: GPL-3.0-only",
        "left-pad 1.0: UNKNOWN",
    ]


def test_main_passes_and_fails_by_exit_code(
    cl: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    notes = tmp_path / "notes.md"
    notes.write_text(NOTES, encoding="utf-8")
    report = tmp_path / "licenses.json"

    report.write_text(json.dumps([_entry("psycopg", "3.3.9", "LGPL-3.0-only")]), encoding="utf-8")
    assert cl.main([str(report), "--notes", str(notes)]) == 0
    assert "1 packages" in capsys.readouterr().out

    report.write_text(json.dumps([_entry("evil", "1.0", "GPL-3.0-only")]), encoding="utf-8")
    assert cl.main([str(report), "--notes", str(notes)]) == 1
    assert "evil 1.0: GPL-3.0-only" in capsys.readouterr().err

    # An empty report proves nothing: pip-licenses looked at the wrong environment.
    report.write_text("[]", encoding="utf-8")
    assert cl.main([str(report), "--notes", str(notes)]) == 1


def test_the_real_notes_record_the_current_exceptions(cl: ModuleType) -> None:
    text = (ROOT / "docs" / "development" / "third-party-licenses.md").read_text(encoding="utf-8")
    names = {name for name, _, _ in cl.recorded_exceptions(text)}
    assert names == {"psycopg", "psycopg-binary", "psycopg-pool", "regex"}


def test_normalizations_are_read_from_their_section_only(cl: ModuleType) -> None:
    assert cl.recorded_normalizations(NOTES) == {
        ("jinja2", "3.1.6", "BSD License"): "BSD-3-Clause",
        (
            "python-dateutil",
            "2.9.0.post0",
            "Apache Software License; BSD License; Dual License",
        ): "Apache-2.0 AND BSD-3-Clause",
        ("oddball", "1.0", "BSD License"): "BSD-4-Clause",
    }


def test_an_unverified_generic_only_bsd_entry_is_rejected(cl: ModuleType) -> None:
    """Regression (REA-102 review): "BSD License" alone must not pass as BSD-3-Clause.
    It could be a BSD-4-Clause package; only a verified normalization lets it in."""
    exceptions = cl.recorded_exceptions(NOTES)
    normalizations = cl.recorded_normalizations(NOTES)
    packages = [
        _entry("some-bsd-package", "1.0", "BSD License"),
        # Verified for 3.1.6 only: another version needs its own verification.
        _entry("Jinja2", "3.1.7", "BSD License"),
        # Same version, other metadata: the recorded verification no longer applies.
        _entry("Jinja2", "3.1.6", "BSD License; Dual License"),
        # A normalization to a license off the allowlist does not help.
        _entry("oddball", "1.0", "BSD License"),
    ]
    assert cl.violations(packages, exceptions, normalizations) == [
        "some-bsd-package 1.0: BSD License",
        "jinja2 3.1.7: BSD License",
        "jinja2 3.1.6: BSD License; Dual License",
        "oddball 1.0: BSD License",
    ]


def test_a_verified_normalization_passes_its_exact_package_version_and_metadata(
    cl: ModuleType,
) -> None:
    normalizations = cl.recorded_normalizations(NOTES)
    packages = [
        _entry("jinja2", "3.1.6", "BSD License"),
        # pip-licenses prints this version without the dot before "post".
        _entry(
            "python-dateutil", "2.9.0post0", "Apache Software License; BSD License; Dual License"
        ),
    ]
    assert cl.violations(packages, set(), normalizations) == []


def test_the_real_notes_normalize_the_locked_generic_only_packages(cl: ModuleType) -> None:
    text = (ROOT / "docs" / "development" / "third-party-licenses.md").read_text(encoding="utf-8")
    normalizations = cl.recorded_normalizations(text)
    assert {name for name, _, _ in normalizations} == {
        "jinja2",
        "fastuuid",
        "python-dateutil",
        "tokenizers",
    }
    for verified in normalizations.values():
        assert cl.is_allowed(verified), verified
