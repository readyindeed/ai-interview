# Security model

This app is a **single-user tool that runs on your own machine**. Its protections are designed for that case and no other: one person, one machine, a browser on the same machine, and LLM providers the user chose. There are no accounts and no authentication.

Each statement below is backed by the keyless test suite (M07 Technical Decisions D11, REA-99) unless it says otherwise. The tests are regression checks: they show what the code does in the cases they run, not that no other case exists.

## What the app does

- **Loopback only.** The Docker Compose setup publishes the app on `127.0.0.1:8000` only and does not publish PostgreSQL. `scripts/compose-smoke.sh` checks this in the effective `docker compose config`, for the default install and for its own project. Run the API locally with `--host 127.0.0.1`.
- **Host check.** Requests must name `127.0.0.1` or `localhost` in the `Host` header (any port). Other hosts get `400 invalid_host`. This protects against DNS rebinding.
- **Origin check.** A request with an `Origin` header that is not on the allowlist gets `403 forbidden_origin`, on any method. `Origin: null` is never allowed.
  - Production: `http://127.0.0.1:8000`, `http://localhost:8000`.
  - Development adds the Vite dev server: `http://127.0.0.1:5173`, `http://localhost:5173`.
  - `APP_ALLOWED_HOSTS` and `APP_ALLOWED_ORIGINS` override the defaults. Wildcards are rejected at startup.
- **CSRF policy.** Every method except GET, HEAD and OPTIONS needs all of the following, or it gets `403 csrf_rejected`:
  - an allowed `Origin` header
  - `X-App-Request: 1`
  - `Content-Type: application/json` when there is a body

  Every state-changing request from the frontend must send them, and so must other clients such as curl or scripts. `tests/unit/test_security.py` lists every route of the app when it runs, so a new route cannot escape: each state-changing route is checked with a foreign `Origin`, `Origin: null`, no `Origin`, no `X-App-Request` and a non-JSON body, and every route (the frontend's paths too) with a foreign `Host`.
- **No CORS.** The app sends no CORS headers, so other websites cannot read its responses.
- **Provider keys stay in the backend.** A key entered in the app (`PUT /api/settings/providers/{provider}/key`) is kept only in the app's process memory: it is not written to the database, to files, to browser storage or to the process environment, and it is gone after a restart. A key in `.env` (`APP_OPENAI_API_KEY`, `APP_BASETEN_API_KEY`) is used when no key was entered in the app. The API reports only whether a key is configured and where it comes from (`memory` or `env`), never the key or any part of it. Entering a key makes no network call; the key is checked only by its format (20 to 512 printable ASCII characters, no spaces). A key in `.env` or the environment gets the same check: a malformed one, such as a key with a trailing line break from copying, stops the app at startup with an error that names the variable, not the value. A key is never trimmed or repaired.
- **Log redaction.** Every log line passes one redaction step before it is written, including formatted exceptions and tracebacks (chained ones too). This includes the loggers of uvicorn, SQLAlchemy, Alembic and LiteLLM: their own handlers are removed so that they write only through this step, and LiteLLM's loggers are kept at WARNING and above, because its debug lines can contain request payloads. It masks:
  - values under sensitive field names (`authorization`, `cookie`, `api_key`, `apikey`, `password`, `secret`, `token`, `database_url`, `baseten`, matched anywhere in the name, case-insensitively);
  - the exact value of every secret the app has loaded: the database URL and its password (in `user:password@` or `?password=`; as written, as SQLAlchemy decodes it for the driver, and percent-decoded), the provider keys from `.env`, and keys entered in the app while they are set;
  - strings that look like OpenAI keys (`sk-` followed by at least 16 letters, digits, `_` or `-`); a Baseten key has no such pattern and is masked by its exact value only;
  - passwords in URLs (`scheme://user:***@host`).
- **Keys stay out of stored data and responses.** A keyless test (`tests/integration/test_redaction_sweep.py`) loads synthetic keys for each provider from the settings and through the key endpoint, makes a provider error and an unhandled library exception quote them, and runs failed, retried, cancelled and completed turns, a whole session with a report, and a failed report job, with debug tracing on. The keys do not appear in the app's stdout log, in any response body (errors, SSE events, the inspector, settings, traces) or in any row of any database table, including the report checkpoint tables. This holds because errors are stored and shown as fixed messages and codes: an unexpected exception is logged by its type only, never its text.
- **Security headers** on every response: `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and a strict `Content-Security-Policy` (scripts, styles and images from the app itself, plus `data:` images; no framing).
- **Safe rendering.** Model answers, lessons and report text are rendered as Markdown without raw HTML: scripts, event handlers, inline styles, `javascript:` and other non-web links, and all images are removed, so nothing loads from another site. Canvas labels and your own messages are shown as plain text. The frontend tests feed each of these surfaces hostile text.
- **No unexpected network calls at runtime.** The app connects only to its database and, when you use a provider, to that provider's own host (`api.openai.com` or `inference.baseten.co`), for a turn, a report or a model list you asked for. LiteLLM's model data and tokenizers are read from the installed package, and LiteLLM and LangChain/LangSmith tracing, callbacks and update checks are off. The test suite checks this with an outbound-connection guard: importing and starting the app, and a whole fake session with a report, connect to nothing but the database.
- **The provider key field.** The app never writes the key to browser storage (no cookies, `localStorage` or `sessionStorage`); it sends the key once to the backend and clears the field. The field is a text input masked with the non-standard `-webkit-text-security` style, not a password field, because Chrome offered to save keys from a password field despite `autocomplete="off"`. Only Chrome was checked, by hand: it showed no save prompt and no autocomplete entry after a reload. Whether other browsers, or password managers and autofill extensions, offer to save or remember the value is unverified; in a browser without support for the style, the key may also be visible while you type it.

## What it does not protect against

- **Binding to localhost is not authentication.** There are no accounts or passwords.
- **Other processes on your machine can reach the app.** Any local program or user can call the API directly, without a browser, and set any header it likes. The Host, Origin and CSRF checks stop other *websites* in your browser. They do not stop local software.
- **Public deployment is unsupported.** Do not expose the app on a network interface, a reverse proxy or the internet. Nothing in it is built for that.
- **`.env` holds plaintext secrets.** API keys and the database password in `.env` are stored unencrypted. Protect the file with your operating system's permissions and never commit it. With Docker Compose, keys and the database password are also passed to the container as environment variables, so anyone who can run `docker inspect` on your machine can read them.
- **Redaction covers only what the app knows.** Text a library prints directly instead of logging it is not redacted. A secret the app never loaded (for example a key for another service quoted in an error message) is masked only if it matches a field name or the `sk-` pattern above. A key you deleted in the app is no longer masked in later log lines. Redaction protects the app's own log output; it does not protect process memory, which local administrators and debuggers can read.
- **Application-level isolation is not an OS sandbox.** The Host, Origin and CSRF checks, the redaction step and the offline settings are rules inside the app. They do not restrict what the Python process, its dependencies or anything else on your machine can do.
- **The outbound guard is a regression test, not a sandbox.** The test suite fails when code tries to connect to a non-loopback address. This catches mistakes in our code. It does not stop a faulty or malicious dependency at runtime, and it does not see every way a program can open a connection (for example, native extensions or DNS lookups).
- **Provider retention is outside local control.** Once interview text is sent to an LLM provider, that provider's policies govern it.
- **Build-time downloads are not runtime data flows.** Installing or building the app (`uv sync`, `npm ci`, `docker compose build`) downloads packages and base images from PyPI, npm and Docker Hub. That is separate from what the running app sends: no interview data is part of an install or a build. The same holds for CI and the release audit (`scripts/audit.sh`): `uvx` and `npx` download the pinned audit tools (`pip-audit`, `pip-licenses`, `license-checker-rseidelsohn`), and `pip-audit` and `npm audit` send package names and versions to the PyPI/OSV and npm advisory services. These are build-time network uses by developer tooling, not traffic of the running app.
- **Debug traces store interview text locally.** Debug tracing is off by default. When you turn it on, later turns store their prompts and answers (with keys and authorization headers removed, thinking content dropped) in the `debug_traces` table, unencrypted, until you delete them in the app. Report calls write no traces.
- **The database is not encrypted.** Transcripts, canvas revisions, reports and usage records are stored in plain form in the local PostgreSQL volume, like the traces and checkpoints below.
- **Report checkpoints are kept while a report can still be resumed.** A report job saves its progress in the database tables `checkpoints`, `checkpoint_blobs` and `checkpoint_writes`, so a failed or interrupted job can resume without repeating finished calls. These rows hold criterion results and feedback text written about the candidate (no keys, no database password, no transcript), and for a failed call the error it ended with, as a fixed message. They are deleted when the job completes. The next startup also deletes those of a job that completed or that failed in a way that cannot be resumed. The rows of a job that is still resumable stay until it completes: there is no way to delete a session in this version. Like the rest of the database, they are stored unencrypted.


## Supply chain: LLM packages

The LLM stack (litellm and the LangChain/LangGraph family) is a supply-chain risk: litellm has had malicious releases on PyPI. The rules, from M00 Technical Decisions D10:

- **Exact pins.** litellm and the LangChain family get exact `==` pins in `pyproject.toml`, not ranges. `uv.lock` records every package with `sha256` hashes, and installs always use `uv sync --locked`.
- **Reviewed versions only.** A litellm version must be reviewed and at least 7 days old. A younger release is allowed only as a recorded exception, for example to fix a published advisory; litellm 1.111.0 is such an exception (GHSA-w5h5-479w-p5hx).
- **Known malicious releases are banned:** litellm 1.107.0, 1.82.7 and 1.82.8 must never be installed.
- **Offline by default.** Code that uses litellm must set its offline variables (local cost map, no update check) before the first import, turn LangSmith tracing off and keep callback lists empty. In the app this happens in `backend/app/llm/offline.py`, called by the only module that imports litellm (`backend/app/llm/adapters/litellm_common.py`). It also points `CUSTOM_TIKTOKEN_CACHE_DIR` at a temporary copy of litellm's bundled tokenizer files, each checked against tiktoken's sha256, so tiktoken never downloads them (on Windows the wheel ships them with CRLF line endings, REA-109). If a file does not verify, the import fails instead of downloading.
- **Audited dependencies.** The release audit (REA-99) runs `pip-audit`, `npm audit`, `pip-licenses` and `license-checker-rseidelsohn` as temporary tools; the commands, results and the accepted `orjson` advisories are in [`docs/development/third-party-licenses.md`](docs/development/third-party-licenses.md#audit-m07-t08-rea-99-2026-12-13). `pip-audit` does not see native libraries bundled inside wheels, such as libpq and OpenSSL in `psycopg-binary`.

## Reporting a vulnerability

Please report security problems privately, not in a public issue.

- **Contact:** email the maintainers at zahidtokur@gmail.com and kemalayhan013@gmail.com.
- Include what you found, how to reproduce it and the affected commit or version.

This is a volunteer project without a support contract or a fixed response time. Remember that the app is meant to run on your own machine only; reports about public deployments are out of scope.
