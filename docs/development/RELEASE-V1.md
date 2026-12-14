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

*To be recorded:* links to green runs of every required check on the release branch.
REA-102 recorded Actions as disabled with a billing/spending-limit failure before
any step ran; its local equivalents are recorded in that pull request. On
2026-12-14 REA-104 read `actions/permissions` again: `enabled: true`. The latest
two runs were still failures ([48789697161](https://github.com/readyindeed/ai-interview/actions/runs/48789697161),
[48787067371](https://github.com/readyindeed/ai-interview/actions/runs/48787067371)).
Repository-level permission does not enable each workflow: the subsequent
REA-104 check of `actions/workflows/ci.yml` returned `state: disabled_manually`.
PR #120 reports no checks. Workflow settings were not changed. Required checks
remain blocked until humans restore the workflow and it passes; local results
do not replace this release gate.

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
| 2026-12-14 | macOS 27.0.1 (arm64) | Docker 25.0.3 / Compose v2.24.5-desktop.1 | `219de47` (branch `REA-102`) | Pass | Run by an agent (REA-102), scripted from `docs/install.md`; see below |

**2026-12-14 run (REA-102).** What was run, and how it differed from a person following the document:

* A local `git clone --branch REA-102` of the commit above into an empty scratch folder named `rea102-fresh-install` (the branch was not pushed yet), not a clone from GitHub.
* `.env` from `.env.example` with a generated password and `APP_LLM_ADAPTER=fake`. Port 8000 was taken by the developer's own install, so the port step of `docs/troubleshooting.md` was followed (port 18180). No provider key was set.
* `docker compose up --build -d`: `migrate` exited 0, `db` and `app` running, `/api/ready` ready, the app's `index.html` served, both providers in fake mode (`key_required: false`). The page was checked over HTTP, not in a browser.
* One session (`url-shortener`, `openai`) and one turn through the API, as the frontend sends them: the turn completed (2 messages). After `docker compose down` and `docker compose up -d` the session, its messages and its turn were unchanged, and it was listed in the history.
* Backup with the Bash commands of `docs/install.md`, writing to a scratch folder instead of `~/ai-interview-backups`: the volume came from the running `db` container, PG_VERSION 18 was checked, and the archive was written with mode 600. A backup of a missing volume name was refused without writing an archive.
* Restore with the Bash commands of `docs/install.md` into a new project `rea102-fresh-install-restore` on port 18181: archive check, new empty volume, unpack, `/api/ready` ready, the same session with the same messages and turn. A second unpack into the now non-empty volume was refused. The original install and its volume were unchanged throughout. The switch step (`COMPOSE_PROJECT_NAME`) was not run.
* Uninstall of both projects with `docker compose down -v --rmi local`: no volume, container or project of either was left. Nothing else on the machine was touched.
* No problems in `docs/install.md` were found. **Not run:** the PowerShell commands (no Windows machine), a browser session, a real provider key.

## Provider smoke runs and verified configurations

V1 supports the OpenAI and Baseten provider families. This is the intended
scope, not a blanket model compatibility claim. Anthropic and Gemini follow
in M07a (V1.1); V1 has no voice dependency.

| Provider | Prepared default (Fast = Balanced = Quality) | Smoke approval / evidence | Verified configurations |
|---|---|---|---|
| OpenAI | `gpt-5.4-mini` | [not approved; moved to M07a / REA-151](experiments/M07-smoke-openai.md) | None from release smoke |
| Baseten | `deepseek-ai/DeepSeek-V4.1-Flash-1017` | [all phases/report completed; tool evidence blocked](experiments/M07-smoke-baseten.md) | None promoted from release smoke |

Both records list all seven capability verdicts. Baseten's completed
url-shortener case and the interrupted chat-messaging case are accounted for in
its smoke record. No capability is promoted: existing YAML retains historical
experiment evidence and unverified status. Further paid work needs new approval.

**REA-168 (2026-12-14).** A separate, bounded phase-aligned
Baseten/url-shortener smoke was prepared, tested keyless and then run once with
fresh developer approval; see the
[mechanism, evidence limits and run gate](experiments/M07-smoke-baseten.md#rea-168-bounded-phase-aligned-preparation-2026-12-14).
It keeps original candidate answers and the checklist, reuses backend-owned
phase exits, and adds evidence-free fillers within existing limits (45 turns;
711 provider attempts including retries maximum). Its live run reached all six
phases in 17 turns, completed normally (`full`, no early finish) and completed
the explicitly requested report: CLI session checks passed, 1/1. All ten scripted
answers and seven fillers ran in their actual phase. HLD exited on
`candidate_request` after the model interpreted a filler as a move-on request;
all other exits were `coverage_met`, with no unmet items recorded. This is not a
checklist calibration pass; HLD depth and filler interpretation remain open.
All three tools stayed **not exercised** despite offered-tool metadata confirming
capacity (1 tool), HLD (1) and Deep Dive (3) opportunities. Spontaneous selection
remains unexplained. No tool result/finalization path or capability promotion is
established by the CLI pass; provider/release decisions remain human-only.

Run `20261214T143436231644Z-m07-session-smoke-aligned-baseten-live` used 46 of its
711 allowed attempts, 235451 input / 32183 output tokens and USD 0.074675 estimated;
zero retries, rate limits, provider errors or unknown-cost attempts. Median turn
execution was 7277.8 ms, response provider TTFT 951.0 ms; report took 32149.1 ms.
All 156 traces were deleted, zero remaining confirmed independently in PostgreSQL;
the disposable DB was removed. Cumulative recorded REA-104/REA-168 exposure is
121 attempts / USD 0.178512 estimated, including the earlier interrupted case.
No judge ran; one dev observation does not establish repeatability or semantic
quality. This approval is consumed; any further paid run needs fresh approval.
PR #120 is merged; GitHub `ci.yml` remains `disabled_manually`, independently
blocking the release gate.

**Developer amendment, 2026-12-14:** OpenAI paid smoke moved to M07a / REA-151.
REA-104 runs Baseten only. OpenAI's adapter remains in V1, with full-session
and report smoke evidence explicitly missing. No OpenAI call was started.

**Scenario correction, 2026-12-14:** paid smoke for scenarios other than
`url-shortener` belongs to M07a / REA-151. The broader Baseten run was interrupted
after 30 url-shortener and 15 chat-messaging attempts (USD 0.063095 estimated
total). Zero live-session debug traces remain. The url-shortener report completed,
but all phases were not reached and no target tool was exercised. No compatibility
promotion or release acceptance is implied. The Baseten experiment explicitly
selects `url-shortener-smoke`. The developer subsequently approved one rerun
after strengthening its two capacity messages; see the result below. Other
scenario fake cases remain unchanged. No further paid run is authorized.

**Approved rerun, 2026-12-14:** capacity now exited on `coverage_met`, but
high-level design remained on `redirect-path` while asking about replica lag.
Deep Dive and Wrap-up still never ran; all tools were not exercised. The explicit
early finish/report completed, but `all_phases_reached` failed (0/1 case passed).
The rerun used 30 attempts, USD 0.040742 estimated, no retry/provider error and
92 deleted / zero remaining traces. No capability promotion or release acceptance.

## Known limits

* **Unverified capabilities:** release smoke has verified none of structured
  output, tool calling, tools with structured output, streaming, streaming usage,
  known cost or parallel tool calls for either default configuration. Missing
  YAML entries resolve through metadata or to unknown; they are not implicitly
  verified. See the provider records above. No claim extends to other models.
* **Baseten tools:** [M05](experiments/M05-tools.md) observed no automatic tool
  calls in 36 tool-phase runs; held-out selection recall was also zero. Tools,
  their arguments and finalization remain unexercised in that live configuration.
  The shipping decision belongs to humans; no prompt/model tuning is included here.
* **Decision output:** [REA-158](experiments/M07-decision-output-limit.md) raised
  the output limit and context reserve to 2,048; 46 component decisions had no
  truncation. This does not establish a full-session truncation rate. Historical
  1,024-token failures remain historical evidence, not the current limit.
* **Scenario checklists:** [partial calibration](experiments/M07-scenario-calibration.md)
  measured 58 of 108 phase exits: 55 matched, three mismatched, 50 unmeasured.
  Notification-system, web-crawler and url-shortener had mismatches. REA-157 and
  its scenario sub-issues (REA-159–REA-167) continue calibration in M07a; do not
  treat schema/content lint or fake smoke success as calibration.
* **Rubrics and coverage:** human-label rubric calibration for the eight new
  scenarios is pending (REA-155). Held-out decision cases cover url-shortener
  only; expansion is REA-156. Both follow in M07a.
* **Held-out quality:** [M07 review](experiments/M07-heldout-review.md) records
  five approved Baseten runs, not OpenAI evidence. Known limits include zero
  tool recall, the coverage-met advance interpretation, report injection status,
  missing blind report labels and semantic judges, and fact-pack digit paraphrases.
  One sample per case does not establish repeatability. Earlier reply phase drift
  in [M02](experiments/M02-decision-first.md) remains relevant when reviewing replies.
* **Smoke result and limits:** the initial fixed script got ahead of capacity.
  The approved capacity-message change resolved that phase's observed gap in one
  rerun; now design follow-up about replica lag holds `redirect-path` unmet and
  later-phase messages are consumed in high-level design. Whether that follow-up
  belongs in high-level design or Deep Dive is a human interpretation decision.
  [Analysis and measurements](experiments/M07-smoke-baseten.md) distinguish
  successful calls/report from failed all-phase coverage. Further script or
  phase-aligned policy changes need a decision, not relaxed checks or forced phases.
* **Cost and latency:** observed Baseten cost is USD 0.045741 for url-shortener
  plus USD 0.017354 for interrupted chat-messaging, and USD 0.040742 for the
  approved rerun (**USD 0.103837 total**, 75 attempts, estimated). The first CLI
  artifact omits the interrupted case, whose cost is separately accounted for.
  TTFT, turn and report timings for both completed URL cases are in the smoke
  record. One sample per configuration with different cache use is not causal
  comparison. OpenAI remains unmeasured; no successful six-phase Baseten session
  was established. Unknown values stay separate.
* **Security and licensing:** [SECURITY.md](../../SECURITY.md) defines the local
  threat model and its limits. The [audit](third-party-licenses.md) and
  [exceptions](license-exceptions.md) record the filelock fix, four accepted
  orjson advisories, regex exception and psycopg bundled licenses. Native libraries
  are outside package audit coverage; built-bundle redistribution needs a separate
  review. Browser key-field behavior beyond the recorded Chrome check is unverified.
* **Install and CI:** the recorded fresh install above used macOS, a local clone
  and HTTP checks; Windows install commands and a manual browser install were not
  exercised. Current-branch required CI results remain pending as stated above.

## Release decision

*Humans only.*
