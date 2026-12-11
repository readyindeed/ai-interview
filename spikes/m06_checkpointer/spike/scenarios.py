"""The interruption scenarios. Each ends with a resume from a new pool, saver and graph."""

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver

from spike.db import open_saver, run
from spike.graph import ALL, INITIAL, MAX_CONCURRENCY, Limit, Probe, build_graph, run_config

SPIKE_DIR = Path(__file__).resolve().parents[1]
THREAD = "report:job-1"


@dataclass
class Outcome:
    error: str | None = None
    # At the moment of the interruption:
    finished: set[str] = field(default_factory=set)
    in_flight: set[str] = field(default_factory=set)
    not_started: set[str] = field(default_factory=set)
    # After it:
    cancelled: set[str] = field(default_factory=set)
    started_after_failure: set[str] = field(default_factory=set)
    stored: set[str] = field(default_factory=set)
    stored_errors: list[str] = field(default_factory=list)
    peak: int = 0
    # The resume:
    rerun: set[str] = field(default_factory=set)
    rerun_counts: dict[str, int] = field(default_factory=dict)
    rerun_prepare: int = 0
    final: set[str] = field(default_factory=set)


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not condition():  # noqa: ASYNC110 (the probe has no event per condition)
            await asyncio.sleep(0.01)


async def stored_writes(
    saver: BaseCheckpointSaver[Any], thread_id: str = THREAD
) -> tuple[set[str], list[str]]:
    """Criterion results and errors in the latest checkpoint and its pending writes."""
    found = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
    if found is None:
        return set(), []
    results = set(found.checkpoint["channel_values"].get("results", {}))
    errors = []
    for _, channel, value in found.pending_writes or []:
        if channel == "results":
            results |= set(value)
        elif channel == "__error__":
            errors.append(repr(value))
    return results, errors


async def reach(probe: Probe, finish: list[str]) -> None:
    """Let ``finish`` complete one at a time, then wait until every slot is busy again."""
    for done, criterion_id in enumerate(["", *finish]):
        if criterion_id:
            probe.release(criterion_id)
        expected = min(len(ALL), done + MAX_CONCURRENCY)
        await until(
            lambda expected=expected, done=done: (  # type: ignore[misc]
                len(probe.started) == expected and len(probe.finished) == done
            )
        )


async def _interrupt(
    url: str,
    probe: Probe,
    finish: list[str],
    interrupt: Callable[[asyncio.Task[Any]], None],
    limit: Limit,
) -> Outcome:
    async with open_saver(url) as (_, saver):
        await saver.setup()
        graph = build_graph(probe, saver, limit=limit)
        task = asyncio.create_task(
            graph.ainvoke(INITIAL, run_config(THREAD, limit), durability="sync")
        )
        await reach(probe, finish)
        started = set(probe.started)
        outcome = Outcome(
            finished=set(probe.finished),
            in_flight=started - probe.finished - {probe.fail},
            not_started=set(ALL) - started,
        )
        interrupt(task)
        # A cancelled task's CancelledError comes back as a result here.
        (error,) = await asyncio.gather(task, return_exceptions=True)
        outcome.error = type(error).__name__
        outcome.cancelled = set(probe.cancelled)
        outcome.started_after_failure = set(probe.started) - started
        outcome.peak = probe.peak
        outcome.stored, outcome.stored_errors = await stored_writes(saver)
    resumed = await resume(url)
    outcome.rerun = resumed.rerun
    outcome.rerun_counts = resumed.rerun_counts
    outcome.rerun_prepare = resumed.rerun_prepare
    outcome.final = resumed.final
    return outcome


async def partial_failure(
    url: str,
    *,
    finish: list[str],
    fail: str,
    with_failure: list[str] | None = None,
    limit: Limit = "langgraph",
) -> Outcome:
    """``fail`` raises after ``finish``; ``with_failure`` are released just before it."""
    probe = Probe(hold=ALL, fail=fail)
    return await _interrupt(
        url, probe, finish, lambda _: probe.release(*(with_failure or []), fail), limit
    )


async def cancelled_run(url: str, limit: Limit) -> Outcome:
    return await _interrupt(url, Probe(hold=ALL), ["c1", "c2"], lambda task: task.cancel(), limit)


async def resume(url: str, *, thread_id: str = THREAD, setup: bool = False) -> Outcome:
    outcome = Outcome()
    probe = Probe()
    async with open_saver(url) as (_, saver):
        if setup:
            await saver.setup()
        graph = build_graph(probe, saver)
        try:
            state = await graph.ainvoke(None, run_config(thread_id), durability="sync")
            outcome.final = set(state["results"])
        except Exception as error:  # the spike reports whatever comes
            outcome.error = type(error).__name__
    outcome.rerun = set(probe.started)
    outcome.rerun_counts = dict(probe.started)
    outcome.rerun_prepare = probe.prepared
    return outcome


async def killed_worker(url: str, durability: str, limit: Limit, finished: int) -> set[str]:
    """Start a run in another process and kill that process once ``finished`` nodes are done.

    The worker first gives their writes 3 s to reach the database. Returns what is stored.
    """
    async with open_saver(url) as (_, saver):
        await saver.setup()
        worker = subprocess.Popen(  # noqa: S603, ASYNC220 (our own module; a test helper)
            [sys.executable, "-m", "spike.scenarios", durability, limit, str(finished)],
            cwd=SPIKE_DIR,
            env={**os.environ, "APP_DATABASE_URL": url},
            stdout=subprocess.PIPE,
            text=True,
        )
        assert worker.stdout is not None  # noqa: S101
        ready = await asyncio.to_thread(worker.stdout.readline)
        # Kill the PID the worker reports: on Windows, sys.executable in a venv is
        # a launcher and the real interpreter is its child. SIGTERM there is
        # TerminateProcess, so no Python cleanup runs on either system.
        os.kill(int(ready.split()[1]), getattr(signal, "SIGKILL", signal.SIGTERM))
        await asyncio.to_thread(worker.wait, 10)
        worker.stdout.close()
        stored, _ = await stored_writes(saver)
        return stored


async def _worker(url: str, durability: str, limit: Limit, finished: int) -> None:
    probe = Probe(hold=ALL)
    async with open_saver(url) as (_, saver):
        graph = build_graph(probe, saver, limit=limit)
        task = asyncio.create_task(
            graph.ainvoke(INITIAL, run_config(THREAD, limit), durability=durability)
        )
        await reach(probe, list(ALL[:finished]))
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if await stored_writes(saver) == (set(ALL[:finished]), []):
                break
            await asyncio.sleep(0.05)
        print(f"READY {os.getpid()}", flush=True)
        await task


if __name__ == "__main__":
    run(_worker(os.environ["APP_DATABASE_URL"], sys.argv[1], sys.argv[2], int(sys.argv[3])))  # type: ignore[arg-type]
