"""Line endings are LF in every checkout (REA-106).

On Windows with ``core.autocrlf=true``, git otherwise writes CRLF into the
working copy, and bash scripts and Prettier fail. ``.gitattributes`` pins LF.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or not (REPO_ROOT / ".git").exists(),
    reason="needs a git checkout",
)


def _git(*arguments: str, input_text: str | None = None) -> str:
    result = subprocess.run(  # noqa: S603  # fixed arguments, test only
        ["git", *arguments],  # noqa: S607  # git from PATH
        cwd=REPO_ROOT,
        capture_output=True,
        input=input_text,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    )
    return result.stdout


def _tracked_files() -> list[str]:
    return [name for name in _git("ls-files", "-z").split("\0") if name]


def test_every_tracked_text_file_checks_out_with_lf() -> None:
    files = _tracked_files()
    assert "scripts/test-db.sh" in files
    # Keep filenames off the command line: the full list exceeds Windows' limit.
    # NUL-delimited stdin also preserves spaces and non-ASCII names.
    output = _git("check-attr", "-z", "--stdin", "eol", "text", input_text="\0".join(files) + "\0")
    fields = output.split("\0")
    attributes: dict[str, dict[str, str]] = {}
    for path, name, value in zip(fields[0::3], fields[1::3], fields[2::3], strict=False):
        attributes.setdefault(path, {})[name] = value
    not_lf = [
        path
        for path, values in attributes.items()
        if values.get("text") != "unset" and values.get("eol") != "lf"
    ]
    assert not_lf == []


def test_shell_scripts_are_always_lf() -> None:
    scripts = [name for name in _tracked_files() if name.endswith(".sh")]
    assert scripts
    output = _git("check-attr", "eol", "--", *scripts)
    assert all(line.endswith(": eol: lf") for line in output.splitlines()), output


def test_the_index_holds_no_crlf() -> None:
    """``git add --renormalize`` has been applied: nothing is stored with CRLF."""
    lines = _git("ls-files", "--eol").splitlines()
    crlf = [line for line in lines if line.split()[0] in {"i/crlf", "i/mixed"}]
    assert crlf == []
