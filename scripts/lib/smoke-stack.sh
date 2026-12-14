# Shared setup for the throwaway Compose "smoke" project. Sourced, not run:
#
#   . scripts/lib/smoke-stack.sh
#
# Used by scripts/compose-smoke.sh (M00-T09) and scripts/e2e-smoke.sh (M00-T10),
# so both start the stack with exactly the same settings.
#
# The project name is "ready-indeed-smoke", port 18000 (SMOKE_PORT overrides it)
# with a generated password. It never reads .env, ignores the Compose variables
# of the calling shell, and never touches the default project or its pgdata
# volume. Sourcing it installs an EXIT trap that removes everything the project
# created, also when a check fails; a teardown that fails or leaves anything
# behind fails the run. On failure it prints the project's `docker compose logs`.
#
# Expects `set -euo pipefail` and the repository root as working directory.
# A caller may set SMOKE_COMPOSE_FILES (an array of `-f <file>` arguments)
# before sourcing; scripts/e2e-smoke.sh adds scripts/lib/compose.e2e.yaml.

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
APP_LLM_ADAPTER=fake
EOF

# Every variable compose.yaml reads. Compose lets a shell variable win over
# --env-file, so these are removed from its environment: only the generated
# file decides, whatever the caller's shell exports.
# The LLM settings matter too: a provider key exported in the caller's shell
# must never reach the smoke project.
# The env file above forces the fake adapter (M01 D15: CI and E2E run in fake
# mode), so the smoke app never selects LiteLLM, even without a key (REA-114).
COMPOSE_VARIABLES=(
  POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB
  APP_HOST_PORT APP_ENV APP_LOG_LEVEL APP_ALLOWED_HOSTS APP_ALLOWED_ORIGINS
  APP_LLM_ADAPTER APP_OPENAI_MODEL APP_OPENAI_API_KEY APP_BASETEN_API_KEY APP_BASETEN_MODEL
)
unset_args=()
for name in "${COMPOSE_VARIABLES[@]}"; do unset_args+=(-u "$name"); done

# Only compose.yaml (plus the caller's SMOKE_COMPOSE_FILES): a local
# compose.override.yaml must not change what is tested.
if [ -z "${SMOKE_COMPOSE_FILES+set}" ]; then SMOKE_COMPOSE_FILES=(-f compose.yaml); fi
compose() {
  env "${unset_args[@]}" docker compose --project-name "$PROJECT" --env-file "$env_file"     "${SMOKE_COMPOSE_FILES[@]}" "$@"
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

# POSTs a JSON body like the frontend does (M00 D7 CSRF policy: an allowed
# Origin, X-App-Request and JSON). Prints the HTTP status; headers and body go
# to the same files as http_get.
http_post() {
  curl --silent --show-error --max-time 10 \
    --dump-header "${workdir}/headers" --output "${workdir}/body" \
    --header "Origin: ${BASE}" --header "X-App-Request: 1" \
    --header "Content-Type: application/json" \
    --data "$2" --write-out '%{http_code}' "${BASE}$1"
}

# Runs one SQL statement in the smoke database; prints the bare result.
psql_smoke() {
  compose exec -T db psql -U smoke -d smoke -v ON_ERROR_STOP=1 -tA -c "$1"
}

wait_for_ready() {
  for _ in $(seq 1 30); do
    [ "$(http_get /api/ready || true)" = "200" ] && return 0
    sleep 1
  done
  fail "/api/ready did not return 200 within 30 s"
}
