# AI Interview Platform

A local-first, open-source system design interview simulator. It runs on your own machine with Docker Compose, and you bring your own LLM provider key.

## Status

**Work in progress.** The milestones are built one after another; each [milestone document](docs/development/milestones/) records what was built and its human review status. Reports are built in M06 (human review pending); voice arrives in a later milestone (see the [roadmap](docs/development/ROADMAP.md)).

## Prerequisites

- [Docker](https://docs.docker.com/get-docker/) with Docker Compose v2 (`docker compose version`)
- [uv](https://docs.astral.sh/uv/) 0.13.x, for backend development and tests. It installs and manages Python 3.14 for you.
- Node.js 26 (see `.nvmrc`), for frontend development and tests. `npm ci` warns (`EBADENGINE`) on other versions.
- For the scripts in `scripts/` (tests, CI checks, smoke tests):
  - **Bash.** On Windows, use Git Bash (it comes with [Git for Windows](https://git-scm.com/download/win)) and run the commands from it; PowerShell and `cmd` cannot run `.sh` files. Git Bash also brings `awk`, `sed` and the other standard tools the scripts use.
  - **curl**, used by `scripts/compose-smoke.sh` and `scripts/e2e-smoke.sh`. Git Bash, macOS and most Linux distributions include it.
  - **A system Python 3 on `PATH`, as `python3` or `python`**, used by the smoke scripts for small helpers (a generated password, JSON checks). The scripts look only for these two names; the Python that uv manages for the project is not on `PATH` under them, so it does not count. Check with `python3 --version` or `python --version`. On Windows, the `python3` from the Microsoft Store alias does not work unless Python is really installed; the scripts then try `python`.

To only run the app, Docker is enough.

## Quick start

```bash
cp .env.example .env      # then set POSTGRES_PASSWORD in .env
docker compose up --build -d
```

**Choose a URL-safe password.** `POSTGRES_PASSWORD` goes into a database URL, so use only letters, digits, `_` and `-`.

Open `http://127.0.0.1:8000`. The status page should show "API OK" and "Database OK".

Compose builds the image from source and starts three services:

- `db`: PostgreSQL 18, with its data in the `pgdata` volume. Its port is not published.
- `migrate`: runs `alembic upgrade head` and creates the report checkpointer's tables (`python -m app.reports.setup_checkpointer`) once, then exits.
- `app`: starts only after `migrate` succeeds, and is published on `127.0.0.1` only.

Logs: `docker compose logs -f app`. Each service keeps at most 3 log files of 10 MB.

## Stop vs delete

```bash
docker compose down       # stops the app; your data stays in the pgdata volume
```

> [!WARNING]
> `docker compose down -v` **deletes the database volume and all interview data.** Use it only when you want to start from an empty database.

## Development mode

The backend runs in a container with hot reload, and the frontend runs on your machine:

```bash
docker compose -f compose.yaml -f compose.dev.yaml up --build -d
npm --prefix frontend ci               # once
npm --prefix frontend run dev          # then open http://127.0.0.1:5173
```

The override bind-mounts `backend/` into the container and runs uvicorn with `--reload` and `APP_ENV=development`. The app serves no frontend; Vite serves it on `127.0.0.1:5173` and forwards `/api` to `127.0.0.1:8000`. The database port stays unpublished.

To run the API directly on your machine instead, against a database you provide (the URL must use the `postgresql+asyncpg` driver):

```bash
uv sync --locked
APP_DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/db uv run uvicorn app.main:app --host 127.0.0.1 --no-access-log --timeout-graceful-shutdown 5
```

On a Windows host, add `--loop asyncio:SelectorEventLoop`: the report checkpointer uses psycopg, whose async mode does not run on Windows' default event loop. Docker Compose is not affected.

Settings come from `APP_*` environment variables: `APP_ENV`, `APP_DATABASE_URL`, `APP_ALLOWED_HOSTS`, `APP_ALLOWED_ORIGINS`, `APP_LOG_LEVEL`, `APP_STATIC_DIR`, and for the LLM `APP_LLM_ADAPTER`, `APP_OPENAI_MODEL`, `APP_BASETEN_MODEL`, `APP_OPENAI_API_KEY` and `APP_BASETEN_API_KEY` (see `.env.example`). Provider keys are optional here: a key entered in the app is kept only in memory and takes precedence. `APP_STATIC_DIR` points at a built `frontend/dist`; the image sets it, and in development it stays unset. Lists are JSON, for example `APP_ALLOWED_ORIGINS='["http://127.0.0.1:8000"]'`.

`.env` holds plaintext secrets. Never commit it. The app masks the secrets it has loaded in its logs; [SECURITY.md](SECURITY.md) lists exactly what is masked and what is not.

## Tests and checks

Run everything CI runs for the backend, the migrations and the frontend with one command:

```bash
scripts/ci-local.sh
```

It starts the disposable test database if it is not running (and stops it again afterwards), and stops at the first failing check. CI (`.github/workflows/ci.yml`) runs on every pull request and on pushes to `main`. It needs no provider keys and makes no paid LLM calls. Its jobs are `backend`, `migrations`, `frontend`, `compose-smoke` and `e2e`.

### Backend

```bash
uv sync --locked          # create .venv with Python 3.14 and the dev tools
uv run ruff check         # lint
uv run ruff format --check
uv run mypy               # strict type check of backend/app
uv run pytest tests/unit  # unit tests: no database, no network, no provider keys
```

Integration tests run against a disposable PostgreSQL container: `postgres:18-trixie`, data in memory (tmpfs), no volume, published on `127.0.0.1:55432` only. They never use your own database.

```bash
scripts/test-db.sh start   # starts ready-indeed-test-db and prints the URL to export
export APP_TEST_DATABASE_URL=postgresql+asyncpg://app_test:app_test@127.0.0.1:55432/app_test
uv run pytest tests/integration
scripts/test-db.sh stop    # removes the container and its data
```

Without `APP_TEST_DATABASE_URL` the integration tests fail with a message; they never skip. They also refuse to run against any database not named `app_test`.

You can also run the unit tests inside the development container, without installing Python locally. The image contains only the backend, so the command also mounts, read-only, what the unit tests check besides it:

```bash
docker compose -f compose.yaml -f compose.dev.yaml run --rm --no-deps \
  -v ./tests:/app/tests \
  -v ./scripts:/app/scripts:ro \
  -v ./.github:/app/.github:ro \
  -v ./Dockerfile:/app/Dockerfile:ro \
  app pytest tests/unit
```

The line-ending and script-mode tests are skipped there, because the container has no git checkout.

### Frontend

Run these in `frontend/`:

```bash
npm ci                  # install exactly from package-lock.json
npm run lint            # ESLint
npm run format:check    # Prettier
npm run typecheck       # tsc -b
npm test                # Vitest unit tests (no backend needed)
npm run build           # production build into frontend/dist
```

### Compose smoke test and browser test

```bash
scripts/compose-smoke.sh                            # the whole install, end to end
(cd frontend && npx playwright install chromium)    # once, for the browser test
scripts/e2e-smoke.sh                                # Playwright test of the status page
```

`scripts/compose-smoke.sh` checks:

- the effective config: app on loopback only, no database port
- health, readiness and the built frontend
- a JSON 404 for unknown API paths
- the fake LLM adapter: no provider needs a key
- a database row that survives a database restart

Both scripts use their own Compose project (`ready-indeed-smoke`), port 18000, a generated password and the fake LLM adapter (`APP_LLM_ADAPTER=fake`, so no provider is ever called). They never read your `.env`, and ignore `POSTGRES_*` and `APP_*` variables exported in your shell. They remove their containers and volumes when they finish, also on failure; a teardown that fails or leaves anything behind fails the run. Their images stay, so the next run builds faster.

The Playwright test checks that the status page shows API and database OK and requests nothing outside its own origin. Set `E2E_BASE_URL` to run `npx playwright test` against another running instance.

## Migrations

The app never migrates the database itself. In Compose, the one-shot `migrate` service runs `alembic upgrade head` and then creates the tables of the report workflow's checkpointer (LangGraph's own; Alembic never touches them) before `app` starts, so `docker compose up --build -d` also applies new migrations after a `git pull`.

Outside Compose, run both yourself. They read the database URL from `APP_DATABASE_URL`, not from `alembic.ini`, and both are safe to run again:

```bash
APP_DATABASE_URL=<url> uv run alembic upgrade head
APP_DATABASE_URL=<url> uv run python -m app.reports.setup_checkpointer
APP_DATABASE_URL=<url> uv run alembic current
```

Revision files are named `NNNN_short_slug.py`, and the revision id is the file name. History is linear: each revision revises the previous number. Create a new one with an explicit id:

```bash
uv run alembic revision -m "add sessions" --rev-id 0002_add_sessions
```

`scripts/check-migrations.sh` runs a full round trip (upgrade, a no-op second upgrade, downgrade to base, upgrade). It drops every table the migrations own, so point it only at a throwaway database.

## Health URLs

```bash
curl http://127.0.0.1:8000/api/health   # 200 {"status":"ok"}; never touches the database
curl http://127.0.0.1:8000/api/ready    # 200 {"status":"ready"} or 503 {"status":"not_ready"}
```

`/api/ready` answers `ready` only when PostgreSQL responds within 2 seconds **and** the database is at the latest migration. The reason for `not_ready` goes to the server log, never to the response.

## Troubleshooting

- **Port 8000 is already in use.** Set another host port in `.env` and allow its origins too, as `.env.example` shows, then run `docker compose up -d` again and open `http://127.0.0.1:8080`:

  ```bash
  APP_HOST_PORT=8080
  APP_ALLOWED_ORIGINS=["http://127.0.0.1:8080","http://localhost:8080"]
  ```
- **Compose refuses to start: `required variable POSTGRES_PASSWORD is missing a value`.** Copy `.env.example` to `.env` and set `POSTGRES_PASSWORD`.
- **The app does not start after changing the database password.** The password only takes effect when the database is first created. With an existing volume, `migrate` exits with `password authentication failed` and `app` is never started. Read it with `docker compose logs migrate`. Either put the old password back, or change it inside PostgreSQL too.
- **PostgreSQL 18 volume path.** `compose.yaml` mounts `pgdata` at `/var/lib/postgresql`; PostgreSQL 18 keeps its data in a versioned directory below it (`/var/lib/postgresql/18/docker`). Do not change the mount to `/var/lib/postgresql/data`, the layout of older images: the PostgreSQL 18 container then refuses to start and names that path in its log (`docker compose logs db`).
- **The status page shows "Database: Unavailable".** Read the reason in the app log: `docker compose logs app | grep readiness_failed`. The `reason` is one of `db_unreachable`, `db_timeout` or `migration_pending`. For `migration_pending`, check `docker compose logs migrate`.
- **Windows: Prettier fails on files you did not touch, bash scripts fail with `$'\r'`, or `git status` lists many files while `git diff` is empty.** Your clone predates `.gitattributes` and still has CRLF line endings. Check with `git ls-files --eol | grep -E 'w/(crlf|mixed)'`. To fix it, first commit or stash your work (the next command discards uncommitted changes to tracked files), then run `git rm --cached -r -q . && git reset --hard`.
- **`scripts/<name>.sh: Permission denied`.** Run it as `bash scripts/<name>.sh`. Scripts added from Windows need `git add --chmod=+x`; `tests/unit/test_script_modes.py` checks this.

## Design canvas

During an interview you draw your design on a canvas next to the chat:

- **Only you edit it.** The AI can read and discuss your design, but it cannot change it.
- **It saves automatically to the local database**, about a second after you stop editing. Saving never calls a model and never sends the canvas anywhere else.
- **It reaches the model only when you send a message.** The canvas is then frozen for that turn and sent as a short text block of components, connections, labels and notes. Positions, sizes, zoom and screenshots are never sent. In the early phases the model sees only the number of components and connections.

The details are in the [canvas module specification](docs/development/modules/canvas.md).

## Security and privacy

The app is a single-user tool for your own machine:

- It is published on `127.0.0.1` only, and PostgreSQL is not published.
- Host and Origin allowlists and a CSRF policy protect it from other websites in your browser.
- It sends no telemetry and loads no remote assets.

It has no accounts or authentication, and public deployment is not supported. Local programs can still reach it, `.env` stores secrets in plaintext, and once interview text reaches an LLM provider, that provider's policies apply. Read [SECURITY.md](SECURITY.md) for the details, the limits and how to report a vulnerability.

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md): approved architecture decisions (source of truth)
- [AGENTS.md](AGENTS.md): rules for coding agents
- [CONTRIBUTING.md](CONTRIBUTING.md): how we work on changes
- [docs/development/ROADMAP.md](docs/development/ROADMAP.md): milestones and acceptance criteria
- [docs/development/milestones/](docs/development/milestones/): milestone background documents

Tasks are tracked in Linear, which is the source of truth for issues.

## License

[MIT](LICENSE)
