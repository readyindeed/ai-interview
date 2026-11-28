"""``scripts/check-migrations.sh`` must fail whenever a step or a query fails.

The real script runs against a fake ``uv`` placed first on ``PATH``. The fake
answers ``uv run alembic ...`` from a small state file, and can be told to fail
one specific call, so every check of the script is exercised without a
database or network.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "check-migrations.sh"
HEAD = "0001_baseline"

# State: the current revision ("" = base) in $FAKE_STATE, and a call counter
# per subcommand. FAKE_FAIL="<subcommand>:<n>" makes the n-th call of that
# subcommand print nothing and exit 7. FAKE_STUCK_DOWNGRADE=1 makes
# "downgrade base" succeed without changing the revision.
FAKE_UV = f"""#!/usr/bin/env bash
set -u
[ "$1" = run ] && [ "$2" = alembic ] || {{ echo "fake uv: unexpected $*" >&2; exit 90; }}
cmd="$3"
count_file="$FAKE_STATE.$cmd"
n=$(( $(cat "$count_file" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$count_file"
if [ "${{FAKE_FAIL:-}}" = "$cmd:$n" ]; then echo "fake uv: $cmd failed" >&2; exit 7; fi
echo "INFO  [alembic.runtime.migration] Context impl PostgresqlImpl." >&2
case "$cmd" in
  upgrade) echo "{HEAD}" > "$FAKE_STATE" ;;
  downgrade) [ "${{FAKE_STUCK_DOWNGRADE:-}}" = 1 ] || : > "$FAKE_STATE" ;;
  current) rev="$(cat "$FAKE_STATE" 2>/dev/null)"; [ -z "$rev" ] || echo "$rev (head)" ;;
  heads) echo "{HEAD} (head)" ;;
  *) echo "fake uv: unexpected alembic $cmd" >&2; exit 91 ;;
esac
"""


def _bash() -> str:
    """A real bash. On Windows that is Git's; System32\\bash.exe is the WSL launcher."""
    if sys.platform == "win32":
        # git.exe sits in Git\cmd or Git\mingw64\bin; bash.exe in Git\bin.
        git = shutil.which("git")
        for root in Path(git).parents if git else ():
            candidate = root / "bin" / "bash.exe"
            if candidate.exists():
                return str(candidate)
        pytest.skip("needs Git Bash on Windows")
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("needs bash")
    return bash


def run_check(tmp_path: Path, **fake: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_uv = bin_dir / "uv"
    fake_uv.write_text(FAKE_UV, encoding="utf-8", newline="\n")
    fake_uv.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "APP_DATABASE_URL": "postgresql+asyncpg://fake:fake@127.0.0.1:1/app_test",
        "FAKE_STATE": str(tmp_path / "state"),
        **fake,
    }
    return subprocess.run(  # noqa: S603  # fixed arguments, test-only
        [_bash(), str(SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_round_trip_passes_and_ends_at_head(tmp_path: Path) -> None:
    result = run_check(tmp_path)
    assert result.returncode == 0, result.stderr
    assert f"migrations: ok (at {HEAD})" in result.stdout


def test_fails_without_a_database_url(tmp_path: Path) -> None:
    result = run_check(tmp_path, APP_DATABASE_URL="")
    assert result.returncode != 0
    assert "APP_DATABASE_URL is not set" in result.stderr


@pytest.mark.parametrize(
    "failing_call",
    [
        "upgrade:1",
        "upgrade:2",
        "downgrade:1",
        "upgrade:3",
        "current:1",  # before the second upgrade
        "current:2",  # after the second upgrade
        "current:3",  # after downgrade base: empty output must not pass as "at base"
        "current:4",  # the final current == head check
        "heads:1",
    ],
)
def test_any_failing_alembic_call_fails_the_check(tmp_path: Path, failing_call: str) -> None:
    result = run_check(tmp_path, FAKE_FAIL=failing_call)
    assert result.returncode != 0, result.stdout
    assert "migrations: ok" not in result.stdout
    # The failing command's own error stays visible.
    assert "fake uv:" in result.stderr


def test_a_downgrade_that_leaves_a_revision_fails(tmp_path: Path) -> None:
    result = run_check(tmp_path, FAKE_STUCK_DOWNGRADE="1")
    assert result.returncode != 0
    assert "downgrade base left a revision" in result.stderr
