#!/usr/bin/env bash
# End-to-end check of the Compose install (M00-T09), in its own throwaway project.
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

psql_smoke() {
  compose exec -T db psql -U smoke -d smoke -v ON_ERROR_STOP=1 -tA -c "$1"
}

step "1/8 effective config: app on 127.0.0.1 only, no published database port"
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

step "2/8 build and start (up --build -d --wait)"
compose up --build -d --wait

step "3/8 health, readiness and the frontend"
expect_status /api/health 200
wait_for_ready
# The scenario content is part of the image (M01 D3): the app loaded it at startup.
expect_status /api/scenarios/url-shortener 200
expect_status / 200
grep -qi '^content-type: text/html' "${workdir}/headers" || fail "/ is not HTML"
grep -q '<div id="root">' "${workdir}/body" || fail "/ is not the app's index.html"

step "4/8 unknown API path is a JSON 404, not index.html"
expect_status /api/x 404
grep -qi '^content-type: application/json' "${workdir}/headers" || fail "/api/x is not JSON"

step "5/8 the app runs the fake adapter: no provider needs a key (M01 D15)"
expect_status /api/settings/providers 200
"$PYTHON" - "${workdir}/body" <<'PY_EOF' || fail "the smoke app is not in fake mode"
import json, sys
with open(sys.argv[1], encoding="utf-8") as body:
    providers = json.load(body)
assert providers, "no providers listed"
for status in providers:
    assert status["key_required"] is False, f"{status['provider']} requires a key"
PY_EOF

step "6/8 write a probe row into the smoke database"
token="$("$PYTHON" -c 'import secrets; print(secrets.token_hex(8))')"
psql_smoke "CREATE TABLE smoke_probe (id integer PRIMARY KEY, value text NOT NULL);
            INSERT INTO smoke_probe VALUES (1, '${token}');" >/dev/null

step "7/8 restart the database; the row survives and the app is ready again"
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

step "8/8 tear down (down -v for the smoke project only) and check nothing is left"
