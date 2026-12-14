# Troubleshooting

Problems with a Docker Compose install ([install.md](install.md)) and what to do about them. Run the commands from the cloned folder.

## Where the logs are

```bash
docker compose logs app          # the application (add -f to follow)
docker compose logs migrate      # the one-shot migration service
docker compose logs db           # PostgreSQL
docker compose ps -a             # which services run, and how the others exited
```

The app writes structured JSON lines. It masks the secrets it knows about (see [SECURITY.md](../SECURITY.md)), but logs can still contain interview metadata; look at them before you share them. Each service keeps at most 3 log files of 10 MB.

## Install and startup

### Port 8000 is already in use

`docker compose up` fails with `port is already allocated` or `address already in use`. Another program, or another install of this app, uses port 8000. Pick another port in `.env` and allow its origins too, then start again and open the new address (here `http://127.0.0.1:8080`):

```bash
APP_HOST_PORT=8080
APP_ALLOWED_ORIGINS=["http://127.0.0.1:8080","http://localhost:8080"]
```

```bash
docker compose up -d
```

Without the second line, the app refuses the browser's requests with `403 forbidden_origin`.

### `required variable POSTGRES_PASSWORD is missing a value`

Compose cannot find `.env`, or `POSTGRES_PASSWORD` is empty in it. Copy `.env.example` to `.env` in the cloned folder and set the password.

### `migrate` failed and `app` does not start

`app` starts only after `migrate` exits successfully. `docker compose ps -a` shows `migrate` with a non-zero exit code. Read its log:

```bash
docker compose logs migrate
```

- **`password authentication failed`**: the database volume was created with another password. The password only takes effect when the volume is first created; changing `.env` later does not change it in the database. Put the old password back in `.env`, or change it inside PostgreSQL too.
- **`could not translate host name "db"`** or a connection refused: the database was not ready. Run `docker compose up -d` again; `migrate` waits for the database's health check.
- **A migration error after `git pull`**: run `docker compose up --build -d` so the image has the new migration files. If it still fails, keep the log, restore your [backup](install.md#back-up-and-restore) if needed, and report the error.

After fixing the cause, `docker compose up -d` runs `migrate` again. The migrations are safe to repeat.

### PostgreSQL 18 refuses to start after a volume change

`compose.yaml` mounts `pgdata` at `/var/lib/postgresql`; PostgreSQL 18 keeps its data in a versioned directory below it. Do not change the mount to `/var/lib/postgresql/data`, the layout of older images: the PostgreSQL 18 container then refuses to start and names that path in `docker compose logs db`.

### `/api/ready` answers 503 or the status page shows "Database: Unavailable"

`/api/health` only says that the app process answers. `/api/ready` also checks that PostgreSQL answers within 2 seconds **and** that the database is at the latest migration. The response never says why; the app log does:

```bash
docker compose logs app | grep readiness_failed
```

| `reason` | Meaning | Fix |
|---|---|---|
| `db_unreachable` | The app cannot connect to the database. | `docker compose ps`: is `db` running and healthy? Check `docker compose logs db`. |
| `db_timeout` | The database did not answer within 2 seconds. | Usually a busy or just-restarted machine; try again. If it stays, check `docker compose logs db` and the disk space. |
| `migration_pending` | The database is behind the code. | `docker compose logs migrate`, then `docker compose up -d` (see above). |

### The app does not start after a key was added to `.env`

`app` exits at startup and `docker compose logs app` shows a settings validation error like:

```text
APP_BASETEN_API_KEY must be 20 to 512 printable ASCII characters without spaces. Check it for a line break, a space or another invisible character left over from copying.
```

The key in `.env` (or in your environment) is malformed: a trailing line break or space from copying, an invisible Unicode character, quotes around stray whitespace, or a length outside 20–512. The app does not trim or repair keys, and the error names the variable, never the value. Because the whole settings load fails, a bad key for one provider also blocks the other provider.

Fix it by writing the value again on one line, with nothing around it, or remove it from `.env` and enter the key in the app instead (the app's field trims what you paste). Then run `docker compose up -d`.

## Errors during an interview or a report

When a turn or a report fails, the app shows a message and, where it helps, a button. Each error has a `user_action` that says what to do next; the table lists them. The provider is never switched on your behalf.

| `user_action` | What it means | What to do | Example codes |
|---|---|---|---|
| `configure_key` | The provider has no key, or rejected it. | Open the provider settings and enter a valid key, then retry. | `provider_key_missing`, `provider_auth_failed` |
| `check_provider_account` | The key works, but the account may not use this model or has no quota left. | Check the account, its billing and model access on the provider's website. | `provider_permission_denied`, `provider_quota_exhausted` |
| `wait_and_retry` | The provider is rate limiting requests. | Wait a moment, then press Retry. | `provider_rate_limited` |
| `retry` | A temporary failure: the provider did not answer, the stream broke, or the model's answer was cut off or did not parse. | Press Retry. The turn runs again from your original message and canvas. | `provider_unavailable`, `provider_timeout`, `stream_interrupted`, `decision_invalid`, `decision_truncated`, `response_truncated` |
| `edit_input` | The provider refused the content, or the message is too long for the model. | Rephrase or shorten your message. | `content_policy`, `context_too_large`, `decision_refused` |
| `none` | Retrying the same session will not help. | Read the message. Usually the session's model cannot do what the app needs (`model_capability_missing`, `model_not_found`) or the session's context no longer fits (`context_budget_exceeded`): start a new session, if needed with another model. For `context_window_unknown`, set the model's input window (see [models.md](models.md)). | `model_capability_missing`, `model_not_found`, `context_budget_exceeded`, `context_window_unknown` |

A failed turn is never half-saved: your message and canvas stay, and the interviewer's answer is stored only when the whole turn succeeds. Every attempt that reached the provider, including failed ones, is recorded with its usage and may be billed by the provider.

### Provider rate limits

`provider_rate_limited` means the provider refused because of too many requests or tokens per minute for your account. The app retries a limited number of times on its own before it shows the error; it never retries a reply that had already started to stream. Wait, then retry. If it happens often, check your account's rate limits with the provider. A report makes several calls in parallel, so it reaches a low limit sooner than a turn.

### Warnings about unverified or unknown models

The provider settings and the session header can show warnings such as "structured_output: unverified". They mean that no approved smoke run has confirmed that capability of the model, not that it is broken. The app runs the model anyway. Only a model with a required capability that is `known_incompatible` is refused. [models.md](models.md#capabilities) explains each status.

If a model really lacks a capability, its calls fail with a clear error (for example `decision_invalid`, or `model_capability_missing`); the app never falls back to another model. Start a new session with another model then.

## Windows

- **Bash scripts fail with `$'\r'`, or `git status` lists many changed files while `git diff` is empty.** Your clone has CRLF line endings from before `.gitattributes`. Check with `git ls-files --eol | grep -E 'w/(crlf|mixed)'`. To fix it, first commit or stash your work (the next command discards uncommitted changes to tracked files), then run `git rm --cached -r -q . && git reset --hard`.
- **`scripts/<name>.sh: Permission denied`.** Run it as `bash scripts/<name>.sh` from Git Bash.

## Still stuck

Collect `docker compose ps -a` and the relevant `docker compose logs`, check them for anything private, and open an issue. Report security problems privately, as [SECURITY.md](../SECURITY.md#reporting-a-vulnerability) describes.
