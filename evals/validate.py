"""``python -m evals validate`` (REA-97, M07 D10, A8): keyless checks of the eval data.

It opens no database, calls no provider and needs no key, so CI runs it
(``evals-keyless``). It reports every problem it finds, not only the first:

* **Schemas.** Each ``datasets/<component|workflow|session>/<name>/<dev|heldout>/cases.jsonl``
  loads as its dataset's case model (``DATASET_MODELS``). A dataset without a
  model is a problem, so a new dataset cannot slip in unchecked.
* **Provenance** (``evals.provenance``). Every case has exactly one
  ``provenance.jsonl`` line and every line a case. Synthetic cases are reviewed;
  no case is a real session.
* **Split disjointness.** A dataset's dev and held-out splits share no case id
  and no case content. Content is the case's SHA-256 without its id and
  description, so a copy under a new id is caught.
* **Judges.** Every judge a suite may run (``evals.cli.SUITE_JUDGES``) has its
  versioned rules file ``judges/<name>.v<N>.md``.
* **Experiments.** Every ``experiments/*.yaml`` loads, and none names a held-out
  dataset: a held-out run takes ``run --split heldout`` and its confirmation.
* **Labels.** Every labels file with a calibration format loads
  (``evals.calibration``).
"""

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from evals.calibration import FORMATS, CalibrationError, calibrate
from evals.dataset import (
    CanvasGroundingCase,
    Case,
    ContextRetentionCase,
    DatasetError,
    DecisionCase,
    ReportCase,
    ReportCriterionCase,
    SessionCase,
    ToolCase,
    _DatasetCase,
    load_cases,
)
from evals.experiment import ExperimentError, load_experiment
from evals.provenance import PROVENANCE_FILE, ProvenanceError, load_provenance

KINDS = ("component", "workflow", "session")
SPLITS = ("dev", "heldout")
# The case model of each dataset, by ``<kind>/<name>``.
DATASET_MODELS: dict[str, type[_DatasetCase]] = {
    "workflow/baseline": Case,
    "workflow/context_retention": ContextRetentionCase,
    "workflow/report": ReportCase,
    "component/decision": DecisionCase,
    "component/canvas_grounding": CanvasGroundingCase,
    "component/tool_selection": ToolCase,
    "component/tool_arguments": ToolCase,
    "component/tool_injection": ToolCase,
    "component/report_criterion": ReportCriterionCase,
    "session/smoke": SessionCase,
    "session/smoke_aligned": SessionCase,
    "session/calibration": SessionCase,
}


def content_hash(case: _DatasetCase) -> str:
    """The case without its id and description, as canonical JSON, hashed."""
    data = case.model_dump(mode="json", exclude={"id", "description"})
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()


def _rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _datasets(root: Path, problems: list[str]) -> None:
    base = root / "evals" / "datasets"
    by_dataset: dict[str, dict[str, list[_DatasetCase]]] = {}
    for cases_path in sorted(base.rglob("cases.jsonl")):
        parts = cases_path.relative_to(base).parts
        where = _rel(cases_path, root)
        if len(parts) != 4 or parts[0] not in KINDS or parts[2] not in SPLITS:
            problems.append(
                f"{where}: not in datasets/<{'|'.join(KINDS)}>/<name>/<dev|heldout>/cases.jsonl"
            )
            continue
        name = f"{parts[0]}/{parts[1]}"
        model = DATASET_MODELS.get(name)
        if model is None:
            problems.append(f"{where}: dataset {name} has no schema in evals/validate.py")
            continue
        try:
            cases = load_cases(cases_path, model)
        except DatasetError as exc:
            problems.append(f"{where}: {exc}")
            continue
        by_dataset.setdefault(name, {})[parts[2]] = cases
        _provenance(cases_path, cases, root, problems)
    for name, splits in sorted(by_dataset.items()):
        _disjoint(name, splits, problems)


def _provenance(
    cases_path: Path, cases: list[_DatasetCase], root: Path, problems: list[str]
) -> None:
    path = cases_path.parent / PROVENANCE_FILE
    where = _rel(path, root)
    try:
        found = load_provenance(path)
    except ProvenanceError as exc:
        problems.append(f"{_rel(path.parent, root)}/{exc}")
        return
    ids = {case.id for case in cases}
    for case_id in sorted(ids - set(found)):
        problems.append(f"{where}: case {case_id!r} has no provenance line")
    for case_id in sorted(set(found) - ids):
        problems.append(f"{where}: provenance for {case_id!r}, which is not a case of the split")


def _disjoint(name: str, splits: Mapping[str, list[_DatasetCase]], problems: list[str]) -> None:
    dev, heldout = splits.get("dev", []), splits.get("heldout", [])
    for case_id in sorted({c.id for c in dev} & {c.id for c in heldout}):
        problems.append(f"{name}: case id {case_id!r} is in both dev and heldout")
    dev_hashes = {content_hash(c): c.id for c in dev}
    for case in heldout:
        twin = dev_hashes.get(content_hash(case))
        if twin is not None and twin != case.id:
            problems.append(
                f"{name}: heldout case {case.id!r} has the same content as dev case {twin!r}"
            )


def _judges(root: Path, judges: Mapping[str, str], problems: list[str]) -> None:
    folder = root / "evals" / "judges"
    for suite, judge in sorted(judges.items()):
        name, _, version = judge.partition("@")
        rules = folder / f"{name}.v{version}.md"
        if not version.isdigit() or not rules.is_file():
            problems.append(
                f"judge {judge} (suite {suite}): missing rules file judges/{rules.name}"
            )


def _experiments(root: Path, problems: list[str]) -> None:
    for path in sorted((root / "evals" / "experiments").glob("*.yaml")):
        where = _rel(path, root)
        try:
            experiment = load_experiment(path)
        except ExperimentError as exc:
            problems.append(f"{where}: {exc}")
            continue
        paths: Any = getattr(experiment, "dataset_paths", None) or (experiment.dataset_path,)
        for dataset in paths:
            if "heldout" in dataset.parts:
                problems.append(
                    f"{where}: names a held-out dataset; use run --split heldout instead"
                )


def _labels(root: Path, problems: list[str]) -> None:
    for fmt in FORMATS:
        for path in sorted((root / "evals" / "labels" / fmt).glob("*.jsonl")):
            try:
                calibrate(path, repo_root=root)
            except (CalibrationError, ValueError, OSError) as exc:
                problems.append(f"{_rel(path, root)}: {exc}")


def validate(root: Path, *, judges: Mapping[str, str]) -> list[str]:
    """Every problem found under ``root/evals``; an empty list means valid."""
    problems: list[str] = []
    _datasets(root, problems)
    _judges(root, judges, problems)
    _experiments(root, problems)
    _labels(root, problems)
    return problems
