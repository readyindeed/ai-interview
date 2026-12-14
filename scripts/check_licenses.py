"""License allowlist gate for the Python runtime dependencies (REA-102, M07 D11).

    python scripts/check_licenses.py <pip-licenses.json> [--notes <third-party-licenses.md>]

Reads the JSON of ``pip-licenses --from=mixed --format=json`` (run by
``scripts/audit.sh`` on a runtime-only environment). Exits 1 if a package has a
license outside the allowlist and no recorded exception, or if the report is empty.

How a ``License`` value is read:

* ``pip-licenses`` joins the statements it found (license expression, classifiers,
  free text) with ``"; "``. Each statement describes the same package, so every
  **precise** statement must be allowlisted, and there must be at least one.
* A precise statement is an SPDX expression (``AND``, ``OR``, parentheses; an
  ``OR`` needs one allowlisted choice), a classifier that names exactly one license
  (``MIT License``, ``Apache License, Version 2.0``, ...), or license text whose
  first line names one.
* A **generic** trove classifier (``BSD License``, ``Apache Software License``,
  ``Python Software Foundation License``, ``Dual License``) does not say which
  version or variant applies: ``BSD License`` also covers BSD-4-Clause. It is
  ignored beside a precise statement and is never enough on its own.
* A package whose statements are all generic passes only through a **license
  normalization**: a row of ``third-party-licenses.md`` that records the exact
  package, version and ``pip-licenses`` value, and the license a human verified in
  the locked artifact or the upstream source. The verified license must itself be
  allowlisted. A new version, or changed metadata, needs a new verification.
* A license outside the allowlist passes only if ``third-party-licenses.md`` has a
  PyPI row marked **Exception** for exactly that package, version and license.
  ``tests/unit/test_license_notes.py`` checks that each such row has its entry in
  ``license-exceptions.md``. A version bump therefore needs a new review.

Standard library only: CI runs it with uv's Python before anything else is needed.
"""

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_NOTES = ROOT / "docs" / "development" / "third-party-licenses.md"

# M07 Technical Decisions D11.
ALLOWLIST = frozenset(
    {"MIT", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC", "PSF-2.0", "MPL-2.0"}
)

# Classifier names and spellings that name exactly one license.
ALIASES = {
    "mit license": "MIT",
    "the mit license (mit)": "MIT",
    "the mit license": "MIT",
    "apache 2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "isc license (iscl)": "ISC",
    "isc license": "ISC",
}
# Trove classifiers without a version or variant: they never prove an allowlisted
# license by themselves (``BSD License`` includes BSD-4-Clause).
GENERIC = frozenset(
    {
        "bsd license",
        "apache software license",
        "python software foundation license",
        "dual license",
    }
)

_TOKEN = re.compile(r"\(|\)|[^\s()]+")


class _ParseError(ValueError):
    pass


def _spdx_allowed(expression: str) -> bool:
    """Whether an SPDX expression can be satisfied with allowlisted licenses only."""
    tokens: list[str] = _TOKEN.findall(expression)
    if not tokens:
        raise _ParseError(expression)
    position = 0

    def peek() -> str | None:
        return tokens[position] if position < len(tokens) else None

    def take() -> str:
        nonlocal position
        if position >= len(tokens):
            raise _ParseError(expression)
        position += 1
        return tokens[position - 1]

    def atom() -> bool:
        token = take()
        if token == "(":  # noqa: S105
            value = either()
            if take() != ")":
                raise _ParseError(expression)
            return value
        if token in {")", "AND", "OR", "WITH"}:
            raise _ParseError(expression)
        if peek() == "WITH":
            # A license exception changes the terms: not on the allowlist as such.
            take()
            take()
            return False
        return token in ALLOWLIST

    def both() -> bool:
        value = atom()
        while peek() == "AND":
            take()
            value = atom() and value
        return value

    def either() -> bool:
        value = both()
        while peek() == "OR":
            take()
            value = both() or value
        return value

    result = either()
    if position != len(tokens):
        raise _ParseError(expression)
    return result


def _statement_allowed(statement: str) -> bool | None:
    """True or False for a precise statement; None for a generic one."""
    first_line = statement.strip().splitlines()[0].strip() if statement.strip() else ""
    key = first_line.lower()
    if key in GENERIC:
        return None
    if key in ALIASES:
        return True
    try:
        return _spdx_allowed(first_line)
    except _ParseError:
        return False


def is_allowed(license_text: str) -> bool:
    """Whether a package's precise license statements are all on the allowlist."""
    verdicts = [_statement_allowed(part) for part in license_text.split("; ")]
    real = [verdict for verdict in verdicts if verdict is not None]
    return bool(real) and all(real)


_ROW = re.compile(
    r"^\|\s*`(?P<name>[^`]+)`\s*\|\s*PyPI\s*\|\s*(?P<version>[^|\s]+)\s*\|"
    r"\s*(?P<license>[^|]*[^|\s])\s*\|(?P<rest>.*)$"
)


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _version(version: str) -> str:
    """PEP 440 spelling of a version: ``pip-licenses`` prints ``2.9.0post0``."""
    return re.sub(r"[-_.]?(post|dev|rc|a|b)(\d)", r".\1\2", version.lower()).replace("..", ".")


_NORMALIZATION_ROW = re.compile(
    r"^\|\s*`(?P<name>[^`]+)`\s*\|\s*(?P<version>[^|`\s]+)\s*\|\s*`(?P<metadata>[^`]+)`\s*\|"
    r"\s*(?P<license>[^|]*[^|\s])\s*\|"
)
_NORMALIZATIONS_HEADING = "## License normalizations"


def recorded_normalizations(notes: str) -> dict[tuple[str, str, str], str]:
    """(name, version, pip-licenses value) -> verified SPDX license, from the rows
    of the ``## License normalizations`` section."""
    found: dict[tuple[str, str, str], str] = {}
    in_section = False
    for line in notes.splitlines():
        if line.startswith("## "):
            in_section = line.strip() == _NORMALIZATIONS_HEADING
            continue
        match = _NORMALIZATION_ROW.match(line) if in_section else None
        if match:
            key = (_normalize(match["name"]), _version(match["version"]), match["metadata"])
            found[key] = match["license"].strip("`")
    return found


def recorded_exceptions(notes: str) -> set[tuple[str, str, str]]:
    """(name, version, license) of the PyPI rows marked **Exception**."""
    found = set()
    for line in notes.splitlines():
        match = _ROW.match(line)
        if match and "**Exception**" in match["rest"]:
            found.add((_normalize(match["name"]), _version(match["version"]), match["license"]))
    return found


def violations(
    packages: Sequence[dict[str, str]],
    exceptions: set[tuple[str, str, str]],
    normalizations: dict[tuple[str, str, str], str] | None = None,
) -> list[str]:
    """``"<name> <version>: <license>"`` for each package that fails the gate."""
    failed = []
    for package in packages:
        name, version = _normalize(package["Name"]), _version(package["Version"])
        license_text = package["License"]
        if is_allowed(license_text):
            continue
        verified = (normalizations or {}).get((name, version, license_text))
        if verified is not None and is_allowed(verified):
            continue
        if (name, version, license_text) in exceptions:
            continue
        failed.append(f"{name} {package['Version']}: {license_text}")
    return failed


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", type=Path, help="pip-licenses --format=json output")
    parser.add_argument("--notes", type=Path, default=DEFAULT_NOTES)
    args = parser.parse_args(argv)

    packages = json.loads(args.report.read_text(encoding="utf-8"))
    if not packages:
        print("check_licenses: the report lists no packages", file=sys.stderr)
        return 1
    notes = args.notes.read_text(encoding="utf-8")
    failed = violations(packages, recorded_exceptions(notes), recorded_normalizations(notes))
    if failed:
        print(
            "check_licenses: licenses not proven allowlisted (generic classifiers need a"
            " recorded normalization) and without a recorded exception"
            " (docs/development/third-party-licenses.md, license-exceptions.md):",
            file=sys.stderr,
        )
        for line in failed:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(
        f"check_licenses: {len(packages)} packages, all allowlisted,"
        " normalized or recorded exceptions"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
