"""The run is interrupted mid-fan-out: cancelled in-process, or killed as a process."""

import pytest

from spike.db import run
from spike.graph import ALL, Limit
from spike.scenarios import cancelled_run, killed_worker, resume


@pytest.mark.parametrize("limit", ["langgraph", "node"])
def test_cancelled_task(database_url: str, limit: Limit) -> None:
    outcome = run(cancelled_run(database_url, limit))
    print(f"EVIDENCE cancelled limit={limit}: {outcome}")
    assert outcome.error == "CancelledError"
    assert outcome.cancelled == {"c3", "c4", "c5"}
    assert outcome.stored == {"c1", "c2"}
    assert outcome.rerun == {"c3", "c4", "c5", "c6"}
    assert outcome.rerun_prepare == 0
    assert outcome.final == set(ALL)


@pytest.mark.parametrize("durability", ["sync", "async"])
@pytest.mark.parametrize(
    ("limit", "finished", "kept"),
    [
        # max_concurrency also gates the checkpoint writes (langgraph
        # pregel/_executor.py, `submit`). They queue behind the waiting nodes, so
        # a kill loses finished results until a slot is free of nodes.
        ("langgraph", 2, 0),
        ("langgraph", 3, 0),
        ("langgraph", 4, 4),
        # The contrast: a semaphore inside the node leaves the writes alone.
        ("node", 2, 2),
        ("node", 3, 3),
        ("node", 4, 4),
    ],
)
def test_killed_process(
    database_url: str, durability: str, limit: Limit, finished: int, kept: int
) -> None:
    stored = run(killed_worker(database_url, durability, limit, finished))
    resumed = run(resume(database_url))
    print(
        f"EVIDENCE killed durability={durability} limit={limit} finished={finished}: "
        f"stored={sorted(stored)} rerun={sorted(resumed.rerun)}"
    )
    assert stored == set(ALL[:kept])
    assert resumed.rerun == set(ALL[kept:])
    assert resumed.rerun_prepare == 0
    assert resumed.final == set(ALL)


def test_killed_process_with_exit_durability_loses_everything(database_url: str) -> None:
    """The contrast: with "exit" nothing is written until the graph ends."""
    stored = run(killed_worker(database_url, "exit", "langgraph", 4))
    resumed = run(resume(database_url))
    print(f"EVIDENCE killed durability=exit: stored={sorted(stored)} {resumed}")
    assert stored == set()
    assert resumed.error == "EmptyInputError"


def test_resume_without_a_checkpoint(database_url: str) -> None:
    resumed = run(resume(database_url, thread_id="never-started", setup=True))
    print(f"EVIDENCE resume without checkpoint: {resumed}")
    assert resumed.error == "EmptyInputError"
    assert resumed.rerun == set()
