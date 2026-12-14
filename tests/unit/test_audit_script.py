"""The release audit entry point, ``scripts/audit.sh`` (REA-102, M07 D11).

It runs the M07-T08 (REA-99) audit commands with pinned temporary tools on the
runtime dependency tree. These checks read the script; the commands themselves
need the network (advisory databases, tool downloads) and run in the ``audit``
CI job and by hand.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.unit.test_smoke_stack import _bash

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "audit.sh"
NOTES = ROOT / "docs" / "development" / "third-party-licenses.md"

# M06 A19: the four orjson 3.13.0 advisories, accepted without a fix (REA-99).
ACCEPTED = {"PYSEC-2026-4403", "PYSEC-2026-4404", "PYSEC-2026-4405", "PYSEC-2026-4406"}


@pytest.fixture(scope="module")
def script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _commands(script: str) -> list[str]:
    """Non-comment lines, with backslash continuations joined."""
    joined = re.sub(r"\\\n\s*", " ", script)
    return [line.strip() for line in joined.splitlines() if not line.lstrip().startswith("#")]


def test_tools_are_pinned_to_exact_versions(script: str) -> None:
    code = "\n".join(_commands(script))
    assert re.search(r"uvx pip-audit==\d+\.\d+\.\d+ ", code)
    assert re.search(r"uvx pip-licenses==\d+\.\d+\.\d+ ", code)
    assert "npx --yes license-checker-rseidelsohn@5.0.1 " in code
    # Every uvx/npx call names its version.
    for tool in re.findall(r"\b(?:uvx|npx(?: --yes)?) (\S+)", code):
        assert re.search(r"(==|@)\d", tool), tool


def test_the_python_audit_covers_the_runtime_tree_only(script: str) -> None:
    code = "\n".join(_commands(script))
    export = next(line for line in _commands(script) if line.startswith("uv export"))
    for flag in ("--locked", "--no-dev", "--no-emit-project", "--no-hashes"):
        assert flag in export
    # The license list comes from a runtime-only environment, not the dev .venv.
    assert "uv sync --locked --no-dev" in code
    assert "UV_PROJECT_ENVIRONMENT" in code


def test_only_the_recorded_advisories_are_ignored(script: str) -> None:
    ignored = set(re.findall(r"--ignore-vuln\s+(\S+)", "\n".join(_commands(script))))
    assert ignored == ACCEPTED
    notes = NOTES.read_text(encoding="utf-8")
    for advisory in ACCEPTED:
        assert advisory in notes, f"{advisory} is ignored but not recorded in {NOTES.name}"


def test_the_npm_checks_are_production_only(script: str) -> None:
    code = "\n".join(_commands(script))
    assert "npm audit --omit=dev --audit-level=high" in code
    assert "--production --excludePrivatePackages" in code
    assert '--onlyAllow "MIT;BSD-2-Clause;BSD-3-Clause;Apache-2.0;ISC;PSF-2.0;MPL-2.0"' in code


def test_the_licenses_go_through_the_allowlist_check(script: str) -> None:
    code = "\n".join(_commands(script))
    assert "--from=mixed --format=json" in code
    assert "scripts/check_licenses.py" in code


def test_the_script_stops_on_the_first_failure(script: str) -> None:
    assert "set -euo pipefail" in script


# --- The orjson acceptance is bound to the reviewed version (M06 A19) -------------
#
# The real script runs against fake uv, uvx, npm and npx placed first on PATH, so the
# arguments it gives pip-audit can be checked without a network.

FAKE_UV = r"""#!/usr/bin/env bash
set -u
case "$1" in
  export)
    while [ $# -gt 0 ]; do
      [ "$1" = --output-file ] && printf '%s' "$FAKE_REQUIREMENTS" > "$2"
      shift
    done ;;
  sync)
    venv_python="$UV_PROJECT_ENVIRONMENT/bin/python"
    mkdir -p "$UV_PROJECT_ENVIRONMENT/bin"; printf '#!/bin/sh\n' > "$venv_python"
    chmod +x "$venv_python" ;;
  run) ;;
  *) echo "fake uv: unexpected $1" >&2; exit 90 ;;
esac
"""

FAKE_UVX = r"""#!/usr/bin/env bash
set -u
echo "$*" >> "$FAKE_DIR/uvx_calls"
"""

FAKE_NOOP = "#!/usr/bin/env bash\nexit 0\n"


def run_audit(tmp_path: Path, requirements: str) -> tuple[subprocess.CompletedProcess[str], str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("uv", FAKE_UV), ("uvx", FAKE_UVX), ("npm", FAKE_NOOP), ("npx", FAKE_NOOP)):
        fake = bin_dir / name
        fake.write_text(text, encoding="utf-8", newline="\n")
        fake.chmod(0o755)
    env = {
        **os.environ,
        "FAKE_BIN": str(bin_dir),
        "FAKE_DIR": tmp_path.as_posix(),
        "FAKE_REQUIREMENTS": requirements,
    }
    prepend_fakes = (
        'bin="$FAKE_BIN"; command -v cygpath >/dev/null && bin="$(cygpath -u "$bin")"; '
        'PATH="$bin:$PATH" exec bash "$0"'
    )
    result = subprocess.run(  # noqa: S603  # fixed arguments, test-only
        [_bash(), "-c", prepend_fakes, str(SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls = (tmp_path / "uvx_calls").read_text(encoding="utf-8") if result.returncode == 0 else ""
    pip_audit = next((line for line in calls.splitlines() if "pip-audit" in line), "")
    return result, pip_audit


@pytest.mark.parametrize(
    "requirements",
    [
        pytest.param("anyio==4.0.0\norjson==3.13.0\nzipp==3.0.0\n", id="plain"),
        pytest.param("orjson==3.13.0 ; sys_platform == 'linux'\n", id="with-marker"),
    ],
)
def test_the_orjson_advisories_are_ignored_only_for_the_reviewed_version(
    tmp_path: Path, requirements: str
) -> None:
    result, pip_audit = run_audit(tmp_path, requirements)
    assert result.returncode == 0, result.stdout + result.stderr
    assert set(re.findall(r"--ignore-vuln (\S+)", pip_audit)) == ACCEPTED


@pytest.mark.parametrize(
    "requirements",
    [
        pytest.param("orjson==3.14.0\n", id="newer"),
        pytest.param("orjson==3.13.1\n", id="patch"),
        pytest.param("orjson==3.13.0.post1\n", id="post-release"),
        pytest.param("anyio==4.0.0\n", id="absent"),
    ],
)
def test_another_orjson_version_is_audited_without_the_acceptance(
    tmp_path: Path, requirements: str
) -> None:
    """A lock change must be evaluated afresh: the 3.13.0 acceptance is not carried."""
    result, pip_audit = run_audit(tmp_path, requirements)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "pip-audit==" in pip_audit
    assert "--ignore-vuln" not in pip_audit
    assert "M06 A19 acceptance does not apply" in result.stdout
