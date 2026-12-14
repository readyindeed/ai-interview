"""The Compose smoke test runs in fake mode, whatever the caller's shell says (M01 D15, REA-114).

D15: "CI and E2E are forced to fake". ``scripts/lib/smoke-stack.sh`` writes the
smoke project's env file and removes the Compose variables, the LLM settings
included, from the environment it gives ``docker compose``. ``scripts/compose-smoke.sh``
then checks at run time that the app reports fake mode.

The real ``scripts/compose-smoke.sh`` runs here against a fake ``docker`` and a
fake ``curl`` placed first on ``PATH``, so the whole script is exercised without
Docker or a network:

* the fake ``docker`` records, for every ``docker compose`` call, the names of the
  variables in its environment and a copy of the ``--env-file`` it was given;
* the fake ``curl`` answers each path the script requests, and answers
  ``/api/settings/providers`` with ``$FAKE_PROVIDERS``;
* the persistence step (REA-102) creates a session with ``POST /api/sessions``,
  which the fake ``curl`` keeps in ``$FAKE_DIR/session`` until a ``down -v`` (or a
  ``down`` while ``$FAKE_LOSE_SESSION`` is set) removes it.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "compose-smoke.sh"

# Stands in for every docker call the smoke scripts make. "docker compose"
# records its environment and env file, then answers the subcommand; the probe
# row is kept in $FAKE_DIR/token so it "survives" the database restart.
FAKE_DOCKER = r"""#!/usr/bin/env bash
set -u
if [ "$1" != compose ]; then
  # docker inspect (health) prints healthy; docker ps/volume/network ls print
  # nothing, so the teardown finds no leftovers.
  [ "$1" = inspect ] && echo healthy
  exit 0
fi
shift
env | cut -d= -f1 >> "$FAKE_DIR/compose_env_names"
while [ $# -gt 0 ]; do
  case "$1" in
    --env-file) cp "$2" "$FAKE_DIR/smoke.env"; shift 2 ;;
    --project-name|-f) shift 2 ;;
    *) break ;;
  esac
done
sub="$1"; shift
echo "$sub $*" >> "$FAKE_DIR/compose_calls"
case "$sub" in
  config)
    # The published port follows the env file, as in Compose: 8000 when it sets none.
    published="$(sed -n 's/^APP_HOST_PORT=//p' "$FAKE_DIR/smoke.env")"
    host_ip="${FAKE_HOST_IP:-127.0.0.1}"
    echo "{\"services\": {\"app\": {\"ports\": [{\"host_ip\": \"$host_ip\","
    echo "  \"target\": 8000, \"published\": \"${FAKE_PUBLISHED:-${published:-8000}}\","
    echo "  \"protocol\": \"tcp\", \"mode\": \"ingress\"}]},"
    echo "  \"db\": {${FAKE_DB:-}}, \"migrate\": {}}}" ;;
  ps) echo fake-db-container ;;
  exec)
    sql="${*: -1}"
    case "$sql" in
      *INSERT*) sed -n "s/.*VALUES (1, '\([0-9a-f]*\)').*/\1/p" <<<"$sql" > "$FAKE_DIR/token" ;;
      *) cat "$FAKE_DIR/token" ;;
    esac ;;
  down)
    # Only `down -v` deletes the volume; FAKE_LOSE_SESSION simulates a broken install.
    case " $* " in
      *" -v "*) rm -f "$FAKE_DIR/session" ;;
      *) if [ -n "${FAKE_LOSE_SESSION:-}" ]; then rm -f "$FAKE_DIR/session"; fi ;;
    esac ;;
  up|restart|logs) ;;
  *) echo "fake docker: unexpected compose $sub" >&2; exit 90 ;;
esac
"""

# Stands in for the script's http_get: writes headers and body to the given
# files and prints the status code.
FAKE_CURL = r"""#!/usr/bin/env bash
set -u
url=""; method=GET; data=""; sent_headers=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dump-header) headers="$2"; shift 2 ;;
    --output) body_file="$2"; shift 2 ;;
    --write-out|--max-time) shift 2 ;;
    --request|-X) method="$2"; shift 2 ;;
    --header|-H) sent_headers="$sent_headers|$2"; shift 2 ;;
    --data|--data-binary|--data-raw) data="$2"; method="${method/GET/POST}"; shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
path="/${url#*://*/}"
type=application/json; body='{}'; code=200
session_id=11111111-2222-3333-4444-555555555555
case "$method $path" in
  "POST /api/sessions")
    # The app's CSRF policy (M00 D7): an allowed Origin, X-App-Request and JSON.
    case "$sent_headers" in
      *"|Origin: http://127.0.0.1:"*"|X-App-Request: 1"*"|Content-Type: application/json"*)
        echo "$session_id" > "$FAKE_DIR/session"; echo "$data" > "$FAKE_DIR/session_body"
        code=201; body="{\"id\": \"$session_id\", \"status\": \"active\"}" ;;
      *) code=403; body='{"error": {"code": "csrf_rejected"}}' ;;
    esac
    path=handled ;;
  "GET /api/sessions/$session_id")
    if [ -f "$FAKE_DIR/session" ]; then
      body="{\"session\": {\"id\": \"$session_id\"}}"
    else
      code=404
    fi
    path=handled ;;
esac
case "$path" in
  handled) ;;
  /api/health|/api/ready|/api/scenarios/url-shortener) ;;
  /) type=text/html; body='<div id="root"></div>' ;;
  /api/x) code=404 ;;
  /api/settings/providers) body="$FAKE_PROVIDERS" ;;
  *) echo "fake curl: unexpected path $path" >&2; exit 90 ;;
esac
printf 'HTTP/1.1 %s\r\ncontent-type: %s\r\n\r\n' "$code" "$type" > "$headers"
printf '%s' "$body" > "$body_file"
printf '%s' "$code"
"""

# The caller's shell exports real-looking LLM settings; none may reach Compose.
SHELL_LLM_SETTINGS = {
    "APP_LLM_ADAPTER": "litellm",
    "APP_OPENAI_API_KEY": "sk-shell-key-that-must-not-leak-0000",
    "APP_BASETEN_API_KEY": "shell-baseten-key-that-must-not-leak",
    "APP_OPENAI_MODEL": "shell-model",
    "APP_BASETEN_MODEL": "shell-model",
}


def _bash() -> str:
    """A real bash. On Windows that is Git's; System32\\bash.exe is the WSL launcher."""
    if sys.platform == "win32":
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


def _providers(*, key_required: bool) -> str:
    return json.dumps(
        [
            {"provider": "openai", "key_required": key_required},
            {"provider": "baseten", "key_required": key_required},
        ]
    )


def run_smoke(tmp_path: Path, providers: str, **fake_env: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("docker", FAKE_DOCKER), ("curl", FAKE_CURL)):
        fake = bin_dir / name
        fake.write_text(text, encoding="utf-8", newline="\n")
        fake.chmod(0o755)
    env = {
        **os.environ,
        **SHELL_LLM_SETTINGS,
        "FAKE_BIN": str(bin_dir),
        "FAKE_DIR": tmp_path.as_posix(),
        "FAKE_PROVIDERS": providers,
        **fake_env,
    }
    env.pop("SMOKE_PORT", None)
    # Git for Windows' bash.exe puts /mingw64/bin (which has a real curl) in
    # front of PATH at startup, so the fakes go in front only once bash runs.
    # cygpath turns C:\... into a PATH entry without a drive colon.
    prepend_fakes = (
        'bin="$FAKE_BIN"; command -v cygpath >/dev/null && bin="$(cygpath -u "$bin")"; '
        'PATH="$bin:$PATH" exec bash "$0"'
    )
    return subprocess.run(  # noqa: S603  # fixed arguments, test-only
        [_bash(), "-c", prepend_fakes, str(SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_smoke_passes_in_fake_mode_and_no_shell_llm_setting_reaches_compose(
    tmp_path: Path,
) -> None:
    result = run_smoke(tmp_path, _providers(key_required=False))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "6/10 the app runs the fake adapter" in result.stdout

    # Every compose call ran without the shell's LLM settings...
    names = set((tmp_path / "compose_env_names").read_text(encoding="utf-8").split())
    assert names.isdisjoint(SHELL_LLM_SETTINGS)
    # ...and the env file is the only source: it forces fake and sets no key or model.
    env_file = (tmp_path / "smoke.env").read_text(encoding="utf-8").splitlines()
    assert "APP_LLM_ADAPTER=fake" in env_file
    assert not [line for line in env_file if "_API_KEY=" in line or "_MODEL=" in line]


def test_smoke_fails_when_a_provider_requires_a_key(tmp_path: Path) -> None:
    result = run_smoke(tmp_path, _providers(key_required=True))
    assert result.returncode != 0
    assert "the smoke app is not in fake mode" in result.stderr
    assert "8/10" not in result.stdout


def test_smoke_fails_when_no_provider_is_listed(tmp_path: Path) -> None:
    result = run_smoke(tmp_path, "[]")
    assert result.returncode != 0
    assert "the smoke app is not in fake mode" in result.stderr


# --- Effective Compose config (M07 D11, REA-99) -------------------------------------


def test_smoke_checks_the_default_port_and_its_own(tmp_path: Path) -> None:
    """Step 1 reads `docker compose config` twice: with the install's defaults (no
    APP_HOST_PORT) the app is published exactly as 127.0.0.1:8000:8000, and the smoke
    project's own config publishes only its port, on loopback."""
    result = run_smoke(tmp_path, _providers(key_required=False))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1/10 effective config of a default install" in result.stdout
    assert "2/10 effective config of the smoke project" in result.stdout
    assert "default install publishes 127.0.0.1:8000:8000" in result.stdout


@pytest.mark.parametrize(
    ("fake", "message"),
    [
        pytest.param({"FAKE_HOST_IP": "0.0.0.0"}, "not bound to loopback", id="all-interfaces"),  # noqa: S104
        pytest.param({"FAKE_PUBLISHED": "9999"}, "published on 9999", id="wrong-port"),
        pytest.param(
            {"FAKE_DB": '"ports": [{"target": 5432, "published": "5432"}]'},
            "db publishes ports",
            id="db-published",
        ),
    ],
)
def test_smoke_fails_on_a_wrong_published_port(
    tmp_path: Path, fake: dict[str, str], message: str
) -> None:
    result = run_smoke(tmp_path, _providers(key_required=False), **fake)
    assert result.returncode != 0
    assert message in result.stderr
    assert "3/10" not in result.stdout


# --- Persistence across `docker compose down` and `up` (REA-102, M07 D12) -----------


def _compose_calls(tmp_path: Path) -> list[str]:
    return (tmp_path / "compose_calls").read_text(encoding="utf-8").splitlines()


def test_a_session_survives_down_without_v_and_up(tmp_path: Path) -> None:
    result = run_smoke(tmp_path, _providers(key_required=False))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "7/10 a session survives docker compose down (no -v) and up" in result.stdout

    # The session was created keyless, in fake mode, for a real scenario.
    body = json.loads((tmp_path / "session_body").read_text(encoding="utf-8"))
    assert body == {"scenario_id": "url-shortener", "provider": "openai"}

    calls = [call.split() for call in _compose_calls(tmp_path)]
    downs = [i for i, call in enumerate(calls) if call[0] == "down"]
    # A plain `down` first (the data must stay), then `up` again...
    first_down = downs[0]
    assert calls[first_down] == ["down"]
    assert any(call[0] == "up" for call in calls[first_down + 1 :])
    # ...and only the final teardown deletes the smoke project's volume.
    assert len(downs) == 2
    assert calls[downs[1]] == ["down", "-v", "--remove-orphans"]


def test_smoke_fails_when_the_session_is_lost_across_down_and_up(tmp_path: Path) -> None:
    result = run_smoke(tmp_path, _providers(key_required=False), FAKE_LOSE_SESSION="1")
    assert result.returncode != 0
    assert "session lost across docker compose down and up" in result.stderr
    assert "8/10" not in result.stdout
