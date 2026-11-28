# M00 LLM dependency compatibility spike

Task: [REA-12 · M00-T07](https://linear.app/ready-indeed/issue/REA-12/m00-t07-llm-dependency-compatibility-spike-litellm-langchain-langgraph).
Decisions: M00 Technical Decisions D2, D8, D10, D13. Run on 2026-11-28.

**Verdict: compatible, no blocker.**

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

| Package | Chosen | Released | Why not newer |
|---|---|---|---|
| litellm | **1.110.2** | 2026-11-20 | 1.111.0 (11-25), 1.110.3/1.110.4 (11-24/25) and every later 1.108.x/1.109.x are younger than 7 days |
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
`exclude-newer = "2026-11-21T00:00:00Z"`, so no resolved package is newer than that. The only exemption is
`exclude-newer-package = { httpx = "2026-11-27T00:00:00Z" }`, which is the D3 exception for httpx 0.29.0.
httpx is part of the check on purpose: the app's dev group pins httpx 0.29.0, so litellm and openai must
resolve against it in M01. They do.

### litellm security review (incidents after 2026-10-21)

Sources:
- the GitHub Security Advisories of `BerriAI/litellm` (`gh api repos/BerriAI/litellm/security-advisories`)
- the v1.110.2 release notes
- an issue search for `malicious OR compromised OR "supply chain"` created after 2026-10-20, which had no results

Advisories published after 2026-10-21 that affect 1.110.2:

| Advisory | Severity | Affected | Fixed | Relevance |
|---|---|---|---|---|
| GHSA-w5h5-479w-p5hx: JWT/SSO email fallback can sign in as another user | high | < 1.111.0 | 1.111.0 (2026-11-25, < 7 days) | **LiteLLM Proxy only** (SSO). We use the SDK, never the proxy (Architecture). Open risk, see below |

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

Result: **93 passed in about 16 s.** The same 93 pass from a fresh `git clone` of the branch with exactly these commands, and `uv.lock` stays unchanged. A cold first import of the stack takes about 2 s (the subprocess probes).

## Checks

Every check is a pytest test in `spikes/llm-compat/tests/`. The guard (`spike/guard.py`) is installed for the
whole session before any test module is imported. It refuses non-loopback `connect` **and name resolution**,
so not even a DNS query leaves the process. It fails the test at teardown even if a library swallowed the
error. Evidence lines are printed with `EVIDENCE` (visible with `-s`).

| # | Check | Result |
|---|---|---|
| 1 | Import with offline env | **pass** |
| 1b | Import without offline env | **pass** (documents the need for D10) |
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
`langgraph.checkpoint.postgres.aio`, with the guard installed before the first import:

```
EVIDENCE probe env=offline: {'imported': [...all 4...], 'attempts': [], 'error': None, 'returncode': 0}
EVIDENCE probe env=none:    {'imported': [...all 4...], 'attempts': ['resolve raw.githubusercontent.com'], 'error': None, 'returncode': 0}
```

- **With** the D10 variables: no attempt at all.
- **Without** them: LiteLLM tries to reach `raw.githubusercontent.com` during import. `litellm/__init__.py`
  defines three such URLs (the model cost map, the Anthropic beta headers config and the autorouter
  presets), plus a blog RSS feed on `docs.litellm.ai`. Only one resolution was recorded during import. The
  spike did not investigate whether the other URLs are fetched lazily or skipped after the first failure.
  The import still succeeds, so LiteLLM fails open to its bundled data.

This is why the variables are mandatory: without them, every process start sends a request (and the client's
IP) to GitHub, and the cost map it downloads can change at runtime.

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
  versions equal the lock. litellm 1.110.2 artifacts in `uv.lock`:

  | Artifact | sha256 |
  |---|---|
  | `litellm-1.110.2.tar.gz` | `a483c8d3078c1bd27a9fe9c831ac2ce09d41b728a7ea6e9a3ce48db276edeef5` |
  | `…-cp310-abi3-macosx_11_0_arm64.whl` | `a002de994ff50f9b72443e8a78b0731783f8bb14898dc6b473acba89128eb769` |
  | `…-cp310-abi3-macosx_10_12_x86_64.whl` | `b219de9b88c483fe40ebe0ec580a1cd3ada8417e5b18118fb0af59f0fd4071b0` |
  | `…-cp310-abi3-manylinux_2_28_x86_64.whl` | `9d94d1c7d524b6fd10c14f9c8c6c4f0ac31705f9964ac59dcfd8337c046d8917` |
  | `…-cp310-abi3-manylinux_2_28_aarch64.whl` | `4e877371f0bb90623f112731c55a2d71acc3fbccbc57bfc7ef9346bd1af0f214` |
  | `…-cp310-abi3-musllinux_1_2_x86_64.whl` | `507fe440514f4234434b3e4cc60952b5253058c8f0c20afaa462f583260a9a24` |
  | `…-cp310-abi3-musllinux_1_2_aarch64.whl` | `4a60695eb840bcb040f09ff2c67581f7b4bd0386cf568c282b532924225719cf` |
  | `…-cp310-abi3-win_amd64.whl` | `7db952ab951f6fd59d7b88706f0a5794d2d3b4fde7a47f0bdc7e1effd4d61502` |

  The wheels are platform-specific because litellm 1.110.2 contains one compiled Rust extension,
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

**F3. `num_retries=0` alone already stops the OpenAI SDK layer in 1.110.2.** That is one attempt even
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

These are exact `==` pins (D2), each at least 7 days old on 2026-11-28:

```
litellm==1.110.2
langchain-core==1.8.4
langchain-litellm==0.11.2
langgraph==1.2.24
langgraph-checkpoint-postgres==3.2.1   # M06, when the checkpointer arrives
psycopg[binary]==3.3.9                 # M06
psycopg-pool==3.3.3                    # M06
```

M01 should re-check the 7-day rule and the advisories on the day it adds them. GHSA-w5h5-479w-p5hx is
fixed in litellm 1.111.0, and by then 1.111.x may qualify. The app should also adopt the spike's
`exclude-newer` approach, so transitive packages follow the same rule.

## Open risks

- **GHSA-w5h5-479w-p5hx (high, fixed in 1.111.0)** affects the pinned version. It concerns Proxy SSO,
  which we never run. Accepting it until 1.111.x is at least 7 days old needs a human decision.
- **Large transitive surface:** boto3, mcp, huggingface-hub, tokenizers, a second HTTP client (`httpx2`)
  and aiohttp, all for providers and features we don't use. LiteLLM includes a compiled Rust extension. It is worth
  revisiting whether a slimmer install is possible, without changing the architecture.
- **What the guard does not see:** sockets opened in C (libpq inside psycopg), raw UDP `sendto` and
  subprocesses. The checkpointer's psycopg traffic was loopback by configuration, not by guard
  enforcement.
- **LiteLLM fails open:** without the offline variables, import still succeeds and silently uses bundled
  data after a refused fetch. A missing variable will not be noticed unless a guard test catches it, so
  M01 needs a startup assertion or a test that the variables are set before `import litellm`.
- **One unguarded import during the spike:** while exploring package paths, one ad-hoc command imported
  `langchain_litellm` without the offline variables or the guard. It may have fetched LiteLLM's remote
  config once from `raw.githubusercontent.com`. No keys or interview data existed in that process. Every
  later command, and every test, ran with the offline environment.
