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

On a host without macOS `sandbox-exec`, two import probes fail on purpose (see below). Run the import
probes in a container without network instead. This works the same on Linux, Windows (Git Bash with Docker
Desktop) and macOS:

```sh
spikes/llm-compat/run-contained-probes.sh    # from the repository root
```

The script:

1. builds `spikes/llm-compat/Dockerfile`. The build downloads packages; the base images are pinned by digest.
2. starts the same image **with** a network and runs only the containment check
   (`python -m spike.containment`), never a probe. The check must refuse it, or the script fails.
3. runs `tests/test_containment.py` and `tests/test_imports.py` with `docker run --network none`, so the
   only interface is loopback. Extra arguments replace this pytest command.

## How it is guarded

- `tests/conftest.py` sets the D10 offline variables, the verified tiktoken cache (`CUSTOM_TIKTOKEN_CACHE_DIR`,
  REA-109, shared with `app.llm.offline`) and `LANGGRAPH_STRICT_MSGPACK=true`, then installs
  `spike/guard.py`, before pytest imports any test module.
- The guard refuses every non-loopback `connect` **and name resolution**. Every attempt is recorded,
  and the test fails at teardown even if a library swallowed the error.
- A recording proxy (`spike/recorder.py`) is set in `HTTP(S)_PROXY` for the whole session (loopback is in
  `NO_PROXY`). It catches proxy-aware clients outside Python's socket module, such as LiteLLM's Rust
  cost-map fetch since 1.111.0, which the socket guard cannot see.
- The two import probes that remove the offline variables let LiteLLM try a real fetch, partly from native
  code. They run only behind an OS-level outbound block (`spike/containment.py`):
  - macOS `sandbox-exec`, with outbound networking denied except loopback;
  - a container started with `--network none` by `run-contained-probes.sh`. The probe checks for itself
    that no interface except loopback is up; the `SPIKE_CONTAINMENT` marker that the image sets proves
    nothing on its own.

  Anywhere else they fail with a message that names the script. They never fall back to an uncontained run.
  The offline import probe uses the block when there is one and runs anywhere.
- langsmith's auto-loaded pytest plugin is disabled (`-p no:langsmith_plugin`), because pytest would
  import it before the offline variables are set.
- The checkpointer checks create and drop their own database, `llm_compat_spike`. They need
  `APP_TEST_DATABASE_URL` and fail, never skip, when it is missing.
