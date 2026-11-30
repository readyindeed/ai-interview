"""The experiment file: what one eval run measures and with which configuration.

An experiment names the workflow and prompt versions it expects. They must match
the versions the app runs, so a result can never be labelled with a version the
code did not use. Provider and model are the session's, frozen for the whole run.
"""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.interview import baseline
from app.llm.gateway import SUPPORTED_PROVIDERS

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPERIMENTS_DIR = REPO_ROOT / "evals" / "experiments"
BASELINE_PROMPT = f"{baseline.PROMPT_REF.prompt_id}@{baseline.PROMPT_REF.prompt_version}"

type Mode = Literal["fake", "live"]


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


def load_experiment(path: Path) -> Experiment:
    if not path.is_file():
        raise ExperimentError(f"{path}: experiment file not found")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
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
