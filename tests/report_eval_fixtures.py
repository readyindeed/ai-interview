"""A finished interview as the report evaluator sees it, without a database (REA-47)."""

import uuid
from datetime import UTC, datetime

from app.canvas.repository import EMPTY_LAYOUT, CanvasRevision
from app.canvas.schemas import validate_canvas
from app.content.loader import CONTENT_DIR, load_catalog
from app.content.projection import ReportProjection, ScenarioSnapshot
from app.reports.evidence import ReportInput, TranscriptMessage, select_canvases, sha256
from app.reports.schemas import EvidenceSnapshot
from tests.content_fixtures import SCENARIO_ID

SNAPSHOT = ScenarioSnapshot.from_scenario(load_catalog(CONTENT_DIR).get(SCENARIO_ID))  # type: ignore[arg-type]
SCENARIO = ReportProjection.from_snapshot(SNAPSHOT)
CRITERIA = [c.id for c in SCENARIO.rubric.criteria]

SESSION_ID = uuid.UUID(int=1)
JOB_ID = uuid.UUID(int=2)

INTRO = "problem_introduction"
REQUIREMENTS = "requirements_clarification"
DESIGN = "high_level_design"

type TurnSpec = tuple[str, str, str, int | None]  # phase, candidate, reply, revision_no


def revision(number: int, *labels: str, session_id: uuid.UUID = SESSION_ID) -> CanvasRevision:
    """Revision ``number`` with one node per label (``n1``...), joined in a line (``e1``...)."""
    graph, _ = validate_canvas(
        {
            "schema_version": 1,
            "nodes": [
                {"id": f"n{n}", "type": "service", "label": label}
                for n, label in enumerate(labels, start=1)
            ],
            "edges": [
                {"id": f"e{n}", "source": f"n{n}", "target": f"n{n + 1}", "kind": "sync_request"}
                for n in range(1, len(labels))
            ],
        },
        {"nodes": {}, "edges": {}},
    )
    return CanvasRevision(
        id=uuid.UUID(int=1000 + number),
        session_id=session_id,
        revision_no=number,
        source_draft_version=number,
        schema_version=1,
        content_hash="0" * 64,
        semantic_graph=graph,
        layout=EMPTY_LAYOUT,
        node_count=len(graph.nodes),
        edge_count=len(graph.edges),
        reason="turn_submission",
        created_at=datetime(2026, 12, 11, tzinfo=UTC),
    )


REVISIONS = (revision(1, "draft"), revision(2, "API", "DB"), revision(3, "API", "Cache", "DB"))
TURNS: tuple[TurnSpec, ...] = (
    (INTRO, "I will design a URL shortener.", "Good. What are the requirements?", None),
    (REQUIREMENTS, "Create & redirect. Reads <<< writes?", "Reads dominate.", None),
    (DESIGN, "A first sketch.", "Go on.", 1),
    (DESIGN, "API and a database.", "What about reads?", 2),
)


def report_input(
    turns: tuple[TurnSpec, ...] = TURNS,
    revisions: tuple[CanvasRevision, ...] = REVISIONS,
) -> ReportInput:
    """The turns in order; the last revision is the one at report time. The interview
    finished early in the phase of the last turn."""
    by_number = {r.revision_no: r for r in revisions}
    phases = list(dict.fromkeys(phase for phase, *_ in turns))
    transcript = tuple(
        TranscriptMessage(alias=f"M{n}", role=role, phase=phase, content=content)  # type: ignore[arg-type]
        for n, (phase, role, content) in enumerate(
            (
                (phase, role, content)
                for phase, candidate, reply, _ in turns
                for role, content in (("candidate", candidate), ("assistant", reply))
            ),
            start=1,
        )
    )
    evidence = EvidenceSnapshot.model_validate(
        {
            "session_id": SESSION_ID,
            "completion_kind": "early_finish",
            "turns": [
                {
                    "turn_id": uuid.UUID(int=100 + seq),
                    "seq": seq,
                    "phase": phase,
                    "canvas_revision_id": None if number is None else by_number[number].id,
                }
                for seq, (phase, _, _, number) in enumerate(turns, start=1)
            ],
            "messages": [
                {
                    "alias": m.alias,
                    "message_id": uuid.UUID(int=200 + n),
                    "turn_id": uuid.UUID(int=101 + n // 2),
                    "role": m.role,
                    "phase": m.phase,
                    "sha256": sha256(m.content),
                }
                for n, m in enumerate(transcript)
            ],
            "canvas_revisions": [
                {"alias": f"R{r.revision_no}", "revision_id": r.id, "revision_no": r.revision_no}
                for r in revisions
            ],
            "report_revision_id": revisions[-1].id,
            "coverage": {REQUIREMENTS: {"core-functions": "met"}},
            "hints_used": {REQUIREMENTS: 1},
            "constraints": [
                {
                    "constraint_id": SCENARIO.constraints[0].id,
                    "turn_id": uuid.UUID(int=101),
                    "phase": DESIGN,
                }
            ],
            "phase_transitions": [
                {
                    "from_phase": phase,
                    "to_phase": following or "completed",
                    "exit_reason": "coverage_met" if following else "early_finish",
                    "unmet_item_ids": [],
                }
                for phase, following in zip(phases, [*phases[1:], None], strict=True)
            ],
            "scenario_content_hash": "a" * 64,
            "rubric_version": SCENARIO.rubric_version,
            "reference_design_sha256": sha256(SCENARIO.reference_design_markdown),
            "provider": "openai",
            "quality_model": "m",
            "workflow_version": "report@1",
            "prompt_versions": {},
        }
    )
    sent, omitted = select_canvases(evidence, revisions)
    return ReportInput(
        evidence=evidence,
        scenario=SCENARIO,
        transcript=transcript,
        canvases=sent,
        omitted_canvases=omitted,
    )
