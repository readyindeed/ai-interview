"""The experiment file: what one eval run measures and with which configuration.

An experiment names the workflow and prompt versions it expects. They must match
the versions the app runs, so a result can never be labelled with a version the
code did not use. Provider and model are the session's, frozen for the whole run.

Two shapes share the loader:

* ``Experiment`` (M01 D18): one workflow, ``workflow_version`` and ``prompt`` at
  the top, over workflow cases (``datasets/workflow/...``).
* ``ComparisonExperiment`` (M02 D15, REA-45): a list of ``arms`` over the same
  decision cases (``datasets/component/decision/...``), with one provider and
  model for every arm, so the arms differ only in what the arm names. A file
  with ``arms`` is a comparison.

An arm runs a whole turn of its workflow, or, with ``component``, one call of
the decision-first turn on its own: ``decision`` (the structured call, then the
guard, no response) or ``response`` (the case's fake decision through the
guard, then the real response call). ``reasoning_effort: none`` sends Baseten
``reasoning_effort="none"`` for that arm's calls through an eval-only adapter
(``evals/runners/reasoning.py``); ``runtime`` keeps the app's D11 table.

``context`` (M03 A18, REA-126) is how a decision arm builds its pack:
``phase_summaries`` (default) is the app's M03 context, ``full_history`` the
retention experiment's baseline (``evals/runners/full_history.py``): every
completed phase's messages verbatim on the same ``decision@N`` prompt, with no
summary call. Only a ``component: decision`` arm may use it, because the
runtime turn graph is never changed for an eval.

``suite`` (REA-57) names the kind of cases a comparison runs: ``decision``
(default, ``DecisionCase``, M02) or ``context_retention``
(``ContextRetentionCase``, the M03-T07 retention experiment,
``evals.retention``). A retention suite runs ``component: decision`` arms only
(A18). The optional judge is restricted to each suite's curated dev cases.

``suite: canvas_grounding`` (M04 D16, REA-94) runs ``CanvasGroundingCase``s
(``evals.grounding``): the decision call of a turn with the candidate's canvas.
It also runs ``component: decision`` arms only.

``suite: tools`` (M05 D17, REA-92) runs ``ToolCase``s (``evals.tools``): the
decision steps of one turn with the phase's tools, through the bounded loop
(``evals/runners/tools.py``). It runs ``component: decision`` arms only and
reads several datasets (``datasets``, not ``dataset``): tool selection,
arguments and injection. An arm's ``tools`` is ``enabled`` (the phase's tools,
as the turn graph offers them) or ``disabled`` (the same steps with no tools:
the fair baseline for latency, tokens and cost). ``disabled`` exists only in a
tools suite: the other suites' decision arms make one call without the loop.

``pace_seconds`` (REA-119) makes a live comparison wait that long between two
runs that call the provider (``evals.comparison.run_paced``), to stay under a
provider's rate limit. It is eval pacing only: the gateway's retry policy (M01
D10) is unchanged, and a fake run, which calls no provider, may not set it.
"""

from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from app.content.prompts import default_registry
from app.interview import baseline
from app.interview.service import DECISION_FIRST_WORKFLOW_VERSION
from app.llm.gateway import SUPPORTED_PROVIDERS

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPERIMENTS_DIR = REPO_ROOT / "evals" / "experiments"
# The manifest's task versions (M03 A2): ``baseline_response@1`` and
# ``decision@N+response@N``. ``lock.json`` pins the files behind each version, and
# every call records the digest of the template it used.
BASELINE_PROMPT = default_registry().version_label(baseline.TASK)
DECISION_FIRST_PROMPT = (
    f"{default_registry().version_label('decision')}+{default_registry().version_label('response')}"
)
# The prompt each workflow runs today.
WORKFLOW_PROMPTS: dict[str, str] = {
    baseline.WORKFLOW_VERSION: BASELINE_PROMPT,
    DECISION_FIRST_WORKFLOW_VERSION: DECISION_FIRST_PROMPT,
}

type Mode = Literal["fake", "live"]
type Component = Literal["decision", "response"]
type ReasoningEffort = Literal["runtime", "none"]
# How a decision arm builds its context (M03 D15, A18; REA-126).
type ContextStrategy = Literal["phase_summaries", "full_history"]
# The kind of cases a comparison runs (REA-57).
type Suite = Literal["decision", "context_retention", "canvas_grounding", "tools"]
# Whether a tools-suite arm offers the phase's tools (REA-92).
type ToolsMode = Literal["enabled", "disabled"]

# The only dataset each suite's judge may run on: curated dev cases (REA-117 for
# decisions, REA-57 for retention). A dataset of the wrong kind fails to load.
JUDGE_DATASETS: dict[str, Path] = {
    "decision": REPO_ROOT / "evals/datasets/component/decision/dev/cases.jsonl",
    "context_retention": REPO_ROOT / "evals/datasets/workflow/context_retention/dev/cases.jsonl",
    "canvas_grounding": REPO_ROOT / "evals/datasets/component/canvas_grounding/dev/cases.jsonl",
}
# The suites whose arms are decision calls only (M03 A18; M04 D16).
DECISION_ONLY_SUITES = frozenset({"context_retention", "canvas_grounding", "tools"})


class ExperimentError(ValueError):
    """The experiment file is missing or invalid. The message says why."""


class Experiment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    description: str = ""
    workflow_version: str
    prompt: str
    provider: str
    model: str = Field(min_length=1)
    # A path relative to the repository root (or absolute).
    dataset: str = Field(min_length=1)
    mode: Mode

    @field_validator("workflow_version")
    @classmethod
    def _current_workflow(cls, value: str) -> str:
        if value != baseline.WORKFLOW_VERSION:
            raise ValueError(f"the app runs {baseline.WORKFLOW_VERSION!r}, not {value!r}")
        return value

    @field_validator("prompt")
    @classmethod
    def _current_prompt(cls, value: str) -> str:
        if value != BASELINE_PROMPT:
            raise ValueError(f"the app runs {BASELINE_PROMPT!r}, not {value!r}")
        return value

    @field_validator("provider")
    @classmethod
    def _supported_provider(cls, value: str) -> str:
        if value not in SUPPORTED_PROVIDERS:
            raise ValueError(f"must be one of {', '.join(SUPPORTED_PROVIDERS)}")
        return value

    @property
    def dataset_path(self) -> Path:
        path = Path(self.dataset)
        return path if path.is_absolute() else REPO_ROOT / path


class Arm(BaseModel):
    """One configuration of a comparison."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    workflow_version: str
    prompt: str
    component: Component | None = None
    reasoning_effort: ReasoningEffort = "runtime"
    context: ContextStrategy = "phase_summaries"
    tools: ToolsMode = "enabled"

    @model_validator(mode="after")
    def _current_versions(self) -> Self:
        expected = WORKFLOW_PROMPTS.get(self.workflow_version)
        if expected is None:
            known = ", ".join(sorted(WORKFLOW_PROMPTS))
            raise ValueError(f"the app runs {known}, not {self.workflow_version!r}")
        if self.prompt != expected:
            raise ValueError(
                f"{self.workflow_version} runs prompt {expected!r}, not {self.prompt!r}"
            )
        if self.component is not None and self.workflow_version != DECISION_FIRST_WORKFLOW_VERSION:
            raise ValueError(f"a component arm runs one call of {DECISION_FIRST_WORKFLOW_VERSION}")
        if self.context == "full_history" and self.component != "decision":
            # A18: the runtime turn graph always builds the phase-summary packs.
            raise ValueError("context full_history is for a component: decision arm only")
        if self.tools == "disabled" and self.context != "phase_summaries":
            # The tool baseline differs from its arm in the tools only.
            raise ValueError("tools disabled runs the phase_summaries context")
        return self


class JudgeConfig(BaseModel):
    """Explicit eval-only selection; never inherited from the interview provider."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    provider: Literal["baseten"]
    model: Literal["zai-org/GLM-5.3-Flash"]
    max_calls: int = Field(ge=1)
    max_output_tokens: int = Field(default=1024, ge=1)
    pace_seconds: float = Field(default=4, ge=0, le=60)


class ComparisonExperiment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    description: str = ""
    suite: Suite = "decision"
    provider: str
    model: str = Field(min_length=1)
    # One dataset; a tools suite names several in ``datasets`` instead (REA-92).
    dataset: str | None = Field(default=None, min_length=1)
    datasets: tuple[str, ...] | None = Field(default=None, min_length=1)
    mode: Mode
    arms: tuple[Arm, ...] = Field(min_length=1)
    judge: JudgeConfig | None = None
    # Only these case ids, in this order (``None``: every case of the dataset).
    cases: tuple[str, ...] | None = Field(default=None, min_length=1)
    # Seconds to wait between two runs that call the provider (REA-119); 0: none.
    pace_seconds: float = Field(default=0, ge=0, le=60)

    @field_validator("provider")
    @classmethod
    def _supported_provider(cls, value: str) -> str:
        if value not in SUPPORTED_PROVIDERS:
            raise ValueError(f"must be one of {', '.join(SUPPORTED_PROVIDERS)}")
        return value

    @model_validator(mode="after")
    def _arms(self) -> Self:
        if (self.suite == "tools") != (self.datasets is not None):
            raise ValueError("datasets is for a tools suite, which needs it")
        if (self.dataset is None) == (self.datasets is None):
            raise ValueError("give exactly one of dataset, datasets")
        if self.datasets is not None and len(set(self.datasets)) != len(self.datasets):
            raise ValueError("datasets has a repeated path")
        if self.suite != "tools" and any(a.tools == "disabled" for a in self.arms):
            raise ValueError("tools disabled is for a tools suite only")
        if self.suite == "tools" and self.judge is not None:
            raise ValueError("a tools suite has no judge (M05 D17: deterministic checks)")
        if self.pace_seconds and self.mode != "live":
            raise ValueError("pace_seconds is for live runs: a fake run calls no provider")
        if self.suite in DECISION_ONLY_SUITES and any(a.component != "decision" for a in self.arms):
            # A18, D16: these arms are decision calls; the turn graph is not changed.
            raise ValueError(f"a {self.suite} suite runs component: decision arms only")
        if self.judge is not None:
            approved = JUDGE_DATASETS[self.suite]
            if self.dataset_path.resolve() != approved.resolve():
                raise ValueError(f"judge is restricted to the curated {self.suite} dev dataset")
        ids = [arm.id for arm in self.arms]
        if len(set(ids)) != len(ids):
            raise ValueError("arm ids must be unique")
        if self.provider != "baseten" and any(a.reasoning_effort != "runtime" for a in self.arms):
            # The D11 table sends reasoning_effort to Baseten only.
            raise ValueError("reasoning_effort other than runtime is for baseten only")
        return self

    @property
    def dataset_path(self) -> Path:
        """The one dataset of a suite other than ``tools``."""
        if self.dataset is None:
            raise ValueError("a tools suite has datasets, not one dataset")
        return _resolve(self.dataset)

    @property
    def dataset_paths(self) -> tuple[Path, ...]:
        """Every dataset the experiment reads, in order."""
        if self.datasets is None:
            return (self.dataset_path,)
        return tuple(_resolve(path) for path in self.datasets)


def _resolve(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else REPO_ROOT / path


def load_experiment(path: Path) -> Experiment | ComparisonExperiment:
    if not path.is_file():
        raise ExperimentError(f"{path}: experiment file not found")
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "arms" in data:
            return ComparisonExperiment.model_validate(data)
        return Experiment.model_validate(data)
    except yaml.YAMLError as exc:
        raise ExperimentError(f"{path}: invalid YAML: {exc}") from None
    except ValidationError as exc:
        raise ExperimentError(f"{path}: {describe(exc)}") from None


def describe(exc: ValidationError) -> str:
    """A short, one-line summary: ``field: problem; field: problem``."""
    parts = []
    for error in exc.errors():
        location = ".".join(str(item) for item in error["loc"]) or "value"
        parts.append(f"{location}: {error['msg']}")
    return "; ".join(parts)
