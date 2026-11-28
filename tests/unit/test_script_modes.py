"""Script file modes in git (REA-14).

The README and AGENTS.md run the scripts directly (``scripts/ci-local.sh``), so
on Linux and macOS a fresh clone needs them executable. On Windows git cannot
see the executable bit (``core.fileMode=false``): a new script is added as
``100644`` unless it is added with ``git add --chmod=+x``. These tests read the
modes from the index, so a script committed without the bit fails CI.

* ``scripts/*.sh`` are entry points: ``100755`` with a bash shebang.
* ``scripts/lib/*.sh`` are sourced helpers, never run on their own: ``100644``.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SHEBANG = "#!/usr/bin/env bash"

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or not (REPO_ROOT / ".git").exists(),
    reason="needs a git checkout",
)


def _git(*arguments: str) -> str:
    result = subprocess.run(  # noqa: S603  # fixed arguments, test only
        ["git", *arguments],  # noqa: S607  # git from PATH
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return result.stdout


def _index_modes() -> dict[str, str]:
    """``path -> mode`` for every tracked shell script below ``scripts/``."""
    modes: dict[str, str] = {}
    for entry in _git("ls-files", "-s", "-z", "--", "scripts").split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        if path.endswith(".sh"):
            modes[path] = meta.split()[0]
    return modes


def _is_entry_point(path: str) -> bool:
    return path.count("/") == 1  # scripts/<name>.sh, not scripts/lib/<name>.sh


def test_entry_point_scripts_are_executable() -> None:
    entry_points = {path: mode for path, mode in _index_modes().items() if _is_entry_point(path)}
    assert "scripts/test-db.sh" in entry_points
    not_executable = sorted(path for path, mode in entry_points.items() if mode != "100755")
    assert not_executable == [], (
        "add them with `git add --chmod=+x <script>` (Windows cannot set the bit itself)"
    )


def test_entry_point_scripts_start_with_a_bash_shebang() -> None:
    for path in _index_modes():
        if _is_entry_point(path):
            first_line = (REPO_ROOT / path).read_text(encoding="utf-8").partition("\n")[0]
            assert first_line == SHEBANG, path


def test_sourced_helpers_are_not_executable() -> None:
    helpers = {path: mode for path, mode in _index_modes().items() if not _is_entry_point(path)}
    executable = sorted(path for path, mode in helpers.items() if mode != "100644")
    assert executable == [], "scripts/lib/ holds sourced helpers; keep them 100644"
