#!/usr/bin/env bash
# End-to-end check of the Compose install (M00-T09), in its own throwaway project.
# Step 7 (REA-102) proves a session survives `docker compose down` (no -v) and `up`.
#
#   scripts/compose-smoke.sh
#
# The project settings (name "ready-indeed-smoke", port 18000 or SMOKE_PORT,
# generated password, no .env) and the always-on teardown live in
# scripts/lib/smoke-stack.sh, shared with scripts/e2e-smoke.sh.
set -euo pipefail

cd "$(dirname "$0")/.."

# shellcheck source=lib/smoke-stack.sh
. scripts/lib/smoke-stack.sh

expect_status() {
  local path=$1 expected=$2 actual
  actual="$(http_get "$path")"
  [ "$actual" = "$expected" ] || fail "GET ${path}: expected ${expected}, got ${actual}"
}

# Checks one `docker compose config --format json` on stdin: the app publishes
# exactly one TCP port, on 127.0.0.1, from container port 8000 to host port $1;
# no other service publishes anything (M07 D11).
check_published() {
  "$PYTHON" -c '
import json, sys
expected = sys.argv[1]
services = json.load(sys.stdin)["services"]
ports = services["app"].get("ports") or []
assert len(ports) == 1, f"app must publish exactly one port: {ports}"
[port] = ports
assert port.get("host_ip") == "127.0.0.1", f"app port not bound to loopback: {port}"
assert int(port.get("target", 0)) == 8000, f"app port does not target 8000: {port}"
published = str(port.get("published"))
assert published == expected, f"app published on {published}, expected {expected}: {port}"
assert port.get("protocol", "tcp") == "tcp", f"app port is not TCP: {port}"
for name, service in services.items():
    if name != "app":
        assert not service.get("ports"), name + " publishes ports"
' "$1"
}

step "1/10 effective config of a default install: app on 127.0.0.1:8000:8000 only"
# The install's defaults: only the required password, no APP_HOST_PORT.
default_env="${workdir}/default.env"
printf 'POSTGRES_PASSWORD=%s\n' "$password" > "$default_env"
env "${unset_args[@]}" docker compose --project-name "$PROJECT" --env-file "$default_env" \
  "${SMOKE_COMPOSE_FILES[@]}" config --format json | check_published 8000 \
  || fail "default config: app not published exactly as 127.0.0.1:8000:8000"
echo "smoke: default install publishes 127.0.0.1:8000:8000"

step "2/10 effective config of the smoke project: its port on 127.0.0.1, no database port"
compose config --format json | check_published "$PORT" \
  || fail "smoke config: app not published exactly as 127.0.0.1:${PORT}:8000"

step "3/10 build and start (up --build -d --wait)"
compose up --build -d --wait

step "4/10 health, readiness and the frontend"
expect_status /api/health 200
wait_for_ready
# The scenario content is part of the image (M01 D3): the app loaded it at startup.
expect_status /api/scenarios/url-shortener 200
expect_status / 200
grep -qi '^content-type: text/html' "${workdir}/headers" || fail "/ is not HTML"
grep -q '<div id="root">' "${workdir}/body" || fail "/ is not the app's index.html"

step "5/10 unknown API path is a JSON 404, not index.html"
expect_status /api/x 404
grep -qi '^content-type: application/json' "${workdir}/headers" || fail "/api/x is not JSON"

step "6/10 the app runs the fake adapter: no provider needs a key (M01 D15)"
expect_status /api/settings/providers 200
"$PYTHON" - "${workdir}/body" <<'PY_EOF' || fail "the smoke app is not in fake mode"
import json, sys
with open(sys.argv[1], encoding="utf-8") as body:
    providers = json.load(body)
assert providers, "no providers listed"
for status in providers:
    assert status["key_required"] is False, f"{status['provider']} requires a key"
PY_EOF

step "7/10 a session survives docker compose down (no -v) and up"
# M07 D12 (REA-102): the user's data lives in the named volume, so a plain
# `down` and `up` must keep it. Fake mode needs no key to start a session.
status="$(http_post /api/sessions '{"scenario_id": "url-shortener", "provider": "openai"}')"
[ "$status" = "201" ] || fail "POST /api/sessions: expected 201, got ${status}"
session_id="$("$PYTHON" -c '
import json, sys
with open(sys.argv[1], encoding="utf-8") as body:
    print(json.load(body)["id"])
' "${workdir}/body")" || fail "POST /api/sessions answered without a session id"
compose down >/dev/null
compose up -d --wait
wait_for_ready
status="$(http_get "/api/sessions/${session_id}")"
[ "$status" = "200" ] || fail "session lost across docker compose down and up: GET answered ${status}"
"$PYTHON" -c '
import json, sys
with open(sys.argv[1], encoding="utf-8") as body:
    assert json.load(body)["session"]["id"] == sys.argv[2]
' "${workdir}/body" "$session_id" \
  || fail "session lost across docker compose down and up: another session came back"
echo "smoke: session ${session_id} survived docker compose down and up"

step "8/10 write a probe row into the smoke database"
token="$("$PYTHON" -c 'import secrets; print(secrets.token_hex(8))')"
psql_smoke "CREATE TABLE smoke_probe (id integer PRIMARY KEY, value text NOT NULL);
            INSERT INTO smoke_probe VALUES (1, '${token}');" >/dev/null

step "9/10 restart the database; the row survives and the app is ready again"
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

step "10/10 tear down (down -v for the smoke project only) and check nothing is left"
