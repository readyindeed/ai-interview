#!/usr/bin/env bash
# End-to-end check of the Compose install (M00-T09), in its own throwaway project.
#
#   scripts/compose-smoke.sh
#
# Uses the project name "ready-indeed-smoke", port 18000 (SMOKE_PORT overrides it)
# and a generated password. It never reads .env, ignores the Compose variables
# of the calling shell, and never touches the default project or its pgdata
# volume. Everything it creates is removed on exit, also when a check fails; a
# teardown that fails or leaves anything behind fails the run.
set -euo pipefail

cd "$(dirname "$0")/.."

PROJECT=ready-indeed-smoke
PORT="${SMOKE_PORT:-18000}"
BASE="http://127.0.0.1:${PORT}"
# The first interpreter that actually runs (on Windows, "python3" can be a store stub).
PYTHON=""
for candidate in python3 python; do
  if "$candidate" -c 'import sys' >/dev/null 2>&1; then PYTHON="$candidate"; break; fi
done
[ -n "$PYTHON" ] || { echo "smoke: needs python3 or python on PATH" >&2; exit 1; }

workdir="$(mktemp -d)"
env_file="${workdir}/smoke.env"
password="$("$PYTHON" -c 'import secrets; print(secrets.token_hex(16))')"
cat > "$env_file" <<EOF
POSTGRES_USER=smoke
POSTGRES_PASSWORD=${password}
POSTGRES_DB=smoke
APP_HOST_PORT=${PORT}
APP_ALLOWED_ORIGINS=["http://127.0.0.1:${PORT}","http://localhost:${PORT}"]
EOF

# Every variable compose.yaml reads. Compose lets a shell variable win over
# --env-file, so these are removed from its environment: only the generated
# file decides, whatever the caller's shell exports.
COMPOSE_VARIABLES=(
  POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB
  APP_HOST_PORT APP_ENV APP_LOG_LEVEL APP_ALLOWED_HOSTS APP_ALLOWED_ORIGINS
)
unset_args=()
for name in "${COMPOSE_VARIABLES[@]}"; do unset_args+=(-u "$name"); done

# Only compose.yaml: a local compose.override.yaml must not change what is tested.
compose() {
  env "${unset_args[@]}"     docker compose --project-name "$PROJECT" --env-file "$env_file" -f compose.yaml "$@"
}

# Lists anything the smoke project still owns; empty output means clean.
# Each query returns its own failure: the caller runs this inside "if", where
# set -e does not apply, so otherwise only the last query would count. "$?" is
# explicit because a bare "return" in a trap handler returns the status from
# before the trap.
leftovers() {
  local label="com.docker.compose.project=${PROJECT}"
  docker ps -aq --filter "label=${label}" || return $?
  docker volume ls -q --filter "label=${label}" || return $?
  docker network ls -q --filter "label=${label}" || return $?
}

# A run passes only if the checks passed AND the teardown left nothing behind.
cleanup() {
  local status=$?
  if [ "$status" -ne 0 ]; then
    echo "smoke: FAILED; logs of the smoke project follow" >&2
    compose logs --no-color >&2 || true
  fi
  if ! compose down -v --remove-orphans >"${workdir}/down.log" 2>&1; then
    echo "smoke: teardown failed (docker compose down -v):" >&2
    cat "${workdir}/down.log" >&2
    status=1
  fi
  local remaining
  if ! remaining="$(leftovers 2>&1)"; then
    echo "smoke: could not check for leftovers: ${remaining}" >&2
    status=1
  elif [ -n "$remaining" ]; then
    echo "smoke: teardown left resources of ${PROJECT} behind:" >&2
    echo "$remaining" >&2
    status=1
  fi
  rm -rf "$workdir"
  if [ "$status" -eq 0 ]; then
    echo "smoke: all checks passed; nothing of ${PROJECT} is left"
  fi
  exit "$status"
}
trap cleanup EXIT

step() { echo "smoke: $*"; }
fail() { echo "smoke: $*" >&2; exit 1; }

# Prints the HTTP status, and writes headers and body to files for later checks.
http_get() {
  curl --silent --show-error --max-time 10 \
    --dump-header "${workdir}/headers" --output "${workdir}/body" \
    --write-out '%{http_code}' "${BASE}$1"
}

expect_status() {
  local path=$1 expected=$2 actual
  actual="$(http_get "$path")"
  [ "$actual" = "$expected" ] || fail "GET ${path}: expected ${expected}, got ${actual}"
}

wait_for_ready() {
  for _ in $(seq 1 30); do
    [ "$(http_get /api/ready || true)" = "200" ] && return 0
    sleep 1
  done
  fail "/api/ready did not return 200 within 30 s"
}

psql_smoke() {
  compose exec -T db psql -U smoke -d smoke -v ON_ERROR_STOP=1 -tA -c "$1"
}

step "1/7 effective config: app on 127.0.0.1 only, no published database port"
compose config --format json | "$PYTHON" -c '
import json, sys
services = json.load(sys.stdin)["services"]
ports = services["app"].get("ports") or []
assert ports, "app publishes no port"
for port in ports:
    assert port.get("host_ip") == "127.0.0.1", f"app port not bound to loopback: {port}"
for name, service in services.items():
    if name != "app":
        assert not service.get("ports"), name + " publishes ports"
'

step "2/7 build and start (up --build -d --wait)"
compose up --build -d --wait

step "3/7 health, readiness and the frontend"
expect_status /api/health 200
wait_for_ready
expect_status / 200
grep -qi '^content-type: text/html' "${workdir}/headers" || fail "/ is not HTML"
grep -q '<div id="root">' "${workdir}/body" || fail "/ is not the app's index.html"

step "4/7 unknown API path is a JSON 404, not index.html"
expect_status /api/x 404
grep -qi '^content-type: application/json' "${workdir}/headers" || fail "/api/x is not JSON"

step "5/7 write a probe row into the smoke database"
token="$("$PYTHON" -c 'import secrets; print(secrets.token_hex(8))')"
psql_smoke "CREATE TABLE smoke_probe (id integer PRIMARY KEY, value text NOT NULL);
            INSERT INTO smoke_probe VALUES (1, '${token}');" >/dev/null

step "6/7 restart the database; the row survives and the app is ready again"
compose restart db >/dev/null
db_container="$(compose ps -q db)"
for _ in $(seq 1 60); do
  [ "$(docker inspect --format '{{.State.Health.Status}}' "$db_container")" = "healthy" ] && break
  sleep 1
done
[ "$(docker inspect --format '{{.State.Health.Status}}' "$db_container")" = "healthy" ] \
  || fail "database not healthy after restart"
[ "$(psql_smoke 'SELECT value FROM smoke_probe WHERE id = 1')" = "$token" ] \
  || fail "probe row lost across the database restart"
wait_for_ready

step "7/7 tear down (down -v for the smoke project only) and check nothing is left"
