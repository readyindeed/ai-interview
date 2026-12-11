"""One of six Send tasks fails. What is stored, and what runs again on resume?

Every fake node waits for its own event, so the test decides which siblings have
finished, are in flight or have not started when the failure happens.
"""

import asyncio
from dataclasses import dataclass

import pytest

from spike.db import open_saver, run
from spike.graph import (
    ALL,
    INITIAL,
    CriterionResult,
    FakeProviderError,
    Limit,
    Probe,
    build_graph,
    run_config,
)
from spike.scenarios import Outcome, partial_failure


@dataclass(frozen=True)
class Case:
    finish: list[str]  # released first, one at a time
    fail: str
    in_flight: set[str]
    # The failing node frees its slot, so the next waiting sibling starts before
    # LangGraph cancels the rest.
    starts_late: set[str]


CASES = {
    "early": Case(finish=[], fail="c1", in_flight={"c2", "c3"}, starts_late={"c4"}),
    "middle": Case(finish=["c1", "c2"], fail="c3", in_flight={"c4", "c5"}, starts_late={"c6"}),
    "last": Case(
        finish=["c1", "c2", "c3", "c4", "c5"], fail="c6", in_flight=set(), starts_late=set()
    ),
}


def report(name: str, outcome: Outcome) -> None:
    print(f"EVIDENCE partial failure {name}: {outcome}")


@pytest.mark.parametrize("limit", ["langgraph", "node"])
@pytest.mark.parametrize("name", CASES)
def test_finished_siblings_are_kept_and_the_rest_run_again(
    database_url: str, name: str, limit: Limit
) -> None:
    case = CASES[name]
    outcome = run(partial_failure(database_url, finish=case.finish, fail=case.fail, limit=limit))
    report(f"{name} limit={limit}", outcome)
    finished = set(case.finish)

    assert outcome.finished == finished
    assert outcome.in_flight == case.in_flight
    assert outcome.not_started == set(ALL) - finished - case.in_flight - {case.fail}
    assert outcome.error == "FakeProviderError"
    # In flight at the failure: cancelled, not left running.
    assert outcome.started_after_failure == case.starts_late
    assert outcome.cancelled == case.in_flight | case.starts_late
    # The checkpoint holds exactly the siblings that had finished.
    assert outcome.stored == finished
    # Resume: everything else runs again, finished siblings and `prepare` do not.
    assert outcome.rerun == set(ALL) - finished
    assert outcome.rerun_counts == dict.fromkeys(set(ALL) - finished, 1)
    assert outcome.rerun_prepare == 0
    assert outcome.final == set(ALL)
    assert outcome.peak <= 3


def test_failure_in_the_same_loop_tick_as_a_success(database_url: str) -> None:
    """c1 and c2 are released together: c1 returns and c2 raises back to back."""
    outcome = run(partial_failure(database_url, finish=[], fail="c2", with_failure=["c1"]))
    report("same tick", outcome)
    assert outcome.stored <= {"c1"}
    assert outcome.rerun == set(ALL) - outcome.stored
    assert outcome.final == set(ALL)


def test_what_the_checkpoint_stores_about_the_error(database_url: str) -> None:
    outcome = run(partial_failure(database_url, finish=[], fail="c1"))
    print(f"EVIDENCE stored error: {outcome.stored_errors}")
    # The exception text goes to the database, so it must be safe text.
    assert any("SENTINEL-ERROR-TEXT" in error for error in outcome.stored_errors)


def test_how_far_a_late_sibling_gets(database_url: str) -> None:
    """c1 fails while c2 and c3 run. Each node counts its loop turns until it is cancelled."""

    async def scenario() -> dict[str, int]:
        turns: dict[str, int] = {}

        class Spinning(Probe):
            async def evaluate(self, criterion_id: str) -> CriterionResult:
                if criterion_id == "c1":
                    await asyncio.sleep(0.05)  # c2 and c3 are running by now
                    raise FakeProviderError
                while True:
                    turns[criterion_id] = turns.get(criterion_id, 0) + 1
                    await asyncio.sleep(0)

        async with open_saver(database_url) as (_, saver):
            await saver.setup()
            graph = build_graph(Spinning(), saver)
            with pytest.raises(FakeProviderError):
                await graph.ainvoke(INITIAL, run_config("t"), durability="sync")
        return turns

    turns = run(scenario())
    print(f"EVIDENCE loop turns of c4 before cancellation: {turns.get('c4')}")
    assert "c4" in turns  # it starts, so its code up to the first await runs
    assert turns["c4"] < 10  # too few for a network call to complete
    assert not {"c5", "c6"} & turns.keys()
