# Contributing

This project is built by a small team that reviews every change. Tasks live in Linear; [ARCHITECTURE.md](ARCHITECTURE.md) holds the approved decisions, and [AGENTS.md](AGENTS.md) the rules for coding agents.

## One branch per issue

- Branch from an up-to-date `main` and name the branch after the Linear issue ID: `REA-<n>`, for example `REA-14`.
- Start every commit subject with the issue ID: `REA-14: keyless CI on GitHub Actions`.
- Never commit directly to `main`.

## Small pull requests, human review

- Keep a pull request to one issue and one coherent change.
- Every pull request needs a human review and green CI before it is merged. Merging moves the Linear issue to Done.
- Changes to approved decisions (dependencies, schema, API contracts, prompts, provider policy) need approval first; record the decision in the milestone's "Technical Decisions" document in Linear.

## Before you open a pull request

```bash
scripts/ci-local.sh
```

It runs the backend, migration and frontend checks that CI runs. Run `scripts/compose-smoke.sh` and `scripts/e2e-smoke.sh` too when you change the Compose setup, the image or the frontend.

On Windows, add new shell scripts with `git add --chmod=+x scripts/<name>.sh`, or they will not be executable on Linux and macOS.

## No paid calls without approval

CI and the test suite run without provider keys, using fake adapters. Do not start real LLM calls or evaluation runs without explicit approval for that run, and never commit keys or `.env`.

## Handoff

Describe every pull request (and its Linear handoff comment) with the format from [AGENTS.md](AGENTS.md) §11:

- **Summary**
- **Changed files**
- **Architecture impact**
- **Validation performed and results**: only checks that actually ran, with failures and skips
- **Evaluation and cost status**, for AI changes
- **Open issues and approvals required**
