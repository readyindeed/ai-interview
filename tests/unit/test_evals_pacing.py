"""Call pacing inside a report run (REA-145).

``PacedSlots`` replaces the report graph's criterion semaphore in a live eval
run: at most ``value`` calls at once, as in the app, and each call starts at
least ``pace_seconds`` after the previous one. The clock and the sleep are
parameters, so these tests need no real time.
"""

import asyncio

import pytest

from app.reports.graph import MAX_PARALLEL_CRITERIA, ReportDeps
from evals.pacing import PacedSlots
from evals.runners.report import with_call_pacing


class FakeTime:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


def _slots(time: FakeTime, value: int = 3, pace: float = 4.0) -> PacedSlots:
    return PacedSlots(value, pace_seconds=pace, clock=time.clock, sleep=time.sleep)


async def test_the_first_call_starts_at_once() -> None:
    time = FakeTime()
    async with _slots(time):
        pass
    assert time.sleeps == []


async def test_calls_start_at_least_the_pace_apart() -> None:
    time = FakeTime()
    slots = _slots(time)
    starts: list[float] = []

    async def call() -> None:
        async with slots:
            starts.append(time.now)

    await asyncio.gather(*(call() for _ in range(3)))
    assert starts == [100.0, 104.0, 108.0]


async def test_time_already_passed_counts_toward_the_pace() -> None:
    time = FakeTime()
    slots = _slots(time)
    async with slots:
        pass
    time.now += 3.0
    async with slots:
        pass
    assert time.sleeps == [pytest.approx(1.0)]


async def test_no_more_than_value_calls_run_at_once() -> None:
    time = FakeTime()
    slots = _slots(time, value=2, pace=0.5)
    running = 0
    most = 0
    release = asyncio.Event()

    async def call() -> None:
        nonlocal running, most
        async with slots:
            running += 1
            most = max(most, running)
            await release.wait()
            running -= 1

    tasks = [asyncio.create_task(call()) for _ in range(4)]
    for _ in range(20):
        await asyncio.sleep(0)
    assert running == 2
    release.set()
    await asyncio.gather(*tasks)
    assert most == 2


async def test_a_call_cancelled_while_waiting_gives_its_slot_back() -> None:
    time = FakeTime()
    gate = asyncio.Event()

    async def blocked_sleep(seconds: float) -> None:
        await gate.wait()

    slots = PacedSlots(1, pace_seconds=4.0, clock=time.clock, sleep=blocked_sleep)
    async with slots:
        pass
    waiting = asyncio.create_task(slots.acquire())
    await asyncio.sleep(0)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert not slots.locked()


def test_the_pace_cannot_be_negative() -> None:
    with pytest.raises(ValueError, match="pace_seconds"):
        PacedSlots(3, pace_seconds=-1)


def _deps() -> ReportDeps:
    # The pacing touches the slots only; the other dependencies are never used here.
    unused: object = None
    return ReportDeps(
        gateway=unused,  # type: ignore[arg-type]
        load_input=unused,  # type: ignore[arg-type]
        save=unused,  # type: ignore[arg-type]
        progress=unused,  # type: ignore[arg-type]
        correlation=unused,  # type: ignore[arg-type]
    )


def test_a_run_without_call_pacing_keeps_the_app_s_slots() -> None:
    deps = _deps()
    assert with_call_pacing(deps, 0) is deps


async def test_a_paced_run_keeps_the_app_s_bound_and_paces_its_starts() -> None:
    paced = with_call_pacing(_deps(), 0.01)  # real time: keep it short
    assert isinstance(paced.slots, PacedSlots)
    for _ in range(MAX_PARALLEL_CRITERIA):
        await paced.slots.acquire()
    assert paced.slots.locked()
