# M06 spike: the LangGraph PostgreSQL checkpointer

Task: [REA-28 · M06-T02](https://linear.app/ready-indeed/issue/REA-28). Decisions: M06 Technical Decisions D10,
D13 and D14, amendments A1 and A16. Run on 2026-12-11.

Spike code: [`spikes/m06_checkpointer/`](../../../spikes/m06_checkpointer/). Keyless: no LLM, no paid call.

## Verdict

| Decision | Verdict |
|---|---|
| **D13** (packages, pool, `setup()` in `migrate`) | **Go**, with the conditions below |
| **D14** (resume) | **Go for the mechanism. Its claim "completed criterion writes are not re-run" is wrong after a crash**; see the next section |

Conditions for T05 and T06:

1. Decide how the fan-out is bounded (D10). This needs human approval; see "Open decisions".
2. On Windows, anything that opens the psycopg pool needs a selector event loop.
3. Set `LANGGRAPH_STRICT_MSGPACK=true` and name every model in the state and node annotations (recommended).

## Main finding: are successful siblings re-run?

| How the run ended | Finished siblings | Siblings in flight |
|---|---|---|
| One `Send` task raised | **kept, not re-run** | cancelled, run again |
| The run's asyncio task was cancelled (D14 shutdown) | **kept, not re-run** | cancelled, run again |
| The process was killed (crash) | **may be lost and run again** | run again |

A sibling that runs again may already have been billed.

**Why a crash loses finished results.** `max_concurrency` does not only limit nodes. LangGraph gates everything it
submits with the same semaphore, and that includes the checkpoint writes (`langgraph/pregel/_executor.py`,
`AsyncBackgroundExecutor.submit`; `_loop.py`, `put_writes`). With six `Send`s and three slots:

1. c1–c3 hold the slots; c4–c6 wait for one.
2. c1 finishes. Its write joins the queue **behind** c4–c6.
3. The write gets a slot only after every node has started, which is when the fourth node finishes.

A failure or a cancellation hides this, because LangGraph waits for the queued writes before it returns. A killed
process has no such moment.

| Process killed after | Bound by `max_concurrency=3` (D10): stored | Contrast, a semaphore inside the node: stored |
|---|---|---|
| 2 of 6 finished | **none** | c1, c2 |
| 3 of 6 finished | **none** | c1, c2, c3 |
| 4 of 6 finished | c1–c4 | c1–c4 |

`durability="sync"` and `"async"` give the same numbers. Each worker waited 3 s for the writes before it was killed, so
this is not a short race. By the same reasoning, N criteria and 3 slots can lose up to N − 3 finished, paid results;
that extrapolation was not measured.

## Environment and versions

| Item | Value |
|---|---|
| Machine | Windows 11 Pro, CPython 3.14.10, uv 0.13.9 |
| Second run | the same checkout in a Linux container (`python:3.14.10-slim-trixie`, uv 0.13.9) on that machine |
| PostgreSQL | `postgres:18-trixie`, from `scripts/test-db.sh` |

| Package | Version | Released | Newer, but under 7 days old on 2026-12-11 |
|---|---|---|---|
| langgraph-checkpoint-postgres | 3.2.1 | 2026-11-14 | 3.3.0 (12-10; also outside the 3.2.x line) |
| psycopg, psycopg-binary | 3.3.9 | 2026-11-12 | 3.3.10 (12-08) |
| psycopg-pool | 3.3.3 | 2026-09-22 | 3.3.4 (12-08) |
| langgraph / langchain-core | 1.2.24 / 1.8.4 | | the app's exact pins |

## Commands and results

```sh
scripts/test-db.sh start
spikes/m06_checkpointer/check-migrations.sh
cd spikes/m06_checkpointer
APP_TEST_DATABASE_URL=postgresql+asyncpg://app_test:app_test@127.0.0.1:55432/app_test uv run --locked pytest -v -s
```

| Command | Result |
|---|---|
| `pytest` on Windows | **45 passed** (three runs in a row) |
| `pytest` on Linux | **45 passed**, the same stored and re-run sets in the kill scenarios |
| `check-migrations.sh` | **ok**: `scripts/check-migrations.sh` passed at `0008_tool_execution_trace`; a dump of the checkpoint tables is identical before and after |

## Scenarios

Every fake node waits for its own event, so the test, not timing, decides who has finished at the interruption.
"Run again" is what `ainvoke(None, config)` started, with a new pool, saver and graph. `prepare` never ran again.

### One of six tasks fails (`test_partial_failure.py`, `max_concurrency=3`)

| Failure | Finished | In flight | Not started | Results in the checkpoint | Run again on resume |
|---|---|---|---|---|---|
| early: c1 | none | c2, c3 | c4, c5, c6 | none | all 6 |
| middle: c3 | c1, c2 | c4, c5 | c6 | c1, c2 | c3, c4, c5, c6 |
| last: c6 | c1–c5 | none | none | c1–c5 | c6 |

This confirms the `InMemorySaver` trial in the issue comment. The in-node semaphore gives the same table. Details:

- **One more sibling starts after the failure.** The failing node frees its slot, so a waiting sibling (c4 early, c6 in
  the middle) starts, runs to its first real `await` (one loop turn), and is cancelled. That is too short for a
  network call to complete, but T05 should not assume that nothing starts after a failure.
- **A success in the same loop tick** as the failure was kept.
- **The exception text is stored.** LangGraph writes `repr(exception)` to `checkpoint_writes` (`__error__`). So an
  exception that leaves a node must carry safe text only, the same rule as for `report_jobs.error_message`.
- Python logs `RuntimeWarning: coroutine 'arun_with_retry' was never awaited` for siblings that had not started.
  It is harmless.

### The run is interrupted (`test_interruption.py`)

| Scenario | Result |
|---|---|
| asyncio task cancelled after c1, c2 | c1, c2 stored; c3–c6 run again |
| process killed | see "Main finding" |
| process killed, `durability="exit"` | nothing stored, not even the first checkpoint; resume raises `EmptyInputError` |
| resume, no checkpoint for the `thread_id` | `EmptyInputError`, no node runs |

So for D14's "if no checkpoint exists, restart", T06 must check for a checkpoint first (`aget_tuple`) or handle
`EmptyInputError`. A job that was `pending` when the process died is in this state.

### `setup()` (`test_setup.py`, `check-migrations.sh`)

- It works from a separate one-shot process, and a second run changes nothing (four tables, versions 0–9).
- A run without `setup()` raises `UndefinedTable`.
- Alembic leaves the tables alone in a full downgrade and upgrade, so no `include_object` filter is needed (A1).

### Pydantic models in the state (`test_state_roundtrip.py`)

Checked across a failed run and its resume: `CriterionResult` with a nested `EvidenceRef` in the state, and
`CriterionTask` as a `Send` payload.

| `LANGGRAPH_STRICT_MSGPACK` | Models named in the annotations | Models hidden behind `Any` |
|---|---|---|
| `true` | same types, equal values, no warning | plain `dict`, with a "Blocked deserialization" warning |
| `false` (the app today) | same types, equal values, **but a warning: "will be blocked in a future version"** | same types, same warning |

Recommendation for T06: set it to `true`. It is read when langgraph is imported. The node's input annotation
counts too, so the `Send` payload type belongs on the `evaluate_criterion` parameter.

### Pool and settings (`test_pool.py`)

Three full runs at once (9 nodes in parallel, three times one job), with an asyncpg engine querying in the same process:

| Question | Answer |
|---|---|
| Pool size 4 | **confirmed**: enough, no errors. Sizes 1 and 2 also complete; requests just queue |
| `prepare_threshold=0` | **works, but not required**: 5 (psycopg's default) and `None` complete too. `0` means "prepare on first use", not "off". Keep it; it matches LangGraph's own `from_conn_string` |
| `autocommit=True` | **required**: without it `setup()` fails with `ActiveSqlTransaction` (`CREATE INDEX CONCURRENTLY`) |
| `durability="sync"` | **confirmed**, and it must be set: LangGraph's default is `"async"`. The scenarios above did not separate the two; `"exit"` loses everything in a kill |
| psycopg and asyncpg in one process | **confirmed** |

### Windows

psycopg's async mode refuses Windows' default `ProactorEventLoop` (`InterfaceError`); the pool then most likely
reports only a timeout, which would explain the `PoolTimeout` in the M00 spike. The spike runs on
`SelectorEventLoop` there (`spike/db.py`). Docker Compose is not affected. From T06 on,
`uv run uvicorn` and the integration tests on a Windows host will be, unless T06 handles it.

## Lock and dependencies (A16)

| Question | Result |
|---|---|
| Resolves under `exclude-newer = 2026-11-22`? | **Yes**, no exemption needed |
| Versions the app already locks | none changes; `langgraph-checkpoint` 4.3.2 and `ormsgpack` 1.13.1 stay |
| New packages | `langgraph-checkpoint-postgres`, `psycopg`, `psycopg-binary`, `psycopg-pool`; on Windows also `tzdata` |
| Python 3.14 wheels | **Yes**: `psycopg-binary` has `cp314` wheels for Windows, Linux and macOS; the others are pure Python |
| Startup hooks (`.pth`) | none from the new packages |

**orjson 3.13.0.** Four advisories are open, with no fixed release (3.13.0 is the latest): PYSEC-2026-4403 (key
collisions in `loads`), -4404 and -4406 (heap overflow in `dumps`) and -4405 (use after free in `loads`).

- **The checkpointer path does not serialize with orjson.** State goes through `ormsgpack`, the checkpoint row through
  psycopg's `Jsonb`. With `orjson.dumps` and `loads` replaced by functions that raise, a run, a failure and a resume
  still complete.
- In `langgraph-checkpoint-postgres` only the store module uses it, which we do not use.
- The app already installs and imports it (langgraph imports `langgraph_sdk`). T06 adds one more package that
  requires it, but no new use.

## License note

psycopg, psycopg-binary and psycopg-pool are **LGPL-3.0-only**; langgraph-checkpoint-postgres is MIT. They are imported
as unmodified packages. They are recorded in [third-party-licenses.md](../third-party-licenses.md), and psycopg's exception in
[license-exceptions.md](../license-exceptions.md) (REA-134, A17).

## Open decisions (need human approval)

**M06 review (REA-138, 2026-12-12):** all four were decided on 2026-12-11: (1) the semaphore, A18; (2) the D14 wording, in A18 and `reports.md` §10; (3) Windows hosts keep a selector loop, A20; (4) `orjson`, A19. The test change below was made in REA-64.

1. **How to bound the fan-out (D10), before T05.**
   - (a) A semaphore inside `evaluate_criterion`, without `max_concurrency`. Finished results survive a crash. It
     changes D10. **Recommended.**
   - (b) Keep `max_concurrency=3` and accept that a crash can repeat finished, paid calls. D14's text must then say so.
2. **The wording of D14.** Either way, in-flight siblings run again and may be billed twice.
3. **Windows hosts, in T06:** support a selector loop for uvicorn and the tests, or support Docker only.
4. **orjson:** accept the open advisories for T06.

T06 must also change `test_no_checkpoint_tables_exist_after_a_turn` (`tests/integration/test_decision_first_api.py`): it
fails once the test database fixture runs `setup()` (A16).

## Not covered

- The real gateway and provider calls, so actual billing of cancelled calls.
- `migrate` in Compose (T06). Here `setup()` ran as a local one-shot process.
- macOS.
