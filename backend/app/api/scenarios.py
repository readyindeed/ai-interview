"""Scenario routes (M01 Technical Decisions D7).

They serve what a candidate may see before and during an interview: metadata
and the problem statement. Knowledge, rubric, hints and the reference design are
never returned here.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.errors import ErrorBody, error_response
from app.content.loader import ScenarioCatalog

router = APIRouter(tags=["scenarios"])


class ScenarioSummary(BaseModel):
    id: str
    title: str
    version: int
    summary: str


class ScenarioDetail(BaseModel):
    id: str
    title: str
    version: int
    problem_markdown: str


def _catalog(request: Request) -> ScenarioCatalog:
    catalog: ScenarioCatalog = request.app.state.scenarios
    return catalog


@router.get("/scenarios")
async def list_scenarios(request: Request) -> list[ScenarioSummary]:
    return [
        ScenarioSummary(
            id=s.meta.id, title=s.meta.title, version=s.meta.version, summary=s.meta.summary
        )
        for s in _catalog(request).all()
    ]


@router.get(
    "/scenarios/{scenario_id}",
    response_model=ScenarioDetail,
    responses={404: {"model": ErrorBody}},
)
async def get_scenario(scenario_id: str, request: Request) -> ScenarioDetail | JSONResponse:
    scenario = _catalog(request).get(scenario_id)
    if scenario is None:
        return error_response(404, "scenario_not_found", "Scenario not found.")
    return ScenarioDetail(
        id=scenario.meta.id,
        title=scenario.meta.title,
        version=scenario.meta.version,
        problem_markdown=scenario.problem_markdown,
    )
