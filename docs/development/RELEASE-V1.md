# V1 release record

The evidence the V1 release decision rests on (M07 Technical Decisions D12, D13, A9). V1 is distributed as source only: GitHub plus Docker Compose, no images, packages, CD or public deployment.

**Humans record the release decision here; agents do not sign it.** Sections marked for REA-104 are filled by the provider smoke runs and the release gate (M07-T10).

## Required CI checks

Every job of `.github/workflows/ci.yml` is a required check for `main`. A human sets them as branch protection in the repository settings; no agent changes repository settings. `tests/unit/test_release_docs.py` fails if this list and the workflow's jobs differ.

| Check | What it proves | Added in |
|---|---|---|
| `backend` | Ruff, format, strict mypy, spike lockfiles, every unit and integration test (provider contracts, content validation, security, redaction and outbound tests included) | M00 |
| `migrations` | Upgrade, no-op upgrade, downgrade to base, upgrade again on a fresh database | M00 |
| `frontend` | ESLint, Prettier, `tsc`, Vitest, production build | M00 |
| `compose-smoke` | The Compose install: loopback-only port, no database port, health and readiness, fake mode, a session that survives `docker compose down` and `up`, a row that survives a database restart, clean teardown | M00, REA-99, REA-102 |
| `e2e` | Playwright keyless flows against the smoke stack: status page, interview, structured phases, canvas, a complete session with tools, finish, report, history and the Execution Inspector | M00, REA-38, REA-88, REA-93 |
| `evals-keyless` | `python -m evals validate` and one fake-provider eval run on a migrated database | REA-97 |
| `audit` | `scripts/audit.sh`: Python and npm advisories, license allowlist with recorded exceptions, on the runtime dependency tree ([third-party-licenses.md](third-party-licenses.md#release-audit-gate-m07-t09-rea-102)) | REA-102 |

No job uses a secret, publishes an image or deploys; `tests/unit/test_ci_workflow.py` checks the workflow and the scripts it runs for that.

### Local equivalents

| CI jobs | Local command |
|---|---|
| `backend`, `migrations`, `evals-keyless`, `frontend` | `scripts/ci-local.sh` |
| `audit` | `scripts/audit.sh` (separate: it asks advisory databases, so its result can change without a code change) |
| `compose-smoke` | `scripts/compose-smoke.sh` |
| `e2e` | `scripts/e2e-smoke.sh` |

### CI runs on the release branch

*To be recorded:* links to green runs of every required check on the release branch. As of 2026-12-14 none exist: GitHub Actions is disabled for the repository and its last run failed to start because of the account's billing or spending limit, before any step ran (REA-102). The local equivalents above were run instead; their results are in the REA-102 pull request. This item stays open until a human restores Actions and the runs are green.

## Fresh install check

A manual check that someone with a fresh clone can install and run V1 from [`docs/install.md`](../install.md) alone. Run it on a clean directory, ideally on a machine (or OS) not used for development, and add a row to the results below.

1. Use a new, empty directory. Do not reuse an existing checkout, `.env` or Compose project: the clone's folder name becomes the Compose project name, so give it a name no other install on the machine uses. If port 8000 is taken (for example by your own install), follow the port step of [troubleshooting](../troubleshooting.md#port-8000-is-already-in-use).
2. `git clone` the release branch (or tag) and follow `docs/install.md` exactly, step by step, without extra knowledge. Note every place where the document was wrong, unclear or incomplete.
3. Use a generated, throwaway `POSTGRES_PASSWORD`, no real provider key, and set `APP_LLM_ADAPTER=fake` in `.env` (install.md, "Trying the app without a key").
4. Open the app, start one session, send a turn, and see the scripted answer.
5. Stop with `docker compose down`, start with `docker compose up -d`, and check that the session is still there (history).
6. Optional: run the backup and the restore of install.md on this install. The restore goes into a new project on another port and is checked there; use project and port names that nothing else on the machine uses.
7. Remove the install with the uninstall command of install.md and delete the directory.
8. Record the date, OS, Docker and Compose versions, the commit, the result and any doc problems.

## Fresh install results

| Date | OS | Docker / Compose | Commit | Result | Notes |
|---|---|---|---|---|---|

## Provider smoke runs and verified configurations

*REA-104 (M07-T10).* One approved smoke run per V1 provider (`openai`, `baseten`), the verified configurations and the capability verdicts.

## Known limits

*REA-104 and human review.* Including the A14 limits (scenario checklist calibration, rubric calibration of the new scenarios, held-out decision cases).

## Release decision

*Humans only.*
