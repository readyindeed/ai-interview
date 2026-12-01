"""Domain state of a session and the state view the client sees (M02 D5, D6, D12).

``DomainState`` is ``interview_sessions.domain_state`` (JSONB, ``state.v1``):
coverage per phase and the hints used per phase. An absent item is
``not_met``; an absent hint count is 0 (module spec §6).

``SessionStateView`` is what ``GET /api/sessions/{id}/state`` and the lifecycle
endpoints return. It carries phases, not checklist labels or counts.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.content.schemas import InterviewPhase, PhaseConfig, PhaseConfigs
from app.interview.domain.decision import ApprovedAction, CoverageStatus, ExitReason
from app.interview.domain.phases import (
    INTERVIEW_PHASE_ORDER,
    Phase,
    content_phase,
    phase_limits,
)

STATE_SCHEMA_VERSION: Literal["state.v1"] = "state.v1"

type SessionStatus = Literal["active", "paused", "completed"]
type CompletionKind = Literal["full", "early_finish"]

# The order coverage may only climb (Q4/P7, approved 2026-11-30).
COVERAGE_RANK: Mapping[CoverageStatus, int] = {"not_met": 0, "partial": 1, "met": 2}


class DomainState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["state.v1"] = STATE_SCHEMA_VERSION
    coverage: dict[InterviewPhase, dict[str, CoverageStatus]] = Field(default_factory=dict)
    hints_used: dict[InterviewPhase, Annotated[int, Field(ge=0)]] = Field(default_factory=dict)

    def statuses(self, phase: Phase) -> dict[str, CoverageStatus]:
        """The stored statuses of ``phase`` (a copy)."""
        return dict(self.coverage.get(content_phase(phase), {}))

    def status(self, phase: Phase, item_id: str) -> CoverageStatus:
        return self.coverage.get(content_phase(phase), {}).get(item_id, "not_met")

    def hints_used_in(self, phase: Phase) -> int:
        return self.hints_used.get(content_phase(phase), 0)

    def after_turn(self, phase: Phase, approved: ApprovedAction) -> DomainState:
        """The state after a completed turn in ``phase`` that the guard approved.

        Applies the approved coverage updates in order and counts an approved
        hint. The updates are already monotonic (the guard checked them against
        the working status), so applying them in order leaves the highest status.
        Returns a new state; ``self`` is not changed.
        """
        key = content_phase(phase)
        coverage = {p: dict(items) for p, items in self.coverage.items()}
        phase_coverage = coverage.setdefault(key, {})
        for update in approved.coverage_updates:
            phase_coverage[update.item_id] = update.status
        hints_used = dict(self.hints_used)
        if approved.action == "give_hint":
            hints_used[key] = hints_used.get(key, 0) + 1
        return DomainState(coverage=coverage, hints_used=hints_used)


def unmet_required_ids(config: PhaseConfig, statuses: Mapping[str, CoverageStatus]) -> list[str]:
    """The phase's required item ids whose status is not ``met``, in checklist order."""
    return [item_id for item_id in config.required_ids if statuses.get(item_id) != "met"]


def active_ms(phase_active_ms: int, active_since: datetime | None, now: datetime) -> int:
    """Active time of the current phase: the stored time up to the last pause,
    plus the running interval while active (``active_since`` set).

    A clock that went backwards adds nothing rather than subtracting.
    """
    if active_since is None:
        return phase_active_ms
    running = (now - active_since).total_seconds() * 1000
    return phase_active_ms + max(0, int(running))


# --- SessionStateView ----------------------------------------------------------------


class _View(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PhaseView(_View):
    id: Phase
    state: Literal["pending", "current", "done"]
    exit_reason: ExitReason | None


class SessionStateView(_View):
    status: SessionStatus
    completion_kind: CompletionKind | None
    current_phase: Phase
    phases: list[PhaseView]
    phase_turn_count: int
    phase_turn_limit: int | None
    soft_target_s: int | None
    active_elapsed_s: int
    over_soft_target: bool
    state_version: int


def build_state_view(
    *,
    status: str,
    completion_kind: str | None,
    current_phase: Phase,
    phase_turn_count: int,
    phase_active_ms: int,
    active_since: datetime | None,
    state_version: int,
    exit_reasons: Mapping[Phase, str],
    phases: PhaseConfigs,
    now: datetime,
) -> SessionStateView:
    """The view of a session at ``now``.

    Takes the stored column values; the model validates them, so a corrupt row
    raises ``ValidationError`` instead of reaching the client.

    ``exit_reasons`` maps each phase with a ``phase_transitions`` row to its
    exit reason. Such a phase is ``done``; the current phase is ``current``;
    every other one is ``pending``. So after an early finish the phases never
    reached stay ``pending``.
    """
    phase_views = [
        {
            "id": phase,
            "state": (
                "done"
                if phase in exit_reasons
                else "current"
                if phase is current_phase
                else "pending"
            ),
            "exit_reason": exit_reasons.get(phase),
        }
        for phase in INTERVIEW_PHASE_ORDER
    ]
    limits = None if current_phase is Phase.COMPLETED else phase_limits(phases, current_phase)
    # P12: the current phase's active time, floored to whole seconds; 0 once completed.
    elapsed_s = 0 if limits is None else active_ms(phase_active_ms, active_since, now) // 1000
    return SessionStateView.model_validate(
        {
            "status": status,
            "completion_kind": completion_kind,
            "current_phase": current_phase,
            "phases": phase_views,
            "phase_turn_count": phase_turn_count,
            "phase_turn_limit": None if limits is None else limits.max_turns,
            "soft_target_s": None if limits is None else limits.soft_target_s,
            "active_elapsed_s": elapsed_s,
            "over_soft_target": limits is not None and elapsed_s > limits.soft_target_s,
            "state_version": state_version,
        }
    )
