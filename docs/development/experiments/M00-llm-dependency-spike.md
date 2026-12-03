# M00 LLM dependency compatibility spike

Task: [REA-12 · M00-T07](https://linear.app/ready-indeed/issue/REA-12/m00-t07-llm-dependency-compatibility-spike-litellm-langchain-langgraph).
Decisions: M00 Technical Decisions D2, D8, D10, D13. Run on 2026-11-28; updated the same day for litellm 1.111.0.

**Verdict: compatible, no blocker.** Final litellm pin: **1.111.0**, under an approved exception to the 7-day rule.

- The D10 stack installs and imports together on Python 3.14, next to the app's own runtime dependencies.
- With the D10 offline environment, nothing in the spike attempts a non-loopback connection.
- The startup-hook audit is clean.
- The recommended pin set is at the end. **A human must approve it before any of these packages enter
  the app manifest (M01).**

Spike code: [`spikes/llm-compat/`](../../../spikes/llm-compat/). It is a separate uv project with its own
lockfile. The root `pyproject.toml` is unchanged.

## Environment

| Item | Value |
|---|---|
| Python | CPython 3.14.10 (uv-managed) |
| uv | 0.13.10 |
| OS | macOS 27.0.1, arm64 |
| PostgreSQL | `postgres:18-trixie` (`sha256:64c8b0d3…a9328`), the T03 disposable test container |

The spike was run on one machine only. Linux and Windows wheels are in the lockfile, but they were not exercised.

## Version selection

Rule (D2/D10): use the latest patch of the listed minor that is at least 7 days old. 7 days before the run date
is 2026-11-21. Dates are first-upload times from the PyPI JSON API.

Since 2026-11-28 the rule has two standing exceptions (AGENTS.md §8, "Dependency versions"): a younger
release may be used without asking first when it fixes a published advisory, or when the 7-day-old versions
cannot be resolved together. It must be the oldest release that solves the problem, pass the safety checks,
and be exempted for its exact version only.

| Package | Chosen | Released | Why not newer |
|---|---|---|---|
| litellm | **1.111.0** (approved exception) | 2026-11-25 | first release with the fix for GHSA-w5h5-479w-p5hx; see "litellm 1.111.0 exception" below |
| langchain-core | **1.8.4** | 2026-11-19 | 1.8.5 is from 2026-11-25 |
| langchain-litellm | **0.11.2** | 2026-10-25 | latest |
| langgraph | **1.2.24** | 2026-11-20 | latest |
| langgraph-checkpoint-postgres | **3.2.1** | 2026-11-14 | latest |
| psycopg\[binary\] / psycopg-binary | **3.3.9** | 2026-11-12 | latest |
| psycopg-pool | **3.3.3** | 2026-09-22 | latest |
| sqlalchemy\[asyncio\] | **2.1.9** | 2026-11-16 | same as the app |
| asyncpg | **0.32.0** | 2026-10-06 | same as the app |

**About litellm "newest".** LiteLLM publishes several release lines in parallel: 1.106.x, 1.108.x, 1.109.x,
1.110.x and 1.111.x. "Newest" here means the highest stable version number that is old enough, not the most
recent upload. For example, 1.108.15 (2026-11-21) is a newer upload but a lower version. Pre-releases
(`rc`, `dev`) are excluded. The forbidden versions 1.107.0, 1.82.7 and 1.82.8 are no longer listed on PyPI at all.

**The 7-day rule is enforced for transitive packages too.** The spike's `pyproject.toml` sets
`exclude-newer = "2026-11-21T00:00:00Z"`, so no resolved package is newer than that. There are exactly two
exemptions, each for one exact version:
`exclude-newer-package = { httpx = "2026-11-27T00:00:00Z", litellm = "2026-11-25T02:00:00Z" }`.

- httpx 0.29.0 is the D3 exception. It is part of the check on purpose: the app's dev group pins it, so
  litellm and openai must resolve against it in M01. They do.
- litellm 1.111.0 is explained below. A package cutoff admits every release up to its time (here 02:00
  UTC, just after the 1.111.0 upload at 01:42), so on its own it would also admit, for example, 1.110.3 or
  1.110.4. `test_supply_chain.py` therefore also checks that each exempted package is locked at exactly its
  approved version, and that no other package has an exemption.

### litellm 1.111.0 exception

The first spike run chose **1.110.2**, the newest version that was at least 7 days old. GHSA-w5h5-479w-p5hx
(high) affects it, and the fix exists only in **1.111.0**, released 2026-11-25 01:41 UTC, 3 days before the
run. The release notes of 1.110.3, 1.110.4, 1.109.4, 1.109.5 and 1.108.16–1.108.20 contain no backport.
**The user approved an exception to the 7-day rule for litellm 1.111.0 only, on 2026-11-28.** The same day,
the rule itself was relaxed for security fixes and version conflicts (see "Version selection"), so this
case now falls under the rule.

Switching changed only litellm in `uv.lock` (1.110.2 → 1.111.0, 115 packages, no other version changed).
Every check was re-run on 1.111.0. Results that differ are marked below; the rest are unchanged.

1.111.0 is a large minor release. One change matters for this spike: the model cost map fetch moved into
Rust (`refactor(model-cost): move the cost map inputs, fetch and register_model overlay into Rust`). See
finding F8.

### litellm security review (incidents after 2026-10-21)

Sources:
- the GitHub Security Advisories of `BerriAI/litellm` (`gh api repos/BerriAI/litellm/security-advisories`)
- the v1.110.2 release notes
- an issue search for `malicious OR compromised OR "supply chain"` created after 2026-10-20, which had no results

Advisories published after 2026-10-21 that affect the first choice (1.110.2) or the final one (1.111.0):

| Advisory | Severity | Affected | Fixed | Relevance |
|---|---|---|---|---|
| GHSA-w5h5-479w-p5hx: JWT/SSO email fallback can sign in as another user | high | < 1.111.0 | 1.111.0 | LiteLLM Proxy only (SSO). **Fixed by moving to 1.111.0** |
| GHSA-mpqq-3cc5-fgh2: virtual keys stored unhashed in spend logs | low | listed as `>1.83.14, <1.83.3 \| >=1.85.0, <1.85.3 \| >=1.86.0` | 1.84.4, 1.85.3, 1.86.3 | Proxy only. The last range has no upper bound, so read literally it covers every version from 1.86.0, 1.111.0 included. The patched list (1.86.3) suggests the intended range is `< 1.86.3`. The advisory data looks malformed; not acted on |

Every other advisory from that period is fixed in 1.110.2 or earlier, and all of them concern the Proxy:
GHSA-4xm2-x5g5-wc8q (fixed in 1.110.2 itself), GHSA-2rwg-2wh4-7c4f, GHSA-w4c7-34wj-hqm8, GHSA-wpm4-hgr2-xjwr,
GHSA-2364-6whj-g7vx, GHSA-fjxr-j47c-4x2x, GHSA-m8fp-3f3g-j5p7, GHSA-p377-4hwj-f3fh, GHSA-34v7-jqrg-944p,
GHSA-xpf6-jpp2-mm7r, GHSA-28j3-9x3h-556f and GHSA-mpqq-3cc5-fgh2. The v1.110.2 notes list 8 bug fixes and no
incident.

## Resolver result

`uv lock` resolved **115 packages** with no conflict. That includes the app itself (`ai-interview`, a
non-editable path dependency) and its runtime dependencies: fastapi 0.165.0, pydantic 2.14.4, alembic,
sqlalchemy, asyncpg and uvicorn. So the LLM stack is compatible with the app's current pins. 110 packages
are installed into the venv.

Notable transitive packages that the LLM stack brings in. They increase the attack surface even when unused:

| Package | Pulled in by | Note |
|---|---|---|
| boto3 / botocore 1.44.8 | litellm | AWS SDK, needed only for Bedrock/SageMaker |
| mcp 2.3.0 | `litellm[mcp]`, which langchain-litellm 0.11.2 requires (`Requires-Dist: litellm[mcp]`) | MCP client |
| huggingface-hub 2.4.0, tokenizers 0.23.3, tiktoken 0.14.0 | litellm | local token counting |
| httpx2 / httpcore2 2.16.2 | `litellm[mcp]`, huggingface-hub, langsmith | a second HTTP client. Verified as the real `pydantic/httpx2` project (author Tom Christie, release v2.16.2 on 2026-11-16) and not a typosquat |
| openai 3.57.0 | litellm | used by LiteLLM's OpenAI-compatible providers |
| langsmith 0.15.1 | langchain-core | tracing is off (check 7) |
| aiohttp 3.14.5 | litellm | |

The LangChain package's own `langchain` meta-package is **not** installed.

## Commands run

From the repository root, on a clean checkout of this branch:

```sh
scripts/test-db.sh start
cd spikes/llm-compat
uv lock                       # once, to create uv.lock (committed)
uv sync --locked
APP_TEST_DATABASE_URL=postgresql+asyncpg://app_test:app_test@127.0.0.1:55432/app_test \
  uv run --locked pytest -v -s
cd ../.. && scripts/test-db.sh stop
```

Result on litellm 1.111.0: **107 passed in about 22 s** (macOS, REA-12). The two probes that run without
the offline env need an OS-level outbound block and fail with a message without one (see "Running the
contrast probes on any system" below). The offline probe runs anywhere. On 1.110.2 the same commands gave 93 passed, also from a fresh `git clone`
of the branch, with `uv.lock` unchanged. The clean-clone run was repeated on 1.111.0. A cold first import of the stack takes about 2 s (the subprocess probes).

### Running the contrast probes on any system (REA-107)

Until REA-107 the two probes without the offline env ran only inside macOS `sandbox-exec`. The spike was
therefore reproducible on macOS, but not independently of the operating system. They now also run in a
container started with `--network none`:

```sh
spikes/llm-compat/run-contained-probes.sh    # from the repository root; builds spikes/llm-compat/Dockerfile
```

`spike/containment.py` picks the block:

- On macOS it is `sandbox-exec`.
- In the container the probe checks for itself that no interface except loopback is up
  (`/sys/class/net/<name>/flags`). A Linux network namespace always has some tunnel devices such as `tunl0`
  and `sit0`, but they are down.
- The `SPIKE_CONTAINMENT` marker alone is not trusted: the same image started without `--network none` has
  `eth0` up and is refused. `run-contained-probes.sh` checks this refusal on every run, before the probes
  (`python -m spike.containment` only, no probe).
- Loopback must be among the interfaces that are up. An empty or unreadable list, a missing or unparsable
  `flags` file, or a list without `lo` is refused, so a reader bug cannot look like "only loopback". Tests
  cover the reader against a fake `/sys/class/net`.
- The build frontend, the Python image (`python:3.14.10-slim-trixie`) and the uv image (`0.13.9`) are
  pinned by digest in `spikes/llm-compat/Dockerfile`, so a rebuild of the same commit gets the same Python
  patch and system packages.
- Without either block the probes fail with a message; there is no uncontained fallback.

Runs on 2026-11-29, litellm 1.111.0, from the `REA-107` branch:

| Host | Containment | Command | Result |
|---|---|---|---|
| Windows 11 Pro (10.0.26200), Docker Desktop 29.1.3; container Linux 6.12.54-linuxkit, Python 3.14.10 | `docker-network-none` | `run-contained-probes.sh` | networked container refused, then **24 passed** (20 containment, 4 import probes) |
| same | `docker-network-none`; PostgreSQL 18 in a `--network none` container, the probe container sharing its namespace (`--network container:<db>`) | `pytest` (whole spike) | **127 passed** |
| Windows 11 Pro, host | none | `pytest tests/test_imports.py` | the two contrast probes **fail by design**, naming the script |
| Linux host | `docker-network-none` | `run-contained-probes.sh` | **deferred** (developer decision, 2026-11-29) |
| macOS | `sandbox-exec` | `pytest` | **deferred** (developer decision, 2026-11-29) |

**Deferred by developer decision (2026-11-29).** The REA-107 criterion "the two contrast probes pass on
Linux and on Windows, and still pass on macOS" is met for Windows only. The developers decided to accept
REA-107 without the Linux-host and macOS runs and to record them as pending. The container image is the
same on every host, so a Linux host is expected to behave like the Windows run, but that is not verified.
The macOS path (`sandbox-exec`) was changed only in how it is selected, not in its profile, and has not
been rerun. Whoever runs either command first adds the result to the table above.

The lockfile was stale on `main`. REA-10 added `structlog` to the app, which the spike resolves, so
`uv sync --locked` failed. REA-107 relocked it; the only change is `structlog 26.1.0`, the version the app
already uses.

**The rest of the spike on a Windows host** (outside the scope of REA-107; causes not investigated). Run
directly on Windows, outside the container, the whole spike gives 10 failures and 2 errors that do not
occur in the Linux container:

- `pywin32`, a Windows-only dependency, installs `pywin32.pth` and has a PSF license, so the startup-hook
  and license audits flag it.
- The checkpointer tests time out in `psycopg_pool` (`PoolTimeout`).
- The two streaming tests fail because tiktoken tries to download `cl100k_base.tiktoken` from
  `openaipublic.blob.core.windows.net`. The recording proxy refuses it, so nothing leaves. **Fixed in
  REA-109**, see below.

On Windows, use the container for the import probes and the checkpointer tests.

### tiktoken on a Windows host (REA-109)

Versions: litellm 1.111.0, tiktoken 0.14.0, Python 3.14, Windows 11 Pro (10.0.26200).

**Cause.** litellm bundles tiktoken's encoding files (`litellm/litellm_core_utils/tokenizers/`) and, on
its first token count (`litellm_core_utils/default_encoding.py`, loaded lazily, not at `import litellm`),
sets `TIKTOKEN_CACHE_DIR` to that folder, or to `CUSTOM_TIKTOKEN_CACHE_DIR` if it is set. tiktoken
(`load.py`, `read_file_cached`) looks a file up under `sha1(url)` and checks its sha256 against a hash it
expects. The **`win_amd64` wheel ships these files with CRLF line endings** (its `RECORD` lists 886 466,
1 781 382 and 3 813 920 bytes for `p50k_base`, `cl100k_base` and `o200k_base`). The hash does not match,
so tiktoken deletes the file from site-packages and downloads the original. The Linux and macOS wheels
ship LF files, which match. LiteLLM's `stream_chunk_builder()` counts tokens, so streaming hits it.

**Fix (M01 D2 amendment to M00 D10).** `backend/app/llm/offline.py`, applied before the first
`import litellm`, copies each bundled file into a private temporary directory, turns CRLF into LF,
checks tiktoken's sha256 and sets `CUSTOM_TIKTOKEN_CACHE_DIR` to that directory. A file that still does
not match fails closed (`TokenizerDataError`); there is no download fallback. The bundled files are
never modified. The spike's `spike/offline_env.py` uses the same code, and `without_offline_env` removes
the variable too.

**Results (2026-11-29):**

| Where | Command | Result |
|---|---|---|
| Windows 11 Pro, host | `uv run --locked pytest tests/test_offline_env.py tests/test_litellm_offline.py tests/test_langchain_litellm.py` | **13 passed**, no socket or proxy attempt (the autouse guard fails a test on any) |
| Windows 11 Pro, Docker Desktop, `--network none` | `run-contained-probes.sh pytest tests/test_offline_env.py tests/test_litellm_offline.py tests/test_langchain_litellm.py tests/test_imports.py tests/test_supply_chain.py` | **53 passed** |
| macOS | not run | **deferred by developer decision (2026-11-29)**, as for REA-107. The macOS wheel ships LF files, so the copy is verified unchanged |
| App, Windows host | `uv run pytest tests/unit` (`test_llm_offline.py`, `test_llm_litellm.py`) | pass; a loopback stream without provider usage makes LiteLLM count tokens locally with no download |

The whole spike on the Windows host now gives 121 passed. The remaining failures are the two contrast
probes, which fail by design outside containment; the two `pywin32` supply-chain audits; and the
checkpointer tests, which need `APP_TEST_DATABASE_URL`.

## Checks

Every check is a pytest test in `spikes/llm-compat/tests/`. Before any test module is imported, the
conftest installs two session-wide layers. Either one fails the test at teardown, even if a library swallowed
the error.

- **The socket guard** (`spike/guard.py`) refuses non-loopback `connect` **and name resolution**, so not
  even a DNS query leaves the process. It only sees Python sockets.
- **A recording proxy** (`spike/recorder.py`) is set in `HTTP(S)_PROXY`/`ALL_PROXY`, with loopback in
  `NO_PROXY`. It records and refuses every request from a proxy-aware client, including LiteLLM's Rust code
  (F8).

The import probes add a third layer, an OS-level outbound block: macOS `sandbox-exec` with outbound
networking denied except loopback, or a container without network (REA-107). The proxy records every request line, whatever the method, and forwards none. Evidence lines are printed with `EVIDENCE` (visible with `-s`).

| # | Check | Result |
|---|---|---|
| 1 | Import with offline env | **pass** |
| 1b | Import without offline env | **pass** (documents the need for D10; on 1.111.0 seen only by the proxy, F8) |
| 2 | LiteLLM offline completion | **pass** |
| 3 | `ChatLiteLLM`: `ainvoke`, `astream`, `usage_metadata` | **pass** |
| 3 | `with_structured_output` (json_schema and function_calling) | **pass** for parsing; provider behavior **unverified until M01** |
| 4 | LangGraph 2-node graph, conditional edge, update stream | **pass** |
| 5 | Checkpointer setup, run, resume; asyncpg in the same process | **pass** |
| 5 | `LANGGRAPH_STRICT_MSGPACK=true` | **pass**; see finding F4 |
| 6 | Retry layers: exactly one attempt | **pass**; see findings F1–F3 |
| 7 | Callbacks empty, tracing off | **pass** |
| — | `.pth` / `sitecustomize` audit | **clean** |
| — | Licenses | recorded; LGPL/MPL/PSF exceptions listed |

### 1. Import (`test_imports.py`)

A fresh interpreter imports `litellm`, `langchain_litellm`, `langgraph` and
`langgraph.checkpoint.postgres.aio`. The socket guard is installed before the first import. The process runs
behind its own recording proxy and, when there is one, inside the OS-level block. With the offline env it waits a fixed 3 s
after the import. Without it, it polls LiteLLM's own record (`get_model_cost_map_source_info()`) until the
background fetch has a result, up to 30 s. Then it reports that record.

On **litellm 1.111.0**:

```
EVIDENCE probe env=offline: {'imported': [...all 4...], 'attempts': [], 'error': None,
  'cost_map_source': {'source': 'local', 'url': None, 'is_env_forced': True, 'fallback_reason': None},
  'returncode': 0, 'proxy_hits': []}
EVIDENCE probe env=none:    {'imported': [...all 4...], 'attempts': [], 'error': None,
  'cost_map_source': {'source': 'local', 'url': 'https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json',
                      'is_env_forced': False, 'fallback_reason': 'Remote fetch failed: ... tunnel error: unsuccessful'},
  'returncode': 0, 'proxy_hits': ['CONNECT raw.githubusercontent.com:443', 'CONNECT raw.githubusercontent.com:443']}
```

A third probe runs without the env **and without the proxy**, inside the sandbox. A Python client would
now hit the socket guard, which also patches name resolution. The guard records nothing, yet LiteLLM records
a failed remote fetch, and it failed at DNS, which the sandbox blocked:

```
EVIDENCE probe env=none proxy=False: {..., 'attempts': [], ..., 'proxy_hits': [], 'sandboxed': True,
  'cost_map_source': {..., 'fallback_reason': 'Remote fetch failed: error fetching https://raw.githubusercontent.com/...:
    could not reach the provider: error sending request: client error (Connect): dns error: error resolving DNS:
    failed to lookup address information: nodename nor servname provided, or not known'}}
```

The same probe in the container without network (REA-107, 2026-11-29; the report field is now
`containment`):

```
EVIDENCE probe env=none proxy=False: {..., 'attempts': [], ..., 'proxy_hits': [], 'containment': 'docker-network-none',
  'cost_map_source': {..., 'is_env_forced': False, 'fallback_reason': 'Remote fetch failed: error fetching https://raw.githubusercontent.com/...:
    could not reach the provider: error sending request: client error (Connect): dns error: error resolving DNS:
    failed to lookup address information: Temporary failure in name resolution'}}
```

The other two probes give the same result in the container as on macOS:

- with the proxy: `'proxy_hits': ['CONNECT raw.githubusercontent.com:443']` and `'is_env_forced': False`;
- with the offline env: `'attempts': []`, `'proxy_hits': []` and `'is_env_forced': True`.

So both the resolution and the connection happen outside Python's `socket` module (F8).

On **litellm 1.110.2** (first run), the socket guard itself caught it:
`'attempts': ['resolve raw.githubusercontent.com']`.

- **With** the D10 variables: no attempt by any layer, and LiteLLM reports the bundled map forced by the
  environment.
- **Without** them: LiteLLM tries to reach `raw.githubusercontent.com`. On 1.111.0 this happens from Rust, in
  the background, with retries (3 attempts about 5–6 s apart in a longer manual run). Only the proxy sees it,
  not the socket guard. `litellm/__init__.py`
  defines three such URLs (the model cost map, the Anthropic beta headers config and the autorouter
  presets), plus a blog RSS feed on `docs.litellm.ai`. Only the cost map URL was attempted: once on 1.110.2
  (socket guard), and on 1.111.0 as repeated `CONNECT`s to the same host (the fetch retries). The spike did
  not investigate whether the other URLs are fetched lazily or not at all.
  The import still succeeds, so LiteLLM fails open to its bundled data.

This is why the variables are mandatory: without them, every process start sends a request (and the client's
IP) to GitHub, and the cost map it downloads can change at runtime.

> **Later amendment (REA-112, 2026-12-02).** The D10 variable set used by the app now also contains
> `LITELLM_MODE=PRODUCTION` (`backend/app/llm/offline.py`). Without it, `import litellm` calls
> `load_dotenv()` and reads the repository `.env`, which can bring back `LANGSMITH_API_KEY`. The spike
> results above were recorded without it and are unchanged; the spike's own `offline_env.py` copies
> still lack it (noted in REA-120).

### 2. LiteLLM offline completion (`test_litellm_offline.py`)

`litellm.acompletion(model="openai/gpt-4o-mini", mock_response=..., num_retries=0)` returns the mocked text,
with `finish_reason="stop"`.

```
EVIDENCE litellm mock usage: {'completion_tokens': 20, 'prompt_tokens': 10, 'total_tokens': 30, 'completion_tokens_details': None, 'prompt_tokens_details': None}
EVIDENCE litellm mock stream pieces: ['one', ' tw', 'o t', 'hre', 'e f', 'our', '']
```

Usage fields: `prompt_tokens`, `completion_tokens`, `total_tokens`, plus `*_details`, which is `None` with
the mock. The numbers are **fixed mock values (10/20/30)**, not counts. A mocked stream arrives in order, in
3-character pieces.

### 3. LangChain adapter (`test_langchain_litellm.py`)

`ChatLiteLLM(model=..., max_retries=0, model_kwargs={"mock_response": ..., "num_retries": 0})`.
`mock_response` is a public LiteLLM call parameter, and `model_kwargs` passes it through unchanged. No
internals are patched.

- `ainvoke` returns an `AIMessage` with the mocked text. `response_metadata` includes `token_usage`,
  `finish_reason`, `model_name` and `response_cost: 1.35e-05`, computed from the local cost map.
- `usage_metadata` is present: `{'input_tokens': 10, 'output_tokens': 20, 'total_tokens': 30}`.
- `astream` yields `AIMessageChunk`s in order, and they join back to the text:
  `['one', ' tw', 'o t', 'hre', 'e f', 'our', '', '', '']`. Usage comes in **one** trailing empty chunk:
  `{'input_tokens': 13, 'output_tokens': 4, 'total_tokens': 17, ...}`. On the streaming path LiteLLM
  estimates the tokens itself, so these are not the 10/20/30 mock values either.
- `with_structured_output(<pydantic model>)`:
  - Default `method="json_schema"`: a mocked JSON string is parsed into the model. Invalid JSON and a
    missing field both raise `OutputParserException`.
  - `method="function_calling"`: LiteLLM's public `mock_tool_calls` parameter produces a tool call, which
    is parsed into the model.
  - **What this does not prove:** the mock ignores the schema it is sent. Whether a real provider honors
    `response_format` / `tool_choice="required"` is **unverified until M01**.

### 4. LangGraph (`test_langgraph.py`)

A `StateGraph` with two async nodes (`decide` → conditional edge → `respond` or `END`) runs to completion
on both branches. `astream(stream_mode="updates")` yields node updates in order:

```
EVIDENCE langgraph updates: [{'decide': {'needs_answer': True, 'trail': ['decide']}}, {'respond': {'answer': 'answer to: Why?', 'trail': ['respond']}}]
```

### 5. Checkpointer (`test_checkpointer.py`)

These tests run against the T03 test container, in a dedicated database, `llm_compat_spike`, that each test
creates and drops. No checkpoint table is ever created in `app_test` or the app database.

- `AsyncPostgresSaver` runs on a `psycopg_pool.AsyncConnectionPool` (`autocommit=True`, `row_factory=dict_row`).
- `.setup()` creates exactly `checkpoint_blobs`, `checkpoint_migrations`, `checkpoint_writes` and
  `checkpoints`. It is idempotent: a second call changes nothing. These are **not** Alembic-managed (D8).
- **Run and resume:** a graph compiled with `interrupt_before=["respond"]` pauses after `decide`. Then a
  **new** pool, saver and compiled graph resume with `ainvoke(None, config)` and complete. The state,
  including `app.llm.contracts.ChatMessage` values from T06, comes back equal.
- **Both drivers in one process:** while the psycopg pool is open, a SQLAlchemy `postgresql+asyncpg`
  engine runs `SELECT 1` against the same database and sees the tables psycopg created.

### 6. Retry layers (`test_retries.py`)

The requests go to a real HTTP server on `127.0.0.1` (`spike/fake_server.py`) that fails the first
attempt(s), so every layer runs its real code. Control tests switch one layer on and prove that the
counter does see retries.

```
litellm {'num_retries': 0, 'max_retries': 0}                       -> attempts=1  (429, 500, 503)
ChatLiteLLM(max_retries=0, model_kwargs={num_retries: 0, max_retries: 0}) -> attempts=1  (429, 500, 503)
litellm {'num_retries': 1, 'max_retries': 0}                       -> attempts=2 success   (control)
ChatLiteLLM(max_retries=2, ...all others 0), 429                   -> attempts=2           (control)
ChatLiteLLM(max_retries=2, ...all others 0), 500/503               -> attempts=1           (F2)
litellm {'num_retries': 0}                                         -> attempts=1           (F3)
litellm {}                                                         -> attempts=3           (F1)
ChatLiteLLM() defaults (max_retries=1)                             -> attempts=3           (F1)
```

With the D10 setting (`num_retries=0`, `max_retries=0`, LangChain `max_retries=0`), there is **exactly one
attempt** for 429, 500 and 503.

### 7. Callbacks (`test_callbacks.py`)

After import, these are all `[]`: `litellm.callbacks`, `success_callback`, `failure_callback`,
`input_callback`, `service_callback`, `_async_success_callback`, `_async_failure_callback` and
`_async_input_callback`. `langsmith.utils.tracing_is_enabled()` is `False`.

### Supply chain (`test_supply_chain.py`)

- **`.pth` / `sitecustomize` / `usercustomize`:** **none** in the venv's site-packages. Not even
  `distutils-precedence.pth`, and no editable `.pth`, because the app is installed non-editable. The test
  allows only those known kinds; anything else fails.
- **The lockfile:** every direct pin is locked at its exact version with `sha256` hashes, and the installed
  versions equal the lock. litellm 1.111.0 artifacts in `uv.lock`:

  | Artifact | sha256 |
  |---|---|
  | `litellm-1.111.0.tar.gz` | `8299dd2b83ff5994269c3dbd6be73b63df58b20857154a6e08e9e7d82f2a9fad` |
  | `…-cp310-abi3-macosx_11_0_arm64.whl` | `222489ee8f70c862912dbf9b66d95af22aaa8ba39711ca3a1801f2abb305fd09` |
  | `…-cp310-abi3-macosx_10_12_x86_64.whl` | `715d457d60248b78d3b27585f94240572088b6fba9fa1eda78bf37f3219a38df` |
  | `…-cp310-abi3-manylinux_2_28_x86_64.whl` | `f6f23a70ea524c7ee6ba497c714c99247d7cd02782b54fdb0c2b8663fed6c351` |
  | `…-cp310-abi3-manylinux_2_28_aarch64.whl` | `7917ffae9bc2f1d3082698fbb2400d64e49651b58a811f8787421d84c8bc6cf2` |
  | `…-cp310-abi3-musllinux_1_2_x86_64.whl` | `7e9df2e232ce61f2d159e6de3e31abdc15472a109243bfbc66337c0ab53335a8` |
  | `…-cp310-abi3-musllinux_1_2_aarch64.whl` | `1c741e162ce1df830ca45e1cd740ec5d6dc82cb7b6c17ee9f2cf5ed6d2234c38` |
  | `…-cp310-abi3-win_amd64.whl` | `86bc07117680b851ce802318d58ba380b0649624e975eaa3a4058e4cfcd4bf56` |

  The wheels are platform-specific because litellm (1.110.2 and 1.111.0) contains one compiled Rust extension,
  `litellm/rust_bridge/_native.abi3.so`. That part cannot be reviewed by reading the installed code.

### Licenses

Of the 110 installed distributions, most are MIT (50), Apache-2.0 (21) or BSD (22). The rest are SPDX
expressions that allow a permissive choice. The license comes from `License-Expression`, then `License`,
then the classifiers. The test fails on any license that is not permissive and not recorded below.

| Package | License | Note for the M07 license review |
|---|---|---|
| psycopg, psycopg-binary, psycopg-pool | LGPL-3.0-only | expected (D8). Dynamically imported, unmodified |
| certifi | MPL-2.0 | file-level copyleft; CA bundle used unmodified |
| orjson | MPL-2.0 AND (Apache-2.0 OR MIT) | |
| tqdm | MPL-2.0 AND MIT | |
| aiohappyeyeballs, typing-extensions | PSF-2.0 | permissive, but not MIT/BSD/Apache |
| greenlet | MIT AND PSF-2.0 | already in the app via SQLAlchemy |
| regex | Apache-2.0 AND CNRI-Python | permissive, but not MIT/BSD/Apache |

## Findings for M01 and M02

**F1. Every layer retries by default.**
- `litellm.acompletion()` without retry arguments made 3 attempts.
- `ChatLiteLLM()` with defaults made 3 attempts as well. Its own `max_retries` defaults to 1, and LiteLLM
  and the SDK retry underneath it.

So D10's "retries off at every layer" is not the default anywhere. The M01 adapter must set it explicitly,
and a test like `test_retries.py` should guard it.

**F2. LangChain's tenacity layer classifies "transient" differently from LiteLLM.**
- `ChatLiteLLM`'s tenacity retries only these litellm exception types: `Timeout`, `APIConnectionError`,
  `RateLimitError` and the `APIError` base. That covers 429, but **not** `InternalServerError` (500) or
  `ServiceUnavailableError` (503).
- Its `max_retries` is passed to tenacity as `stop_after_attempt`, so it counts *attempts*, not retries.

This supports D10: only the gateway retries, with one explicit mapping to `LlmError(kind="transient")`.

**F3. `num_retries=0` alone already stops the OpenAI SDK layer (1.110.2 and 1.111.0).** That is one attempt even
without `max_retries=0`. The spike first expected the SDK to retry here; the test records the observed
behavior. D10 still sets both, so a future change in that coupling cannot bring retries back.

**F4. Strict msgpack works without a manual allowlist, as long as the types are named in the graph's
schemas.**
- With `LANGGRAPH_STRICT_MSGPACK=true`, `StateGraph.compile()` derives the deserialization allowlist from
  the state schema **and from every node function's input annotation**, plus a curated list of LangChain
  message types.
- A `ChatMessage` in a `list[ChatMessage]` field survives the checkpoint.
- The same object in a `list[Any]` field (with nodes annotated with that loose schema) is restored as a
  plain `dict`, and this is logged:
  `Blocked deserialization of app.llm.contracts.ChatMessage - not in allowed_msgpack_modules`.

This is silent data-shape loss, not an error. For M02: type every state field precisely, and add a
checkpoint round-trip test for the turn graph's state. While investigating, the spike first got a false
"not blocked" result, because its nodes were annotated with the precise schema.

**F5. langsmith ships an auto-loaded pytest plugin (`pytest11`).** pytest imports it before any conftest
runs, so before `LANGSMITH_TRACING=false` can be set. The spike disables it with
`-p no:langsmith_plugin`. When M01 adds langchain-core to the app, the root pytest config needs the
same flag.

**F6. Usage numbers from mocks are not measurements.** They are fixed values (10/20/30), or LiteLLM's own
estimate on the streaming path. On a stream, usage arrived in one trailing chunk. `ChatLiteLLM` sends
`stream_options={"include_usage": True}` by default; OpenAI-compatible APIs return stream usage only with it. Real-provider usage accuracy
is unverified.

**F7. Noise on Python 3.14:**
- langsmith emits a `DeprecationWarning` (`asyncio.iscoroutinefunction`).
- pydantic emits about 10 `UserWarning`s about `ReadOnly` TypedDict items in litellm's types.

Both are harmless now, but M01 will want warning filters so they don't drown real warnings.

**F8. Since litellm 1.111.0, Python-level network guards no longer see LiteLLM's remote fetch.** The cost map
download runs in Rust (`litellm/rust_bridge/_native.abi3.so`) on a background thread, outside Python's
`socket` module. The D13 `no_outbound` fixture and this spike's socket guard both report **zero** attempts even
when the fetch happens. The Rust client honors `HTTP(S)_PROXY`, so a recording proxy catches it, and the
OS-level block of the import probes (macOS sandbox or a container without network) would stop it regardless. The D10 variables still stop it: LiteLLM reports
`is_env_forced: True`, and no layer sees a request.

Consequences for M01:
- An app unit test with `no_outbound` cannot prove that LiteLLM stays offline. The app needs the
  recording-proxy check, an OS-level check, or both.
- Because the variables are now the *only* thing that stops the fetch, the startup assertion from the open
  risks below matters more.

## Unverified until M01 / M06

- **Real-provider streaming:** chunk boundaries, ordering, usage chunks and cancellation mid-stream (M01).
- **Tool calling and structured output against real providers:** whether `response_format`,
  `tool_choice="required"` and strict schemas are honored per provider and model (M01).
- **Usage and cost accuracy:** real token counts, cached and reasoning token details, and cost-map
  freshness with `LITELLM_LOCAL_MODEL_COST_MAP=True` (M01).
- **The real provider error taxonomy:** which provider errors map to which `LlmError` kind (M01).
- **Checkpoint recovery under failure:** a crash mid-node, an interrupted report job, pool exhaustion, and
  the exactly-once billing caveat (M06).
- Linux and Windows behavior, and the Docker image build with these packages (M01 / T09).

## Recommended pin set for M01 (needs human approval)

These are exact `==` pins (D2). Each was at least 7 days old on 2026-11-28, except litellm 1.111.0 (3 days
old, approved exception):

```
litellm==1.111.0                      # approved exception to the 7-day rule (GHSA-w5h5-479w-p5hx)
langchain-core==1.8.4
langchain-litellm==0.11.2
langgraph==1.2.24
langgraph-checkpoint-postgres==3.2.1   # M06, when the checkpointer arrives
psycopg[binary]==3.3.9                 # M06
psycopg-pool==3.3.3                    # M06
```

M01 should re-check the advisories on the day it adds them. litellm 1.111.0 is pinned as a security fix
younger than 7 days: by M01 it will be older than 7 days, and a 1.111.x patch may be preferable then. If a new
advisory affects a pinned version by then, the security-fix exception lets M01 move to the fixed release.
The app should also adopt the spike's `exclude-newer` approach, so transitive packages follow the same rule.

## Open risks

- **litellm 1.111.0 was 3 days old at adoption** (approved exception). A young release has had less time
  for a malicious upload to be noticed. The `.pth` audit is clean and the advisory feed shows nothing
  against it, but that is not the same assurance as 7 days. It is also a large minor release that moves
  more code into the compiled Rust extension, which cannot be reviewed by reading.
- **GHSA-mpqq-3cc5-fgh2 (low, Proxy-only)** has a malformed range that literally includes 1.111.0.
- **Large transitive surface:** boto3, mcp, huggingface-hub, tokenizers, a second HTTP client (`httpx2`)
  and aiohttp, all for providers and features we don't use. LiteLLM includes a compiled Rust extension. It is worth
  revisiting whether a slimmer install is possible, without changing the architecture.
- **What the guards do not see:** sockets opened in C or Rust by clients that ignore proxy variables (for
  example libpq inside psycopg), raw UDP `sendto` and subprocesses. The OS-level block covers these
  only for the import probes: `sandbox-exec` on macOS, a container without network elsewhere
  (`run-contained-probes.sh`). The checkpointer's psycopg traffic was loopback by configuration, not by guard
  enforcement.
- **LiteLLM fails open:** without the offline variables, import still succeeds and silently uses bundled
  data after a refused fetch. A missing variable will not be noticed unless a guard test catches it, so
  M01 needs a startup assertion or a test that the variables are set before `import litellm`.
- **One unguarded import during the spike:** while exploring package paths, one ad-hoc command imported
  `langchain_litellm` without the offline variables or the guard. It may have fetched LiteLLM's remote
  config once from `raw.githubusercontent.com`. No keys or interview data existed in that process. Every
  later command, and every test, ran with the offline environment.
