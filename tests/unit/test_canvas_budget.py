"""The canvas token target and the degrade order (M04 D12; REA-75).

Over ``CANVAS_TOKEN_TARGET`` the projection drops descriptions, then
attributes; IDs, types, labels and edges always stay. The step is recorded as a
``canvas_projection_degraded`` event in the call's ``context_meta`` and logged.
The canvas is P1, so the D10 compression never shortens it: when the whole
context still does not fit, the call fails with ``context_budget_exceeded``.

The counts use the fake adapter's estimate (``ceil(chars / 4)`` + 4 per
message), the same as every keyless test: no LiteLLM, no provider call.
"""

import uuid
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
import structlog

from app.canvas.projection import render_canvas_context
from app.canvas.schemas import SemanticGraphV1
from app.context import compression
from app.context.budget import Budget, CanvasProjectionDegraded, GatewayTokenCounter
from app.context.compression import fit_pack
from app.context.limits import CANVAS_TOKEN_TARGET
from app.interview.context_policy import decision_pack
from app.interview.domain.phases import Phase
from app.interview.service import TurnCanvas
from app.interview.workflow import packing
from app.interview.workflow.packing import fit_canvas_projection, prepare_decision, prepare_response
from app.interview.workflow.prompts import render_pack
from app.llm.contracts import ChatMessage, ModelConfig
from app.llm.errors import LlmError
from app.llm.fake import FakeLlmAdapter
from app.llm.gateway import LlmGateway
from tests.unit.test_context_policy import approved, turn_context

REVISION_ID = uuid.UUID("00000000-0000-4000-8000-000000000002")
MODELS = ModelConfig(fast="fast-model", balanced="balanced-model", quality="quality-model")
LOG_IDS = {"session_id": "s-1", "turn_id": "t-1", "request_id": "r-1", "attempt": 1}


@pytest.fixture(autouse=True)
def fresh_loggers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """As in ``test_workflow_turn_graph``: a logger cached here would hide later
    tests' lines from ``capture_logs``, and one cached earlier would hide these."""
    cached = structlog.get_config()["cache_logger_on_first_use"]
    structlog.configure(cache_logger_on_first_use=False)
    for module in (packing, compression):
        monkeypatch.setattr(module, "logger", structlog.stdlib.get_logger(module.__name__))
    yield
    structlog.configure(cache_logger_on_first_use=cached)


def gateway() -> LlmGateway:
    return LlmGateway("openai", FakeLlmAdapter("openai", script=[]), model_config=MODELS)


def big_graph(nodes: int, *, description: bool, attributes: int) -> SemanticGraphV1:
    data: dict[str, Any] = {"schema_version": 1, "nodes": [], "edges": []}
    for n in range(1, nodes + 1):
        node: dict[str, Any] = {"id": f"n{n}", "type": "service", "label": f"Service {n:03d}"}
        if description:
            node["description"] = ("Handles requests and talks to the next tier. " * 6)[:280]
        if attributes:
            node["attributes"] = {f"attr_{i}": "x" * 60 for i in range(attributes)}
        data["nodes"].append(node)
    for e in range(1, nodes):
        data["edges"].append(
            {"id": f"e{e}", "source": f"n{e}", "target": f"n{e + 1}", "kind": "sync_request"}
        )
    return SemanticGraphV1.model_validate(data)


async def fit(graph: SemanticGraphV1, target: int = CANVAS_TOKEN_TARGET) -> Any:
    return await fit_canvas_projection(
        TurnCanvas(revision_id=REVISION_ID, revision_no=2, graph=graph),
        counter=GatewayTokenCounter(gateway()),
        model="fast-model",
        target=target,
    )


async def tokens(graph: SemanticGraphV1, level: str) -> int:
    """The projection alone, as one system message: what the target is checked against."""
    content = render_canvas_context(graph, 2, level).content  # type: ignore[arg-type]
    estimate = await GatewayTokenCounter(gateway()).count(
        model="fast-model", messages=[ChatMessage(role="system", content=content)]
    )
    return estimate.tokens


# --- The degrade order --------------------------------------------------------------------


async def test_a_small_graph_stays_full_and_records_nothing() -> None:
    result = await fit(big_graph(5, description=True, attributes=2))
    assert (result.detail_level, result.event) == ("full", None)


async def test_descriptions_go_first() -> None:
    graph = big_graph(40, description=True, attributes=1)
    full, no_desc = await tokens(graph, "full"), await tokens(graph, "no_descriptions")
    assert no_desc <= CANVAS_TOKEN_TARGET < full
    result = await fit(graph)
    assert result.detail_level == "no_descriptions"
    assert result.event == CanvasProjectionDegraded(
        item_id="candidate_canvas",
        from_level="full",
        to_level="no_descriptions",
        tokens_before=full,
        tokens_after=no_desc,
        target=CANVAS_TOKEN_TARGET,
    )


async def test_then_attributes_and_every_id_and_label_stays() -> None:
    graph = big_graph(100, description=True, attributes=8)
    labels_only = await tokens(graph, "labels_only")
    assert labels_only <= CANVAS_TOKEN_TARGET < await tokens(graph, "no_descriptions")
    result = await fit(graph)
    assert result.detail_level == "labels_only"
    assert result.event is not None
    assert (result.event.from_level, result.event.to_level) == ("full", "labels_only")
    assert result.event.tokens_after == labels_only
    content = render_canvas_context(graph, 2, result.detail_level).content
    for node in graph.nodes:
        assert f'{node.id} [service] "{node.label}"' in content
    for edge in graph.edges:
        assert f"{edge.id} {edge.source}->{edge.target} [sync_request]" in content


async def test_labels_only_is_the_floor_even_over_the_target() -> None:
    """The target is soft: the call's budget decides, never a cut mid-graph."""
    graph = big_graph(100, description=False, attributes=0)
    result = await fit(graph, target=10)
    assert result.detail_level == "labels_only"
    assert result.event is not None and result.event.tokens_after > 10


def test_the_event_serializes_with_d12s_from_and_to_keys() -> None:
    event = CanvasProjectionDegraded(
        item_id="candidate_canvas",
        from_level="full",
        to_level="labels_only",
        tokens_before=3,
        tokens_after=2,
        target=1,
    )
    dumped = event.model_dump(mode="json")
    assert dumped == {
        "type": "canvas_projection_degraded",
        "item_id": "candidate_canvas",
        "from": "full",
        "to": "labels_only",
        "tokens_before": 3,
        "tokens_after": 2,
        "target": 1,
    }
    assert CanvasProjectionDegraded.model_validate(dumped) == event


# --- In a prepared call ------------------------------------------------------------------


def deep_dive(graph: SemanticGraphV1) -> Any:
    return replace(
        turn_context(Phase.DEEP_DIVE),
        canvas=TurnCanvas(revision_id=REVISION_ID, revision_no=2, graph=graph),
    )


async def test_a_prepared_call_records_and_logs_the_degrade() -> None:
    graph = big_graph(100, description=True, attributes=8)
    context = deep_dive(graph)
    with structlog.testing.capture_logs() as logs:
        decision = await prepare_decision(gateway(), context, log_context=LOG_IDS)
        response = await prepare_response(gateway(), context, approved(), log_context=LOG_IDS)
    for prepared in (decision, response):
        (event,) = prepared.context_meta["events"]
        assert (event["type"], event["from"], event["to"]) == (
            "canvas_projection_degraded",
            "full",
            "labels_only",
        )
        assert event["tokens_after"] <= CANVAS_TOKEN_TARGET < event["tokens_before"]
        expected = render_canvas_context(graph, 2, "labels_only").content
        assert expected in prepared.messages[0].content
        (item,) = [i for i in prepared.context_meta["items"] if i["item_id"] == "candidate_canvas"]
        assert (item["priority"], item["action"]) == (1, "kept")
    logged = [e for e in logs if e["event"] == "canvas_projection_degraded"]
    assert [e["task"] for e in logged] == ["decision", "response"]
    for entry in logged:
        assert (entry["from_level"], entry["to_level"]) == ("full", "labels_only")
        assert entry["turn_id"] == "t-1"
        # Counts only, never content; and no key with "token" (the M00 redaction masks it).
        assert not any("token" in key for key in entry)
        assert "Service 001" not in str(entry)


async def test_a_call_without_a_degrade_has_no_events() -> None:
    prepared = await prepare_decision(
        gateway(), deep_dive(big_graph(3, description=True, attributes=1)), log_context=LOG_IDS
    )
    assert prepared.context_meta["events"] == []


async def test_the_counts_view_is_never_measured_or_degraded() -> None:
    context = replace(
        turn_context(Phase.REQUIREMENTS_CLARIFICATION),
        canvas=TurnCanvas(
            revision_id=REVISION_ID,
            revision_no=2,
            graph=big_graph(100, description=True, attributes=8),
        ),
    )
    prepared = await prepare_decision(gateway(), context, log_context=LOG_IDS)
    assert prepared.context_meta["events"] == []
    assert "summary: 100 nodes, 99 edges\n" in prepared.messages[0].content


# --- When even the essential context cannot fit ----------------------------------------


async def test_an_oversize_canvas_is_context_budget_exceeded_never_cut() -> None:
    graph = big_graph(100, description=False, attributes=0)
    pack = decision_pack(deep_dive(graph), canvas_detail="labels_only")
    canvas_tokens = await tokens(graph, "labels_only")
    budget = Budget(
        task="decision", provider="openai", W=10_000, R=1024, m=0.15, input_budget=canvas_tokens - 1
    )
    with pytest.raises(LlmError) as raised:
        await fit_pack(
            pack,
            budget=budget,
            model="fast-model",
            counter=GatewayTokenCounter(gateway()),
            render=render_pack,
        )
    assert raised.value.code == "context_budget_exceeded"


async def test_the_degraded_pack_still_reaches_the_essential_items() -> None:
    """A degraded projection is a smaller P1 item; nothing else changes."""
    graph = big_graph(100, description=True, attributes=8)
    context = deep_dive(graph)
    full = decision_pack(context)
    degraded = decision_pack(context, canvas_detail="labels_only")
    assert [i.id for i in full.items] == [i.id for i in degraded.items]
    differs = [a.id for a, b in zip(full.items, degraded.items, strict=True) if a != b]
    assert differs == ["candidate_canvas"]
