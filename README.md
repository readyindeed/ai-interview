# AI Interview Platform

A local-first, open-source system design interview simulator. It runs on your own machine with Docker Compose, and you bring your own LLM provider key.

> **Status:** early foundation work (milestone M00). Nothing is usable yet.

## Prerequisites

- [Docker](https://docs.docker.com/get-docker/) with Docker Compose
- [uv](https://docs.astral.sh/uv/) 0.13.x (installs and manages Python 3.14 for you)
- Node.js 26 (see `.nvmrc`; for example `nvm use`)

## Run with Docker Compose

This is the supported way to run the app. It builds the image from source, applies the database migrations, and serves the app on `http://127.0.0.1:8000`.

```bash
cp .env.example .env      # then set POSTGRES_PASSWORD in .env
docker compose up --build -d
```

Open `http://127.0.0.1:8000`. The status page should show "API OK" and "Database OK".

Things to know:

- **Choose a URL-safe password.** `POSTGRES_PASSWORD` goes into a database URL, so use only letters, digits, `_` and `-`. Without a password, Compose refuses to start: `required variable POSTGRES_PASSWORD is missing a value`.
- **Services:**
  - `db`: PostgreSQL 18, with its data in the `pgdata` volume. Its port is not published.
  - `migrate`: runs `alembic upgrade head` once, then exits.
  - `app`: starts only after `migrate` succeeds, and is published on `127.0.0.1` only. `APP_HOST_PORT` in `.env` changes the host port.
- **If the app does not start, check the migration.** For example, after changing `POSTGRES_PASSWORD` for an existing database, `migrate` exits with `password authentication failed` and `app` is never started. Read the reason with `docker compose logs migrate`. The password only takes effect when the database is first created; to change it later, change it inside PostgreSQL too.
- **`docker compose down` stops the app and keeps your data. `docker compose down -v` deletes the database volume and all interview data.**
- Logs: `docker compose logs -f app`. Each service keeps at most 3 log files of 10 MB.

### Development mode

The backend runs in a container with hot reload, and the frontend runs on your machine:

```bash
docker compose -f compose.yaml -f compose.dev.yaml up --build -d
cd frontend && npm run dev      # then open http://127.0.0.1:5173
```

The override bind-mounts `backend/` into the container and runs uvicorn with `--reload` and `APP_ENV=development`. The app serves no frontend; Vite serves it and forwards `/api` to `127.0.0.1:8000`. The database port stays unpublished.

You can also run the unit tests inside the development container, without installing Python locally:

```bash
docker compose -f compose.yaml -f compose.dev.yaml run --rm --no-deps \
  -v ./tests:/app/tests \
  -v ./scripts:/app/scripts:ro \
  -v ./.github:/app/.github:ro \
  -v ./Dockerfile:/app/Dockerfile:ro \
  app pytest tests/unit
```

The image contains only the backend, so the command also mounts, read-only, what the unit tests check besides it: the scripts, the CI workflow and the `Dockerfile`. The line-ending and script-mode tests are skipped there, because the container has no git checkout. Integration tests need the disposable `app_test` database described below, so run them on the host.

### Compose smoke test

`scripts/compose-smoke.sh` checks the whole install end to end:

- the effective config: app on loopback only, no database port
- health, readiness and the built frontend
- a JSON 404 for unknown API paths
- a database row that survives a database restart

It uses its own project (`ready-indeed-smoke`), port 18000 and a generated password. It never reads your `.env`, and ignores `POSTGRES_*` and `APP_*` variables exported in your shell. It removes its containers and volumes when it finishes, also on failure. If that teardown fails or leaves anything behind, the run fails too. Its images stay, so the next run builds faster.

## Backend development setup

```bash
uv sync --locked          # create .venv with Python 3.14 and the dev tools
uv run ruff check         # lint
uv run ruff format --check
uv run mypy               # strict type check of backend/app
uv run pytest tests/unit  # unit tests (no database or network needed)
```

Start the API on your machine. `APP_DATABASE_URL` must use the `postgresql+asyncpg` driver:

```bash
APP_DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/db uv run uvicorn app.main:app --host 127.0.0.1 --no-access-log
curl http://127.0.0.1:8000/api/health   # {"status":"ok"}, never touches the database
curl http://127.0.0.1:8000/api/ready    # {"status":"ready"} or 503 {"status":"not_ready"}
```

`/api/ready` answers `ready` only when PostgreSQL responds within 2 seconds **and** the database is at the latest migration. The reason for `not_ready` (`db_unreachable`, `db_timeout` or `migration_pending`) goes to the server log.

### Migrations

The app never migrates the database itself. Run Alembic yourself; it reads the database URL from `APP_DATABASE_URL`, not from `alembic.ini`:

```bash
APP_DATABASE_URL=<url> uv run alembic upgrade head
APP_DATABASE_URL=<url> uv run alembic current
```

Revision files are named `NNNN_short_slug.py`, and the revision id is the file name. Create a new one with an explicit id, for example `uv run alembic revision -m "add sessions" --rev-id 0002_add_sessions`.

### Integration tests

Integration tests run against a disposable PostgreSQL container: `postgres:18-trixie`, data in memory (tmpfs), no volume, published on `127.0.0.1:55432` only. They never use your own database.

```bash
scripts/test-db.sh start   # starts ready-indeed-test-db and prints the URL to export
export APP_TEST_DATABASE_URL=postgresql+asyncpg://app_test:app_test@127.0.0.1:55432/app_test
uv run pytest tests/integration
scripts/test-db.sh stop    # removes the container and its data
```

Without `APP_TEST_DATABASE_URL` the integration tests fail with a message; they never skip. They also refuse to run against any database not named `app_test`.

Settings come from `APP_*` environment variables (`APP_ENV`, `APP_DATABASE_URL`, `APP_ALLOWED_HOSTS`, `APP_ALLOWED_ORIGINS`, `APP_LOG_LEVEL`, `APP_STATIC_DIR`). `APP_STATIC_DIR` points at a built `frontend/dist`; the image sets it, and in development it stays unset. Lists are JSON, for example `APP_ALLOWED_ORIGINS='["http://127.0.0.1:8000"]'`.

Copy `.env.example` to `.env` and replace the placeholders. `.env` holds plaintext secrets. Never commit it.

## Frontend development setup

The frontend is a React + TypeScript app built with Vite. Run these commands in `frontend/`:

```bash
npm ci                  # install exactly from package-lock.json
npm run lint            # ESLint
npm run format:check    # Prettier
npm run typecheck       # tsc -b
npm test                # Vitest unit tests (no backend needed)
npm run build           # production build into frontend/dist
```

`npm run dev` starts the dev server on `http://127.0.0.1:5173` and forwards `/api` requests to the backend on `http://127.0.0.1:8000`, so start the API first, either locally or with the Compose development mode. The status page shows whether the API and the database are available.

The page loads no remote fonts, scripts or other assets; everything is bundled from `frontend/`.

## Continuous integration

`.github/workflows/ci.yml` runs on every pull request and on pushes to `main`. It needs no provider keys and makes no paid LLM calls. Its jobs are `backend`, `migrations`, `frontend`, `compose-smoke` and `e2e` (a Playwright browser test of the status page).

Run the same backend, migration and frontend checks locally, in that order:

```bash
scripts/ci-local.sh
```

It starts the disposable test database if it is not running (and stops it again afterwards), and stops at the first failing check. The migration check (`scripts/check-migrations.sh`) runs upgrade, a second no-op upgrade, downgrade to base and upgrade again; point it only at a throwaway database. The Docker-based checks are separate:

```bash
scripts/compose-smoke.sh             # the Compose smoke test described above
(cd frontend && npx playwright install chromium)   # once
scripts/e2e-smoke.sh                 # starts the smoke project, runs frontend/e2e/, tears it down
```

`scripts/e2e-smoke.sh` uses the same project, port and teardown as the smoke test. The Playwright spec checks that the page shows API and database OK and requests nothing outside its own origin. Set `E2E_BASE_URL` to run `npx playwright test` against another running instance.

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md): approved architecture decisions (source of truth)
- [AGENTS.md](AGENTS.md): rules for coding agents
- [SECURITY.md](SECURITY.md): the local security model and its limits
- [docs/development/ROADMAP.md](docs/development/ROADMAP.md): milestones and acceptance criteria
- [docs/development/milestones/](docs/development/milestones/): milestone background documents

Tasks are tracked in Linear, which is the source of truth for issues.

## License

[MIT](LICENSE)
