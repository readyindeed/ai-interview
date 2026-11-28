# AI Interview Platform

A local-first, open-source system design interview simulator. It runs on your own machine with Docker Compose, and you bring your own LLM provider key.

> **Status:** early foundation work (milestone M00). Nothing is usable yet.

## Prerequisites

- [Docker](https://docs.docker.com/get-docker/) with Docker Compose
- [uv](https://docs.astral.sh/uv/) 0.13.x (installs and manages Python 3.14 for you)
- Node.js 26 (see `.nvmrc`; for example `nvm use`)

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

Settings come from `APP_*` environment variables (`APP_ENV`, `APP_DATABASE_URL`, `APP_ALLOWED_HOSTS`, `APP_ALLOWED_ORIGINS`, `APP_LOG_LEVEL`). Lists are JSON, for example `APP_ALLOWED_ORIGINS='["http://127.0.0.1:8000"]'`.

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

`npm run dev` starts the dev server on `http://127.0.0.1:5173` and forwards `/api` requests to the backend on `http://127.0.0.1:8000`, so start the API first. The status page shows whether the API and the database are available. Until persistence lands, it shows the database as unavailable.

The page loads no remote fonts, scripts or other assets; everything is bundled from `frontend/`.

The database, Docker Compose and the integration tests are documented as each part lands.

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md): approved architecture decisions (source of truth)
- [AGENTS.md](AGENTS.md): rules for coding agents
- [SECURITY.md](SECURITY.md): the local security model and its limits
- [docs/development/ROADMAP.md](docs/development/ROADMAP.md): milestones and acceptance criteria
- [docs/development/milestones/](docs/development/milestones/): milestone background documents

Tasks are tracked in Linear, which is the source of truth for issues.

## License

[MIT](LICENSE)
