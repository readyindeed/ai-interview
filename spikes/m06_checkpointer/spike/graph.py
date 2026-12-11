"""A fake report graph shaped like M06 D10: prepare -> Send x 6 -> validate. No LLM."""

import asyncio
from collections import Counter
from typing import Annotated, Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from pydantic import BaseModel

ALL = ("c1", "c2", "c3", "c4", "c5", "c6")
MAX_CONCURRENCY = 3


class EvidenceRef(BaseModel):
    alias: str
    node_ids: list[str]


class CriterionResult(BaseModel):
    criterion_id: str
    status: Literal["scored", "not_addressed", "insufficient_evidence"]
    score: int | None
    evidence_refs: list[EvidenceRef]


class CriterionTask(BaseModel):
    """The payload of one Send."""

    criterion_id: str
    weight: int


class FakeProviderError(Exception):
    pass


def result_for(criterion_id: str) -> CriterionResult:
    return CriterionResult(
        criterion_id=criterion_id,
        status="scored",
        score=3,
        evidence_refs=[EvidenceRef(alias="M1", node_ids=["n1", "n2"])],
    )


def merge_results(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Keyed by criterion ID, so a re-run replaces a result and never duplicates it."""
    return {**old, **new}


class ReportState(TypedDict):
    criterion_ids: list[str]
    results: Annotated[dict[str, CriterionResult], merge_results]
    validated: bool


class LooseState(TypedDict):
    """The same data, but no annotation names the Pydantic models."""

    criterion_ids: list[str]
    results: Annotated[dict[str, Any], merge_results]
    validated: bool


INITIAL: dict[str, Any] = {"criterion_ids": list(ALL), "results": {}, "validated": False}


class Probe:
    """Controls the fake nodes and records what they did.

    ``hold``: these nodes wait until ``release``d. ``fail``: this node raises.
    """

    def __init__(self, *, hold: tuple[str, ...] = (), fail: str | None = None) -> None:
        self.fail = fail
        self._gates = {criterion_id: asyncio.Event() for criterion_id in hold}
        self.prepared = 0
        self.started: Counter[str] = Counter()
        self.finished: set[str] = set()
        self.cancelled: set[str] = set()
        self.task_types: dict[str, str] = {}
        self.peak = 0
        self._running = 0

    def release(self, *criterion_ids: str) -> None:
        for criterion_id in criterion_ids:
            self._gates[criterion_id].set()

    async def evaluate(self, criterion_id: str) -> CriterionResult:
        self.started[criterion_id] += 1
        self._running += 1
        self.peak = max(self.peak, self._running)
        try:
            if gate := self._gates.get(criterion_id):
                await gate.wait()
            if criterion_id == self.fail:
                raise FakeProviderError("SENTINEL-ERROR-TEXT from the provider")
            self.finished.add(criterion_id)
            return result_for(criterion_id)
        except asyncio.CancelledError:
            self.cancelled.add(criterion_id)
            raise
        finally:
            self._running -= 1


type Limit = Literal["langgraph", "node"]


def run_config(thread_id: str, limit: Limit = "langgraph") -> dict[str, Any]:
    config: dict[str, Any] = {"configurable": {"thread_id": thread_id}}
    if limit == "langgraph":
        # A top-level key, not inside "configurable".
        config["max_concurrency"] = MAX_CONCURRENCY
    return config


def build_graph(
    probe: Probe,
    saver: BaseCheckpointSaver[Any] | None,
    *,
    schema: type = ReportState,
    limit: Limit = "langgraph",
) -> Any:
    """``limit``: who bounds the fan-out. D10 uses LangGraph's ``max_concurrency``;
    "node" is the contrast, a semaphore that only the evaluate node takes."""
    slots = asyncio.Semaphore(MAX_CONCURRENCY if limit == "node" else len(ALL))

    async def prepare(state: LooseState) -> dict[str, Any]:
        probe.prepared += 1
        return {}

    def fan_out(state: LooseState) -> list[Send]:
        return [
            Send("evaluate_criterion", CriterionTask(criterion_id=c, weight=2))
            for c in state["criterion_ids"]
        ]

    async def work(task: Any) -> dict[str, Any]:
        # Under strict msgpack an unregistered payload comes back as a plain dict.
        criterion_id = task["criterion_id"] if isinstance(task, dict) else task.criterion_id
        probe.task_types[criterion_id] = type(task).__name__
        async with slots:
            return {"results": {criterion_id: await probe.evaluate(criterion_id)}}

    # LangGraph derives its msgpack allowlist from the state schema and from each
    # node's input annotation, so the typed graph needs a typed node.
    async def typed_evaluate(task: CriterionTask) -> dict[str, Any]:
        return await work(task)

    async def loose_evaluate(task: Any) -> dict[str, Any]:
        return await work(task)

    async def validate(state: LooseState) -> dict[str, Any]:
        return {"validated": set(state["results"]) == set(state["criterion_ids"])}

    builder = StateGraph(schema)
    builder.add_node("prepare", prepare)
    builder.add_node(
        "evaluate_criterion", typed_evaluate if schema is ReportState else loose_evaluate
    )
    builder.add_node("validate", validate)
    builder.add_edge(START, "prepare")
    builder.add_conditional_edges("prepare", fan_out, ["evaluate_criterion"])
    builder.add_edge("evaluate_criterion", "validate")
    builder.add_edge("validate", END)
    # No RetryPolicy: the gateway owns retries (M01).
    return builder.compile(checkpointer=saver)
