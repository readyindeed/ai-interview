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
```

Copy `.env.example` to `.env` and replace the placeholders. `.env` holds plaintext secrets. Never commit it.

Running the app, the frontend, the database and the tests is documented as each part lands.

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md): approved architecture decisions (source of truth)
- [AGENTS.md](AGENTS.md): rules for coding agents
- [docs/development/ROADMAP.md](docs/development/ROADMAP.md): milestones and acceptance criteria
- [docs/development/milestones/](docs/development/milestones/): milestone background documents

Tasks are tracked in Linear, which is the source of truth for issues.

## License

[MIT](LICENSE)
