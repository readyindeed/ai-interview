# Security model

This app is a **single-user tool that runs on your own machine**. Its protections are designed for that case and no other.

## What the app does

- **Loopback only.** The Docker Compose setup publishes the app on `127.0.0.1:8000` only and does not publish PostgreSQL. Run the API locally with `--host 127.0.0.1`.
- **Host check.** Requests must name `127.0.0.1` or `localhost` in the `Host` header (any port). Other hosts get `400 invalid_host`. This protects against DNS rebinding.
- **Origin check.** A request with an `Origin` header that is not on the allowlist gets `403 forbidden_origin`, on any method. `Origin: null` is never allowed.
  - Production: `http://127.0.0.1:8000`, `http://localhost:8000`.
  - Development adds the Vite dev server: `http://127.0.0.1:5173`, `http://localhost:5173`.
  - `APP_ALLOWED_HOSTS` and `APP_ALLOWED_ORIGINS` override the defaults. Wildcards are rejected at startup.
- **CSRF policy.** Every method except GET, HEAD and OPTIONS needs all of the following, or it gets `403 csrf_rejected`:
  - an allowed `Origin` header
  - `X-App-Request: 1`
  - `Content-Type: application/json` when there is a body

  Every state-changing request from the frontend must send them, and so must other clients such as curl or scripts. M00 has no state-changing endpoint yet.
- **No CORS.** The app sends no CORS headers, so other websites cannot read its responses.
- **Security headers** on every response: `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and a strict `Content-Security-Policy` (scripts, styles and images from the app itself, plus `data:` images; no framing).

## What it does not protect against

- **Binding to localhost is not authentication.** There are no accounts or passwords.
- **Other processes on your machine can reach the app.** Any local program or user can call the API directly, without a browser, and set any header it likes. The Host, Origin and CSRF checks stop other *websites* in your browser. They do not stop local software.
- **Public deployment is unsupported.** Do not expose the app on a network interface, a reverse proxy or the internet. Nothing in it is built for that.
- **`.env` holds plaintext secrets.** API keys and the database password in `.env` are stored unencrypted. Protect the file with your operating system's permissions and never commit it.
- **The outbound guard is a regression test, not a sandbox.** The test suite fails when code tries to connect to a non-loopback address. This catches mistakes in our code. It does not stop a faulty or malicious dependency at runtime, and it does not see every way a program can open a connection (for example, native extensions or DNS lookups).
- **Provider retention is outside local control.** Once interview text is sent to an LLM provider, that provider's policies govern it.


## Supply chain: LLM packages

The LLM stack (litellm and the LangChain/LangGraph family) is a supply-chain risk: litellm has had malicious releases on PyPI. The rules, from M00 Technical Decisions D10:

- **Exact pins.** litellm and the LangChain family get exact `==` pins in `pyproject.toml`, not ranges. `uv.lock` records every package with `sha256` hashes, and installs always use `uv sync --locked`.
- **Reviewed versions only.** A litellm version must be reviewed and at least 7 days old. A younger release is allowed only as a recorded exception, for example to fix a published advisory; litellm 1.111.0 is such an exception (GHSA-w5h5-479w-p5hx).
- **Known malicious releases are banned:** litellm 1.107.0, 1.82.7 and 1.82.8 must never be installed.
- **Offline by default.** Code that uses litellm must set its offline variables (local cost map, no update check) before the first import, turn LangSmith tracing off and keep callback lists empty. In the app this happens in `backend/app/llm/offline.py`, called by the only module that imports litellm (`backend/app/llm/adapters/litellm_common.py`). It also points `CUSTOM_TIKTOKEN_CACHE_DIR` at a temporary copy of litellm's bundled tokenizer files, each checked against tiktoken's sha256, so tiktoken never downloads them (on Windows the wheel ships them with CRLF line endings, REA-109). If a file does not verify, the import fails instead of downloading.
- **Not in the app yet.** In M00 these packages live only in the isolated spike project ([`spikes/llm-compat/`](spikes/llm-compat/), findings in [`docs/development/experiments/M00-llm-dependency-spike.md`](docs/development/experiments/M00-llm-dependency-spike.md)). They enter the app manifest in M01, after the pin set is approved.

## Reporting a vulnerability

Please report security problems privately, not in a public issue.

- **Contact:** email the maintainers at zahidtokur@gmail.com and kemalayhan013@gmail.com.
- Include what you found, how to reproduce it and the affected commit or version.

This is a volunteer project without a support contract or a fixed response time. Remember that the app is meant to run on your own machine only; reports about public deployments are out of scope.
