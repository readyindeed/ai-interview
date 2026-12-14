# Install

This guide installs the AI Interview Platform from source on your own machine with Docker Compose. It is a **local, single-user tool**: it runs on `127.0.0.1` only, has no accounts or authentication, and public deployment is not supported. [SECURITY.md](../SECURITY.md) describes what the app protects against and what it does not.

There are no prebuilt images or packages. Compose builds the image from the source you cloned.

## Prerequisites

- **git**, to clone the repository.
- **Docker** with **Docker Compose v2**. Check with `docker compose version`; it must print `v2.x` or later. Docker Desktop includes both on macOS and Windows.
- About 3 GB of free disk space for the images and the build.
- An API key for OpenAI or for the Baseten Model API, if you want real interviews. You can install and look around without one.

On Windows, run the commands below in PowerShell or Git Bash. The commands that differ are shown for both.

## 1. Clone

```bash
git clone https://github.com/readyindeed/ai-interview.git
cd ai-interview
```

Compose names the installation after this folder (here `ai-interview`): its containers, network and data volume (`ai-interview_pgdata`) all start with that name. Run every later command from this folder.

## 2. Create `.env`

```bash
cp .env.example .env
```

Open `.env` and replace `POSTGRES_PASSWORD=change-me` with a password of your own. Use only letters, digits, `_` and `-`: the password becomes part of a database URL.

> [!WARNING]
> `.env` stores secrets in **plain text**: the database password and any API key you put there. Protect it with your operating system's file permissions and never commit it (it is in `.gitignore`).

Everything else in `.env` is optional; `.env.example` explains each setting.

## 3. Build and start

```bash
docker compose up --build -d
```

The first build downloads base images and packages and takes a few minutes. Compose then starts three services:

- `db`: PostgreSQL 18. Its data is in the named volume `pgdata`; its port is not published.
- `migrate`: applies the database migrations and creates the report checkpointer's tables, then exits.
- `app`: starts once `migrate` has succeeded, and is published on `127.0.0.1:8000` only.

Check that everything is up:

```bash
docker compose ps                         # db and app running, migrate exited (0)
curl http://127.0.0.1:8000/api/ready      # {"status":"ready"}
```

## 4. Open the app

Open **http://127.0.0.1:8000** in a browser on the same machine. The status page should show "API OK" and "Database OK".

## 5. Add a provider key

Each interview uses one provider (OpenAI or Baseten) for all its calls. You can give the key in two ways:

- **In the app (recommended).** Open the provider settings and enter the key. It is kept only in the app's memory, never written to disk, and gone after a restart. A key entered in the app takes precedence over one in `.env`.
- **In `.env`.** Set `APP_OPENAI_API_KEY` or `APP_BASETEN_API_KEY`, then run `docker compose up -d` so the app picks it up. The key is then stored in plain text in `.env`, and anyone who can run `docker inspect` on this machine can read it.

A key must be 20 to 512 printable ASCII characters without spaces. A malformed key in `.env` stops the app at startup; see [troubleshooting](troubleshooting.md#the-app-does-not-start-after-a-key-was-added-to-env).

The default models and what the capability warnings mean are in [models.md](models.md). Every interview turn and report calls the provider and is billed by it.

### Trying the app without a key

`APP_LLM_ADAPTER=fake` in `.env` makes the app play scripted answers instead of calling a provider: no key, no network call to a provider, no cost. The interviewer's answers are canned test fixtures, so this mode is only for checking that the installation works. Remove the line (or set `APP_LLM_ADAPTER=litellm`) and run `docker compose up -d` to go back to real providers.

## Stop and start

```bash
docker compose down       # stops and removes the containers; your data stays in the volume
docker compose up -d      # starts again with the same data
```

> [!WARNING]
> `docker compose down -v` **deletes the database volume and all interview data**: transcripts, canvases, reports and usage records. Use it only when you want to start from an empty database.

## Upgrade

```bash
git pull
docker compose up --build -d
```

The rebuild includes the new code, and the `migrate` service applies any new migrations before `app` starts. Your data stays in the volume. Read the release notes or the commit log before upgrading: a migration cannot always be undone, so take a [backup](#back-up-and-restore) first.

## Back up and restore

All the app's data is in the install's PostgreSQL volume (for a clone in `ai-interview`: `ai-interview_pgdata`). A backup copies that whole volume into one compressed file while the database is stopped, using the PostgreSQL image the install already has.

**A backup holds every transcript, canvas and report in plain form.** The commands below write it to a folder in your home directory, `ai-interview-backups`, readable only by you, never into the cloned folder: there it could end up in a `git add` or a Docker build. Store and delete backups like the data itself.

### Back up

The commands do not take the volume name from you: they ask Docker which volume the running `db` service actually uses, because `docker run -v <name>:...` with a mistyped name would silently create a new, empty volume and back that up. They also check that the volume holds a PostgreSQL 18 database before writing anything. Run them from the cloned folder while the app is running.

Bash (macOS, Linux, Git Bash):

```bash
set -e
backup_dir="$HOME/ai-interview-backups"; mkdir -p "$backup_dir"; chmod 700 "$backup_dir"
archive="pgdata-$(date +%Y%m%d-%H%M%S).tgz"
# The volume the running database uses (empty if db is not running).
volume="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql"}}{{.Name}}{{end}}{{end}}' "$(docker compose ps -q db)")"
[ -n "$volume" ] || { echo "db is not running: start it with docker compose up -d"; false; }
echo "backing up volume $volume"
docker compose down
MSYS_NO_PATHCONV=1 docker run --rm \
  -v "$volume":/var/lib/postgresql:ro -v "$backup_dir":/backup \
  postgres:18-trixie sh -c 'umask 077 && [ "$(cat /var/lib/postgresql/18/docker/PG_VERSION)" = 18 ] && tar -C /var/lib/postgresql -czf "/backup/$1" .' sh "$archive"
docker compose up -d
# The archive is readable and holds the database.
MSYS_NO_PATHCONV=1 docker run --rm -v "$backup_dir":/backup:ro postgres:18-trixie \
  tar -xzOf "/backup/$archive" ./18/docker/PG_VERSION
echo "backup: $backup_dir/$archive"
```

The second-to-last command prints `18`. If the volume check fails, nothing is written; the script stops (with `set -e`) and you start the app again with `docker compose up -d`. In an interactive shell, `set -e` closes the shell on an error: paste the block into a new terminal, or into a script file.

PowerShell:

```powershell
$ErrorActionPreference = "Stop"
$backupDir = Join-Path $HOME "ai-interview-backups"; New-Item -ItemType Directory -Force $backupDir | Out-Null
$archive = "pgdata-$(Get-Date -Format yyyyMMdd-HHmmss).tgz"
$db = docker compose ps -q db
if (-not $db) { throw "db is not running: start it with docker compose up -d" }
$volume = docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql"}}{{.Name}}{{end}}{{end}}' $db
if (-not $volume) { throw "no database volume found" }
"backing up volume $volume"
docker compose down
docker run --rm -v "${volume}:/var/lib/postgresql:ro" -v "${backupDir}:/backup" postgres:18-trixie sh -c 'umask 077 && [ "$(cat /var/lib/postgresql/18/docker/PG_VERSION)" = 18 ] && tar -C /var/lib/postgresql -czf "/backup/$1" .' sh $archive
if ($LASTEXITCODE -ne 0) { docker compose up -d; throw "backup failed; nothing was written" }
docker compose up -d
docker run --rm -v "${backupDir}:/backup:ro" postgres:18-trixie tar -xzOf "/backup/$archive" ./18/docker/PG_VERSION
"backup: $backupDir\$archive"
```

`MSYS_NO_PATHCONV=1` stops Git Bash from rewriting the container paths; elsewhere it does nothing.

### Restore

A restore never touches the volume you use now. It goes into a **new Compose project** with its own, empty volume; you check it there on another port, and only then switch to it. Your current data stays as it is the whole time, so a broken or wrong backup costs nothing.

The example uses the project name `ai-interview-restore` and port 8081. Pick a project name that does not exist yet (`docker compose ls -a` does not list it) and a free port. Restore only a backup of this app (made as above, PostgreSQL 18). The database keeps the password it had when the backup was made, so `POSTGRES_PASSWORD` in `.env` must be that password. Set `archive` to the file name the backup printed.

Bash (macOS, Linux, Git Bash), from the cloned folder:

```bash
set -e
backup_dir="$HOME/ai-interview-backups"; archive="pgdata-YYYYMMDD-HHMMSS.tgz"   # your file
# 1. The archive is readable to the end and holds a PostgreSQL 18 database.
MSYS_NO_PATHCONV=1 docker run --rm -v "$backup_dir":/backup:ro postgres:18-trixie \
  sh -c 'tar -tzf "/backup/$1" > /dev/null && [ "$(tar -xzOf "/backup/$1" ./18/docker/PG_VERSION)" = 18 ]' sh "$archive"
# 2. Create the new project's database container and its empty volume; ask Docker for that volume.
docker compose -p ai-interview-restore up --no-start db
volume="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql"}}{{.Name}}{{end}}{{end}}' "$(docker compose -p ai-interview-restore ps -aq db)")"
echo "restoring into volume $volume"
# 3. Unpack into it, refusing a volume that is not empty.
MSYS_NO_PATHCONV=1 docker run --rm -v "$volume":/var/lib/postgresql -v "$backup_dir":/backup:ro \
  postgres:18-trixie sh -c '[ -z "$(ls -A /var/lib/postgresql)" ] && tar -C /var/lib/postgresql -xzf "/backup/$1"' sh "$archive"
# 4. Start it on port 8081 and check it.
APP_HOST_PORT=8081 APP_ALLOWED_ORIGINS='["http://127.0.0.1:8081","http://localhost:8081"]' \
  docker compose -p ai-interview-restore up --build -d --wait
curl http://127.0.0.1:8081/api/ready      # {"status":"ready"}
```

PowerShell, from the cloned folder:

```powershell
$ErrorActionPreference = "Stop"
$backupDir = Join-Path $HOME "ai-interview-backups"; $archive = "pgdata-YYYYMMDD-HHMMSS.tgz"   # your file
# 1. The archive is readable to the end and holds a PostgreSQL 18 database.
docker run --rm -v "${backupDir}:/backup:ro" postgres:18-trixie sh -c 'tar -tzf "/backup/$1" > /dev/null && [ "$(tar -xzOf "/backup/$1" ./18/docker/PG_VERSION)" = 18 ]' sh $archive
if ($LASTEXITCODE -ne 0) { throw "the archive is not a readable PostgreSQL 18 backup" }
# 2. Create the new project's database container and its empty volume; ask Docker for that volume.
docker compose -p ai-interview-restore up --no-start db
$volume = docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql"}}{{.Name}}{{end}}{{end}}' (docker compose -p ai-interview-restore ps -aq db)
"restoring into volume $volume"
# 3. Unpack into it, refusing a volume that is not empty.
docker run --rm -v "${volume}:/var/lib/postgresql" -v "${backupDir}:/backup:ro" postgres:18-trixie sh -c '[ -z "$(ls -A /var/lib/postgresql)" ] && tar -C /var/lib/postgresql -xzf "/backup/$1"' sh $archive
if ($LASTEXITCODE -ne 0) { throw "restore failed: the new volume is not empty, or the archive did not unpack" }
# 4. Start it on port 8081 and check it.
$env:APP_HOST_PORT = "8081"; $env:APP_ALLOWED_ORIGINS = '["http://127.0.0.1:8081","http://localhost:8081"]'
docker compose -p ai-interview-restore up --build -d --wait
Remove-Item Env:APP_HOST_PORT, Env:APP_ALLOWED_ORIGINS
curl.exe http://127.0.0.1:8081/api/ready
```

Then open `http://127.0.0.1:8081` and look at the session history: the sessions of the backup must be there. If anything is wrong, stop here: `docker compose -p ai-interview-restore down` stops the restored copy, and your current install is unchanged.

**Switch to the restored data** once you are satisfied:

1. Stop both installs, keeping both volumes: `docker compose -p ai-interview-restore down`, then `docker compose down`.
2. Add `COMPOSE_PROJECT_NAME=ai-interview-restore` to `.env`. From now on, every `docker compose` command in this folder uses the restored project and its volume.
3. Start it: `docker compose up -d`, and open `http://127.0.0.1:8000`.

The old volume stays until you delete it yourself. Keep it until you are sure the restored install is complete; to go back, remove the `COMPOSE_PROJECT_NAME` line again.

## Uninstall

```bash
docker compose down -v --rmi local    # removes the containers, the data volume and the built images
```

This **deletes all interview data**; take a backup first if you want to keep it. Then delete the cloned folder, including `.env`. The `postgres:18-trixie` base image stays until you remove it with `docker image rm postgres:18-trixie`.

## Next

- [Troubleshooting](troubleshooting.md): ports, migrations, readiness, key and provider errors, logs.
- [Models](models.md): default models and capability statuses.
- [SECURITY.md](../SECURITY.md): the local threat model and its limits.
