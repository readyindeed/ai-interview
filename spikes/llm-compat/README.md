# LLM dependency compatibility spike (M00-T07, REA-12)

A throwaway, isolated uv project. The app never imports it, and none of these packages are in the root
`pyproject.toml`. Findings, versions and the recommended pin set are in
[`docs/development/experiments/M00-llm-dependency-spike.md`](../../docs/development/experiments/M00-llm-dependency-spike.md).

## Run it

From the repository root:

```sh
scripts/test-db.sh start                     # disposable PostgreSQL on 127.0.0.1:55432
cd spikes/llm-compat
uv sync --locked                             # downloads packages; not runtime traffic
APP_TEST_DATABASE_URL=postgresql+asyncpg://app_test:app_test@127.0.0.1:55432/app_test \
  uv run --locked pytest -v
cd ../.. && scripts/test-db.sh stop
```

Add `-s` to see the `EVIDENCE` lines that the findings document quotes.

## How it is guarded

- `tests/conftest.py` sets the D10 offline variables and `LANGGRAPH_STRICT_MSGPACK=true`, then installs
  `spike/guard.py`, before pytest imports any test module.
- The guard refuses every non-loopback `connect` **and name resolution**. Every attempt is recorded,
  and the test fails at teardown even if a library swallowed the error.
- A recording proxy (`spike/recorder.py`) is set in `HTTP(S)_PROXY` for the whole session (loopback is in
  `NO_PROXY`). It catches proxy-aware clients outside Python's socket module, such as LiteLLM's Rust
  cost-map fetch since 1.111.0, which the socket guard cannot see.
- The import probes also run inside macOS `sandbox-exec` with outbound networking denied. They fail with
  a message on other systems.
- langsmith's auto-loaded pytest plugin is disabled (`-p no:langsmith_plugin`), because pytest would
  import it before the offline variables are set.
- The checkpointer checks create and drop their own database, `llm_compat_spike`. They need
  `APP_TEST_DATABASE_URL` and fail, never skip, when it is missing.
