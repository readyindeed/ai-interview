#!/usr/bin/env bash
# Browser smoke test (M00-T10): start the Compose smoke project, run the
# Playwright specs in frontend/e2e/ against it, then tear the project down.
#
#   scripts/e2e-smoke.sh
#
# Needs `npm ci` in frontend/ and the Chromium browser
# (`npx playwright install chromium`; CI adds `--with-deps`). The stack uses the
# same settings as scripts/compose-smoke.sh (scripts/lib/smoke-stack.sh), so
# the smoke project is always removed with `down -v` on exit, and its logs are
# printed when anything fails. On top of them, scripts/lib/compose.e2e.yaml runs
# the app with the scripted fake adapter (REA-86): no provider key, no paid call.
#
# After the browser tests, on the same stack (REA-87):
# * the logs hold `canvas_saved` and `canvas_revision_frozen` events (M04 D14),
#   and nowhere the sentinel text that the canvas specs put into labels
#   (E2E_LOG_SENTINEL, fresh per run). The sentinel must be in the database,
#   so its absence from the logs means something;
# * zero inference on save: no session without a turn has an LLM call, while
#   the 20-autosave session exists and other sessions did call the fake model.
set -euo pipefail

cd "$(dirname "$0")/.."

SMOKE_COMPOSE_FILES=(-f compose.yaml -f scripts/lib/compose.e2e.yaml)
# shellcheck source=lib/smoke-stack.sh
. scripts/lib/smoke-stack.sh

# A number from psql, or fail with what came back instead.
count_of() {
  local value
  value="$(psql_smoke "$1")"
  value="${value//$'\r'/}"  # Docker on Windows can add a carriage return
  [[ "$value" =~ ^[0-9]+$ ]] || fail "expected a count from the database, got: ${value}"
  echo "$value"
}

sentinel="SENTINEL-$("$PYTHON" -c 'import secrets; print(secrets.token_hex(8))')"

step "1/5 build and start (up --build -d --wait)"
compose up --build -d --wait
wait_for_ready

step "2/5 Playwright against ${BASE}"
(cd frontend && E2E_BASE_URL="$BASE" E2E_LOG_SENTINEL="$sentinel" npx playwright test)

step "3/5 logs: canvas events present, sentinel label text absent (M04 D14)"
compose logs --no-color > "${workdir}/all.log"
compose logs --no-color app > "${workdir}/app.log"
for event in canvas_saved canvas_revision_frozen; do
  grep -qF "\"event\": \"${event}\"" "${workdir}/app.log" || fail "no ${event} event in the app logs"
done
stored="$(count_of "SELECT count(*) FROM canvas_drafts WHERE semantic_graph::text LIKE '%${sentinel}%'")"
[ "$stored" -gt 0 ] || fail "the sentinel never reached a canvas: the log check would prove nothing"
if grep -qF "$sentinel" "${workdir}/all.log"; then
  fail "sentinel label text found in the logs of the smoke project"
fi

step "4/5 zero inference on save; the tool turn ran its tool (REA-88)"
turnless_calls="$(count_of "SELECT count(*) FROM llm_calls c
  WHERE NOT EXISTS (SELECT 1 FROM turns t WHERE t.session_id = c.session_id)")"
[ "$turnless_calls" -eq 0 ] || fail "${turnless_calls} LLM call(s) in sessions without a turn"
saved_twenty="$(count_of "SELECT count(*) FROM canvas_drafts d WHERE d.version >= 20
  AND NOT EXISTS (SELECT 1 FROM turns t WHERE t.session_id = d.session_id)")"
[ "$saved_twenty" -gt 0 ] || fail "no session without a turn saved its canvas 20 times"
all_calls="$(count_of "SELECT count(*) FROM llm_calls")"
[ "$all_calls" -gt 0 ] || fail "no LLM call recorded at all: the check would prove nothing"
# REA-88: the complete-session spec's tool turn ran the tool, and it succeeded.
tool_runs="$(count_of "SELECT count(*) FROM tool_executions
  WHERE tool_name = 'estimate_capacity' AND status = 'succeeded'")"
[ "$tool_runs" -gt 0 ] || fail "no succeeded estimate_capacity call: the tool turn did not run"

step "5/5 tear down (down -v for the smoke project only)"
