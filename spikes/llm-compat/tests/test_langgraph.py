"""Check 4: a two-node LangGraph with async nodes and a conditional edge, no checkpointer."""

import operator
from typing import Annotated, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph


class TurnState(TypedDict):
    question: str
    needs_answer: bool
    trail: Annotated[list[str], operator.add]
    answer: str


async def decide(state: TurnState) -> dict[str, object]:
    return {"needs_answer": state["question"].endswith("?"), "trail": ["decide"]}


async def respond(state: TurnState) -> dict[str, object]:
    return {"answer": f"answer to: {state['question']}", "trail": ["respond"]}


def route(state: TurnState) -> Literal["respond", "__end__"]:
    return "respond" if state["needs_answer"] else END


def build() -> CompiledStateGraph:  # type: ignore[type-arg]
    graph = StateGraph(TurnState)
    graph.add_node("decide", decide)
    graph.add_node("respond", respond)
    graph.add_edge(START, "decide")
    graph.add_conditional_edges("decide", route, ["respond", END])
    graph.add_edge("respond", END)
    return graph.compile()


def _input(question: str) -> TurnState:
    return {"question": question, "needs_answer": False, "trail": [], "answer": ""}


async def test_runs_both_nodes_to_completion() -> None:
    final = await build().ainvoke(_input("How many users?"))
    assert final["trail"] == ["decide", "respond"]
    assert final["answer"] == "answer to: How many users?"


async def test_conditional_edge_can_end_after_the_first_node() -> None:
    final = await build().ainvoke(_input("Thanks."))
    assert final["trail"] == ["decide"]
    assert final["answer"] == ""


async def test_streams_node_updates_in_order() -> None:
    updates = [update async for update in build().astream(_input("Why?"), stream_mode="updates")]
    print(f"EVIDENCE langgraph updates: {updates}")
    assert [next(iter(update)) for update in updates] == ["decide", "respond"]
    assert updates[0]["decide"] == {"needs_answer": True, "trail": ["decide"]}
