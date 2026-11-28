#!/usr/bin/env bash
# Disposable PostgreSQL for integration tests (M00 D11 "Local tests").
#
#   scripts/test-db.sh start   start the container and wait until it accepts connections
#   scripts/test-db.sh stop    stop it; --rm deletes it, and its data lived only in tmpfs
#
# The container keeps its data in memory (tmpfs) and never uses a volume. It is
# published on 127.0.0.1 only. This script only ever touches the container named
# below, and only if it carries this script's label.
set -euo pipefail

# Git Bash on Windows rewrites arguments that look like paths (/var/...);
# this keeps them as written. It has no effect elsewhere.
export MSYS_NO_PATHCONV=1

NAME="ready-indeed-test-db"
LABEL="ready-indeed.test-db=1"
IMAGE="postgres:18-trixie"
HOST_PORT="55432"
DB_NAME="app_test"
DB_USER="app_test"
# A throwaway password for a loopback-only, in-memory test database.
DB_PASSWORD="app_test"
TEST_URL="postgresql+asyncpg://${DB_USER}:${DB_PASSWORD}@127.0.0.1:${HOST_PORT}/${DB_NAME}"

container_exists() {
  [ -n "$(docker ps -aq --filter "name=^${NAME}$")" ]
}

has_our_label() {
  [ "$(docker inspect --format '{{ index .Config.Labels "ready-indeed.test-db" }}' "$NAME")" = "1" ]
}

has_volume() {
  [ -n "$(docker inspect --format '{{ range .Mounts }}{{ if eq .Type "volume" }}{{ .Name }} {{ end }}{{ end }}' "$NAME")" ]
}

start() {
  if container_exists; then
    if has_volume; then
      echo "Refusing: a container named ${NAME} exists and uses a volume. It is not this script's." >&2
      exit 1
    fi
    if ! has_our_label; then
      echo "Refusing: a container named ${NAME} exists but was not started by this script." >&2
      exit 1
    fi
    echo "${NAME} is already running."
  else
    docker run --detach --rm \
      --name "$NAME" \
      --label "$LABEL" \
      --tmpfs /var/lib/postgresql \
      --publish "127.0.0.1:${HOST_PORT}:5432" \
      --env POSTGRES_USER="$DB_USER" \
      --env POSTGRES_PASSWORD="$DB_PASSWORD" \
      --env POSTGRES_DB="$DB_NAME" \
      "$IMAGE" >/dev/null
  fi

  # Check over TCP: during first-start initialisation PostgreSQL listens only on
  # its Unix socket, so a TCP answer means the real server is up.
  for _ in $(seq 1 60); do
    if docker exec "$NAME" pg_isready --quiet --host 127.0.0.1 --username "$DB_USER" --dbname "$DB_NAME"; then
      echo "${NAME} is ready. Run the integration tests with:"
      echo "  export APP_TEST_DATABASE_URL=${TEST_URL}"
      echo "  uv run pytest tests/integration"
      return 0
    fi
    sleep 1
  done
  echo "${NAME} did not become ready within 60 seconds." >&2
  exit 1
}

stop() {
  if ! container_exists; then
    echo "${NAME} is not running."
    return 0
  fi
  if ! has_our_label; then
    echo "Refusing: ${NAME} was not started by this script; not stopping it." >&2
    exit 1
  fi
  docker stop "$NAME" >/dev/null
  echo "${NAME} stopped and removed."
}

case "${1:-}" in
  start) start ;;
  stop) stop ;;
  *)
    echo "Usage: $0 start|stop" >&2
    exit 2
    ;;
esac
