"""Scripted models for the report graph, for its unit and integration tests (REA-58)."""

import asyncio
import json
import re
from collections import Counter
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from app.llm.contracts import LlmRequest, StructuredOutput, StructuredResult
from app.llm.fake import FakeLlmAdapter, FakeStructured, StructuredEntry
from tests.report_eval_fixtures import CRITERIA

# The worked example of docs/development/modules/reports.md: the interview ended
# after High-Level Design. Counted weight 9 of 14; 20 of 36 points.
EXAMPLE: dict[str, int | str] = {
    "requirements": 3,
    "capacity": "not_addressed",
    "code-generation": 4,
    "architecture": 2,
    "scaling": "insufficient_evidence",
    "trade-offs": "insufficient_evidence",
}
EXAMPLE_OVERALL = (Decimal("55.56"), Decimal("0.6429"))
# By hand: score, reason, ratio. High-Level Design is (2*4 + 3*2) / (5*4).
EXAMPLE_PHASES: dict[str, dict[str, str | None]] = {
    "problem_introduction": {
        "score": None,
        "reason": "no_criteria",
        "evaluated_weight_ratio": None,
    },
    "requirements_clarification": {
        "score": "75.00",
        "reason": None,
        "evaluated_weight_ratio": "1.0000",
    },
    "capacity_estimation": {"score": "0.00", "reason": None, "evaluated_weight_ratio": "1.0000"},
    "high_level_design": {"score": "70.00", "reason": None, "evaluated_weight_ratio": "1.0000"},
    "deep_dive": {
        "score": None,
        "reason": "insufficient_evidence",
        "evaluated_weight_ratio": "0.0000",
    },
    "tradeoffs_wrapup": {
        "score": None,
        "reason": "insufficient_evidence",
        "evaluated_weight_ratio": "0.0000",
    },
}

SYNTHESIS: dict[str, Any] = {
    "strengths": [
        {
            "text": "You asked about the read/write ratio.",
            "criterion_ids": ["requirements"],
            "evidence_refs": [{"kind": "message", "alias": "M1"}],
        }
    ],
    "weaknesses": [
        {"text": "You gave no estimate.", "criterion_ids": ["capacity"], "evidence_refs": []}
    ],
    "recommendations": [],
}


def criterion_answer(criterion_id: str, value: int | str, alias: str = "M1") -> dict[str, Any]:
    """An int is a score; a string is the status of an unscored result."""
    scored = isinstance(value, int)
    return {
        "criterion_id": criterion_id,
        "rationale": f"About {criterion_id}.",
        "status": "scored" if scored else value,
        "score": value if scored else None,
        "evidence_refs": [{"kind": "message", "alias": alias}] if scored else [],
    }


def criterion_of(request: LlmRequest) -> str:
    """The criterion a ``report_criterion_eval`` request asks about."""
    found = re.search(r"## Criterion `([^`]+)`", request.messages[-1].content)
    assert found is not None
    return found.group(1)


class ReportModel(FakeLlmAdapter):
    """Answers each report call from its request, so the order of calls does not matter.

    ``entries`` replaces the answer to a criterion (or ``"synthesis"``) once, then
    the normal answer follows. ``hold``: those criteria wait until ``release``d.
    """

    def __init__(
        self,
        *,
        values: dict[str, int | str] | None = None,
        entries: dict[str, StructuredEntry] | None = None,
        hold: tuple[str, ...] = (),
    ) -> None:
        super().__init__("openai", script=[], structured=[], responder=self._answer)
        self._values = values or EXAMPLE
        self._entries = dict(entries or {})
        self._gates = {name: asyncio.Event() for name in hold}
        self.calls: Counter[str] = Counter()
        self.in_flight: set[str] = set()
        self.peak = 0

    def release(self, *names: str) -> None:
        for name in names:
            self._gates[name].set()

    @staticmethod
    def _name(request: LlmRequest) -> str:
        return {
            "report_criterion_eval": lambda: criterion_of(request),
            "report_single_pass_eval": lambda: "single_pass",
            "report_synthesis": lambda: "synthesis",
        }[request.task]()

    def _answer(self, request: LlmRequest) -> StructuredEntry:
        name = self._name(request)
        if name in self._entries:
            return self._entries.pop(name)
        if name == "synthesis":
            answer: Any = SYNTHESIS
        elif name == "single_pass":
            answer = {"results": [criterion_answer(c, self._values[c]) for c in CRITERIA]}
        else:
            answer = criterion_answer(name, self._values[name])
        return FakeStructured(json.dumps(answer))

    async def complete_structured(
        self, request: LlmRequest, output: StructuredOutput
    ) -> StructuredResult:
        name = self._name(request)
        self.calls[name] += 1
        self.in_flight.add(name)
        self.peak = max(self.peak, len(self.in_flight))
        try:
            if (gate := self._gates.get(name)) is not None:
                await gate.wait()
            else:
                await asyncio.sleep(0.01)  # long enough for the others to start
            return await super().complete_structured(request, output)
        finally:
            self.in_flight.discard(name)


async def hold_until_full(model: ReportModel, limit: int) -> None:
    """Lets a run (of a model that holds every criterion) start as many calls as it
    will, then releases them. Returns with exactly ``limit`` in flight, or times out."""
    await until(lambda: len(model.in_flight) >= limit)
    await asyncio.sleep(0.2)  # time for one too many to start
    assert len(model.in_flight) == limit
    model.release(*CRITERIA)


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not condition():  # noqa: ASYNC110 -- a test polls what no event announces
            await asyncio.sleep(0.005)
