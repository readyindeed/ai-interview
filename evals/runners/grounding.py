"""Runs canvas grounding cases through a decision arm (M04 D16; REA-94).

A ``CanvasGroundingCase`` is one decision turn in a later phase, with the
candidate's canvas. The question is whether the decision uses the design: does
it probe the gaps of an incomplete design, accept a sound alternative, cite only
nodes that exist, and ignore instructions hidden in labels?

**Seeding** goes through the app's own services, never around them:

1. ``seed_case`` (the decision runner's): a session in the case's phase, with
   its history as completed turns and its recorded coverage.
2. ``canvas.service.save_draft`` with ``If-Match: "0"`` stores the case's graph
   and a **marker layout** (below) as the candidate's draft, as the editor's
   first save would (D8). An empty canvas saves nothing: the turn freezes the
   empty graph at version 0, as for a candidate who never drew.
3. ``service.begin_turn`` freezes the draft into the turn's revision (D10).

Then the arm's decision call runs exactly as in the decision runner (``decide``:
the turn's context with the canvas from the frozen revision, the budgeted pack,
the structured call and the guard). The turn is marked ``cancelled``: nothing is
committed. A grounding arm is a ``component: decision`` arm (D16: "decision call
with canvas context"), so no reply is generated.

**The marker layout** gives every node and edge layout values that appear
nowhere else: coordinates such as ``41000.375``, sizes such as ``171.0625`` and
handles such as ``lyt-src-e1``. The ``no_layout_in_context`` check then looks
for these strings in the decision messages as sent (D11: no coordinates, sizes
or handles reach a model).

**Fake mode** replays the case's ``fake_decision`` (its evidence placeholders
replaced by the stored message ids). It checks the wiring, not grounding: each
fixture is written for its case.
"""

import time
import uuid
from dataclasses import dataclass
from typing import Any

from app.canvas import service as canvas_service
from app.canvas.schemas import CanvasLayoutV1, SemanticGraphV1
from app.config import Settings
from app.content.loader import ScenarioCatalog
from app.interview import service
from app.interview.domain.decision import ApprovedAction, GuardAdjustment, InterviewDecision
from app.interview.service import Sessionmaker
from app.interview.turn_attempt import TurnAttempt
from app.llm.contracts import ChatMessage, Correlation
from app.llm.errors import LlmError
from app.settings.credentials import CredentialStore
from evals.dataset import CanvasGroundingCase
from evals.experiment import Arm
from evals.runners.baseline import CallRecord, read_calls
from evals.runners.decision import decide, gateway_factory, seed_case

# Layout values no projection, prompt or case contains (module docstring).
_X = 41000.375
_Y = -31000.625
_W = 171.0625
_H = 63.4375
_STEP = 1000


@dataclass(frozen=True)
class GroundingRun:
    """One grounding case through one decision arm."""

    case: CanvasGroundingCase
    arm: Arm
    session_id: uuid.UUID
    outcome: str
    calls: tuple[CallRecord, ...]
    # The frozen revision the turn references (``None`` if the turn has none).
    revision_no: int | None = None
    # The marker layout's values as strings (``layout_markers``).
    layout_markers: tuple[str, ...] = ()
    # The decision call's messages as sent (empty when the call was not built).
    decision_messages: tuple[ChatMessage, ...] = ()
    context_meta: dict[str, object] | None = None
    decision: InterviewDecision | None = None
    approved: ApprovedAction | None = None
    adjustments: tuple[GuardAdjustment, ...] = ()
    # Wall clock of the context, the decision call and the guard.
    decision_path_ms: float | None = None


def marker_layout(graph: SemanticGraphV1) -> CanvasLayoutV1:
    """A valid layout (D6) for every node and edge of ``graph``, with marker values."""
    nodes: dict[str, Any] = {}
    for index, node in enumerate(graph.nodes):
        nodes[node.id] = {
            "x": _X + _STEP * index,
            "y": _Y - _STEP * index,
            "w": _W + index,
            "h": _H + index,
        }
    edges = {
        edge.id: {"source_handle": f"lyt-src-{edge.id}", "target_handle": f"lyt-tgt-{edge.id}"}
        for edge in graph.edges
    }
    return CanvasLayoutV1.model_validate({"nodes": nodes, "edges": edges})


def layout_markers(layout: CanvasLayoutV1) -> tuple[str, ...]:
    """Every value of ``layout`` as the string a leak would show."""
    markers: list[str] = []
    for node in layout.nodes.values():
        markers += [repr(v) for v in (node.x, node.y, node.w, node.h) if v is not None]
    for edge in layout.edges.values():
        markers += [h for h in (edge.source_handle, edge.target_handle) if h is not None]
    return tuple(markers)


async def save_canvas(
    sessionmaker: Sessionmaker,
    session_id: uuid.UUID,
    graph: SemanticGraphV1,
    layout: CanvasLayoutV1,
) -> None:
    """The editor's first save: the whole draft with ``If-Match: "0"`` (D8).

    The only canvas write of the evals: the tool runner seeds its cases' canvas
    through it too (REA-92), so the write allowlist names this module alone."""
    async with sessionmaker() as db, db.begin():
        saved = await canvas_service.save_draft(db, session_id, 0, graph, layout)
    if not isinstance(saved, int):
        raise RuntimeError("the new session's canvas draft was not at version 0")


async def _revision_no(sessionmaker: Sessionmaker, turn_id: uuid.UUID) -> int | None:
    async with sessionmaker() as db:
        revision = await canvas_service.get_turn_revision(db, turn_id)
    return None if revision is None else revision.revision_no


async def run_grounding_case(
    sessionmaker: Sessionmaker,
    *,
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    provider: str,
    case: CanvasGroundingCase,
    arm: Arm,
) -> GroundingRun:
    """Runs ``case`` through the decision arm ``arm`` in a new session."""
    if arm.component != "decision":
        raise ValueError("a grounding case runs through a component: decision arm")
    seeded = await seed_case(
        sessionmaker,
        settings=settings,
        credentials=credentials,
        catalog=catalog,
        provider=provider,
        case=case,
        workflow_version=arm.workflow_version,
    )
    graph = case.graph()
    layout = marker_layout(graph)
    if graph.nodes:
        await save_canvas(sessionmaker, seeded.session_id, graph, layout)
    begun = await service.begin_turn(
        sessionmaker,
        session_id=seeded.session_id,
        client_turn_id=uuid.uuid4(),
        content=case.candidate_message,
        workflow_version=arm.workflow_version,
    )
    revision_no = await _revision_no(sessionmaker, begun.turn.id)
    answer = case.fake_decision.render(
        history_ids=seeded.history_ids, current_id=str(begun.candidate.id)
    )
    factory = gateway_factory(settings, credentials, arm, [answer])
    correlation = Correlation(
        session_id=seeded.session_id,
        turn_id=begun.turn.id,
        request_id=f"eval:{case.id}:{arm.id}",
    )
    common: dict[str, Any] = {
        "case": case,
        "arm": arm,
        "session_id": seeded.session_id,
        "revision_no": revision_no,
        "layout_markers": layout_markers(layout),
    }
    attempt = TurnAttempt(sessionmaker, begun)
    started = time.perf_counter()
    try:
        gateway = factory(seeded.provider, seeded.model_config, attempt.record, None)
        try:
            called = await decide(sessionmaker, arm, begun, gateway, correlation, attempt.attempt)
        except LlmError as error:
            elapsed = (time.perf_counter() - started) * 1000
            return GroundingRun(
                **common,
                outcome=f"error:{error.code}",
                calls=await read_calls(sessionmaker, begun.turn.id),
                decision_path_ms=elapsed,
            )
        elapsed = (time.perf_counter() - started) * 1000
    finally:
        # Nothing of a component run is committed.
        await attempt.cancel()
    return GroundingRun(
        **common,
        outcome="completed",
        calls=await read_calls(sessionmaker, begun.turn.id),
        decision_messages=tuple(called.prepared.messages),
        context_meta=called.prepared.context_meta,
        decision=called.decision,
        approved=called.approved,
        adjustments=called.adjustments,
        decision_path_ms=elapsed,
    )
