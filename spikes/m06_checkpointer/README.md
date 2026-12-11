# LangGraph PostgreSQL checkpointer (M06-T02, REA-28)

A throwaway, isolated uv project. The app never imports it (M00 D1), and no spike code imports the app:
the app is a dependency only so that the candidate versions resolve together with everything it locks.
There is no LLM, no provider key and no paid call.

Findings: [`docs/development/experiments/M06-checkpointer-spike.md`](../../docs/development/experiments/M06-checkpointer-spike.md).

## Run it

From the repository root (Git Bash on Windows):

```sh
scripts/test-db.sh start
spikes/m06_checkpointer/check-migrations.sh
cd spikes/m06_checkpointer
APP_TEST_DATABASE_URL=postgresql+asyncpg://app_test:app_test@127.0.0.1:55432/app_test \
  uv run --locked pytest -v -s          # -s shows the EVIDENCE lines the report quotes
cd ../.. && scripts/test-db.sh stop
```

- The tests use their own database in that container, `m06_checkpointer_spike`, and `check-migrations.sh`
  uses `m06_checkpointer_migrations`. Both are created and dropped. Do not run two copies at once.
- Without `APP_TEST_DATABASE_URL` the tests fail; they never skip.

## Layout

| File | What it is |
|---|---|
| `spike/db.py` | the D13 pool and saver, and the event loop psycopg needs on Windows |
| `spike/graph.py` | the fake D10 graph, and `Probe`, which controls its nodes and records what they did |
| `spike/scenarios.py` | failure, cancel, kill and resume; also the process that gets killed |
| `spike/setup_checkpointer.py` | `setup()` as a one-shot process |
| `spike/roundtrip.py` | the state types after a resume, in its own process |
