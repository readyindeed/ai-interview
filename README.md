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

Start the API on your machine (the database URL is not used yet; readiness reports `not_ready` until persistence lands):

```bash
APP_DATABASE_URL=postgresql+asyncpg://user:pass@localhost/db uv run uvicorn app.main:app --host 127.0.0.1
curl http://127.0.0.1:8000/api/health   # {"status":"ok"}
curl http://127.0.0.1:8000/api/ready    # 503 {"status":"not_ready"}
```

Settings come from `APP_*` environment variables (`APP_ENV`, `APP_DATABASE_URL`, `APP_ALLOWED_HOSTS`, `APP_ALLOWED_ORIGINS`, `APP_LOG_LEVEL`). Lists are JSON, for example `APP_ALLOWED_ORIGINS='["http://127.0.0.1:8000"]'`.

Copy `.env.example` to `.env` and replace the placeholders. `.env` holds plaintext secrets. Never commit it.

The database, Docker Compose, the frontend and the integration tests are documented as each part lands.

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md): approved architecture decisions (source of truth)
- [AGENTS.md](AGENTS.md): rules for coding agents
- [docs/development/ROADMAP.md](docs/development/ROADMAP.md): milestones and acceptance criteria
- [docs/development/milestones/](docs/development/milestones/): milestone background documents

Tasks are tracked in Linear, which is the source of truth for issues.

## License

[MIT](LICENSE)
