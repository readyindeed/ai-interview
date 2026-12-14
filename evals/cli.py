"""``python -m evals run <experiment.yaml> [--allow-paid] [--results-dir DIR]`` (M01 D18).

Order of a run, so that a refusal always comes before any network call:

1. Load and validate the experiment, its dataset and the scenario content.
2. Live mode: refuse without ``--allow-paid`` and without an interactive
   terminal.
3. Settings from the environment (``APP_DATABASE_URL``, keys), with the
   adapter forced to the experiment's mode. Live mode: refuse without the
   provider's key, then show provider, model and case count and run only
   after the user types ``yes``.
4. ``execute``: every case through the app's baseline, the evaluators, and
   the result file. If a case crashes, the cases already finished are still
   written (``aborted`` in the result): paid calls are never left unreported.

The terminal check keeps scripts and CI from starting a paid run unattended.
It is not a sandbox: anything that can drive a terminal can answer it, which
is why every live run also needs the developer's explicit approval
(AGENTS.md §2, §7).

A **comparison** experiment (one with ``arms``, M02 D15) takes the same steps
with decision cases: it checks the cases against the scenario before anything
runs, shows the arms and the least number of paid calls before the ``yes``, and
then ``execute_comparison`` runs every case through every arm
(``evals.comparison``).

``--judge response_quality@1`` opts into the experiment's independently
configured gateway judge. Fake mode is keyless; live mode requires the paid
gate and explicit approval. Without the flag no judge is constructed.

A comparison with ``suite: context_retention`` (M03-T07, REA-57) runs
``ContextRetentionCase`` sessions instead (``evals.retention``): the same
refusals and paid gate, a confirmation that counts the summary calls, and its
own judge, ``--judge context_retention@1``. Each suite accepts only its own judge.

A comparison with ``suite: canvas_grounding`` (M04 D16, REA-94) runs
``CanvasGroundingCase``s (``evals.grounding``): one decision call per case and
arm, with the candidate's canvas. Its judge is ``--judge canvas_grounding@3``.

A comparison with ``suite: report_criterion`` or ``suite: report`` (M06 D16,
A15; REA-79) runs report cases (``evals.report``): a completed session seeded
into the database, then one criterion call or a whole report job per case and
arm. Its judge is ``--judge report_evidence_support@1``, one call per cited
evidence item; the worst case (8 per result) must fit ``max_calls`` before any
call.

A comparison with ``suite: tools`` (M05 D17, REA-92) runs ``ToolCase``s
(``evals.tools``) from several datasets: the bounded decision loop of one turn,
with the phase's tools or with tools disabled. It has no judge.

``python -m evals rejudge <experiment.yaml> <result.json> --judge canvas_grounding@3
[--allow-paid]`` (REA-136) judges the decisions a grounding run stored again,
without interviewer calls (``evals.rejudge``). It takes the same refusals and,
in live mode, the same paid gate; the confirmation names the judge's provider
and model, because they are the only ones called.

``python -m evals relabel <result.json>`` (REA-148) compares a stored report
result with the current case labels of its suite and split (``evals.relabel``).
It makes no provider call, opens no database and needs no key.

``--split heldout`` (REA-97) runs the held-out split of the experiment's
dataset: an interactive terminal and the typed word ``heldout`` in every mode,
after the paid ``yes`` when live; no judge. Every result records its ``split``
and ``heldout_confirmed``. The paid prompt also shows the split and an
estimated cost, which is unknown before a run.

A comparison with ``suite: session`` (M07 D10, D13; REA-149) runs ``SessionCase``s
(``evals.session``): one whole scripted session per case through the app's
services, then an explicit finish and an explicit report, with debug tracing on
and the session's traces deleted afterwards (``evals/runners/session.py``).

``python -m evals validate`` (REA-97) checks datasets, provenance, judges,
experiments and labels without a database or a key (``evals.validate``); exit 1
lists every problem. ``python -m evals compare <a.json> <b.json>`` prints the
differences of two runs (``evals.compare``) and writes nothing. ``python -m evals
calibrate --labels <file> [--result <file>]`` counts label agreement and kappa
(``evals.calibration``) and writes ``kind: "calibration"``.

Exit codes: 0 every case passed, 1 a case failed an evaluator (``validate``: a
problem found), 2 refused, invalid input, or the run stopped early.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal, TextIO

import structlog
from pydantic import ValidationError

from app.config import Settings
from app.content.loader import ScenarioCatalog, load_catalog
from app.interview.domain.phases import Phase, phase_limits
from app.interview.service import DECISION_FIRST_WORKFLOW_VERSION
from app.observability.logging import configure_logging, register_settings_secrets
from app.persistence.database import build_engine, build_sessionmaker
from app.settings.credentials import CredentialStore
from evals import comparison, grounding, rejudge, relabel, retention
from evals import report as report_suite
from evals import session as session_suite
from evals import tools as tool_suite
from evals.dataset import (
    CanvasGroundingCase,
    Case,
    ContextRetentionCase,
    DatasetError,
    DecisionCase,
    PhaseCase,
    ReportCase,
    ReportCriterionCase,
    SessionCase,
    ToolCase,
    load_cases,
)
from evals.evaluators.deterministic import evaluate
from evals.experiment import (
    REPO_ROOT,
    REPORT_SUITES,
    ComparisonExperiment,
    Experiment,
    ExperimentError,
    _resolve,
    load_experiment,
)
from evals.report_labels import labels_file, load_labels
from evals.results import RESULTS_DIR, build_result, write_result
from evals.runners import baseline as runner
from evals.runners.baseline import CaseRun

logger = structlog.stdlib.get_logger(__name__)

EXIT_PASSED = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2

# The judge each comparison suite may run (``--judge``).
SUITE_JUDGES = {
    "decision": "response_quality@1",
    "context_retention": "context_retention@1",
    "canvas_grounding": "canvas_grounding@3",
    "report_criterion": "report_evidence_support@1",
    "report": "report_evidence_support@1",
}


class RunRefused(Exception):
    """The run must not start. The message says why."""


SPLITS = ("dev", "heldout")
HELDOUT_ANSWER = "heldout"
# The paid prompt cannot price a run before it: tokens are only known afterwards.
COST_LINE = (
    "estimated cost: unknown (no pre-run token estimate; the result reports the known "
    "cost and the unknown part apart)"
)


def _split_dataset(dataset: str, split: str) -> str:
    """``dataset`` (a ``.../dev/cases.jsonl`` path) on ``split`` (REA-97).

    An experiment names the dev split; ``--split heldout`` swaps its ``dev``
    folder for ``heldout``. An experiment that names a held-out file itself is
    refused, so the held-out cases never run without their confirmation."""
    path = PurePosixPath(dataset.replace("\\", "/"))
    if path.parent.name == "heldout":
        raise RunRefused(
            f"{dataset} is a held-out dataset: name its dev split and pass --split heldout"
        )
    if split == "dev":
        return dataset
    swapped = (path.parent.parent / "heldout" / path.name).as_posix()
    if path.parent.name != "dev" or not _resolve(swapped).is_file():
        raise RunRefused(f"{dataset} has no held-out split")
    return swapped


def with_split(experiment: AnyExperiment, split: str) -> AnyExperiment:
    """The experiment with every dataset on ``split``."""
    if isinstance(experiment, ComparisonExperiment) and experiment.datasets is not None:
        return experiment.model_copy(
            update={"datasets": tuple(_split_dataset(d, split) for d in experiment.datasets)}
        )
    dataset = experiment.dataset
    if dataset is None:  # a validated experiment names one dataset or several
        raise RunRefused("the experiment names no dataset")
    return experiment.model_copy(update={"dataset": _split_dataset(dataset, split)})


def split_of(experiment: AnyExperiment) -> str:
    paths = (
        experiment.dataset_paths
        if isinstance(experiment, ComparisonExperiment)
        else (experiment.dataset_path,)
    )
    return "heldout" if any("heldout" in path.parts for path in paths) else "dev"


def confirm_heldout(
    experiment: AnyExperiment, case_count: int, *, stdin: TextIO, stdout: TextIO
) -> None:
    """The held-out confirmation, in every mode (M07 D10): an interactive terminal and
    the word ``heldout``, not ``yes``, so a reflex ``yes`` does not pass it."""
    if not stdin.isatty():
        raise RunRefused("a held-out run needs an interactive terminal to confirm it")
    paths = (
        experiment.dataset_paths
        if isinstance(experiment, ComparisonExperiment)
        else (experiment.dataset_path,)
    )
    stdout.write(
        "This run uses the HELD-OUT split.\n"
        + "".join(f"  dataset: {_display(path)}\n" for path in paths)
        + f"  cases:   {case_count}\n"
        "  Held-out results are reported apart and never used to tune prompts.\n"
        "  Each held-out run needs its own approval (AGENTS.md §7).\n"
        f"Type '{HELDOUT_ANSWER}' to confirm: "
    )
    stdout.flush()
    if stdin.readline().strip() != HELDOUT_ANSWER:
        raise RunRefused("held-out run not confirmed")


def _display(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _stamp(result: dict[str, Any], experiment: AnyExperiment, heldout_confirmed: bool) -> None:
    """Every result says which split it ran and whether held-out was confirmed."""
    result["split"] = split_of(experiment)
    result["heldout_confirmed"] = heldout_confirmed


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m evals", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run an experiment")
    run.add_argument("experiment", type=Path, help="experiment YAML file")
    run.add_argument(
        "--allow-paid",
        action="store_true",
        help="allow a live experiment to call the provider (asks for confirmation)",
    )
    run.add_argument(
        "--results-dir",
        type=Path,
        default=RESULTS_DIR,
        help="where the result file is written (default: evals/results)",
    )
    run.add_argument(
        "--split",
        choices=SPLITS,
        default="dev",
        help="the dataset split: dev (default) or heldout (asks for a second confirmation)",
    )
    run.add_argument(
        "--judge",
        metavar="NAME",
        help="run the configured semantic judge (response_quality@1, context_retention@1, "
        "canvas_grounding@3 or report_evidence_support@1)",
    )
    again = commands.add_parser(
        "rejudge", help="judge the stored decisions of a canvas grounding run again"
    )
    again.add_argument("experiment", type=Path, help="the run's experiment YAML file")
    again.add_argument("result", type=Path, help="the run's result file")
    again.add_argument("--judge", metavar="NAME", required=True, help="canvas_grounding@3")
    again.add_argument(
        "--allow-paid",
        action="store_true",
        help="allow a live experiment to call the judge provider (asks for confirmation)",
    )
    again.add_argument(
        "--results-dir",
        type=Path,
        default=RESULTS_DIR,
        help="where the result file is written (default: evals/results)",
    )
    labels = commands.add_parser(
        "relabel", help="compare a stored report result with the current human labels"
    )
    labels.add_argument("result", type=Path, help="the report run's result file")
    labels.add_argument(
        "--results-dir",
        type=Path,
        default=RESULTS_DIR,
        help="where the result file is written (default: evals/results)",
    )
    commands.add_parser(
        "validate", help="check datasets, provenance, judges, experiments and labels (keyless)"
    )
    diff = commands.add_parser("compare", help="compare two run results of the same kind")
    diff.add_argument("result_a", type=Path, help="the first run's result file")
    diff.add_argument("result_b", type=Path, help="the second run's result file")
    calibration = commands.add_parser(
        "calibrate", help="agreement and kappa of human labels with a run, and between labellers"
    )
    calibration.add_argument(
        "--labels", type=Path, required=True, help="a labels file under evals/labels/"
    )
    calibration.add_argument(
        "--result", type=Path, help="the run (or re-judge) result the labels describe"
    )
    calibration.add_argument(
        "--results-dir",
        type=Path,
        default=RESULTS_DIR,
        help="where the calibration file is written (default: evals/results)",
    )
    return parser


type AnyExperiment = Experiment | ComparisonExperiment


def check_paid_allowed(experiment: AnyExperiment, *, allow_paid: bool, stdin: TextIO) -> None:
    """Raises ``RunRefused`` for a live run without ``--allow-paid`` or a terminal."""
    if not allow_paid:
        raise RunRefused(
            f"experiment {experiment.id!r} is live and makes paid provider calls; "
            "pass --allow-paid to run it"
        )
    if not stdin.isatty():
        raise RunRefused("a live run needs an interactive terminal to confirm it")


def confirm_paid_run(
    experiment: AnyExperiment,
    case_count: int,
    *,
    stdin: TextIO,
    stdout: TextIO,
    details: Sequence[str] | None = None,
    provider: str | None = None,
    model: str | None = None,
    split: str = "dev",
) -> None:
    """Shows what will be paid for; raises ``RunRefused`` unless the answer is ``yes``.

    ``details`` replaces the M01 case line (a comparison names arms and calls).
    ``provider`` and ``model`` replace the experiment's when another model is the
    one called (a re-judge calls only the judge)."""
    lines = details or [
        f"cases: {case_count} (at least one call each; transient retries may add calls)"
    ]
    stdout.write(
        "This run makes PAID provider calls.\n"
        f"  provider: {provider or experiment.provider}\n"
        f"  model:    {model or experiment.model}\n"
        + "".join(f"  {line}\n" for line in lines)
        + f"  split: {split}\n"
        + f"  {COST_LINE}\n"
        + "Type 'yes' to start: "
    )
    stdout.flush()
    if stdin.readline().strip() != "yes":
        raise RunRefused("live run not confirmed")


# The provider calls one run of an arm makes when nothing fails or is retried.
def _calls_per_run(experiment: ComparisonExperiment) -> int:
    return sum(
        2
        if arm.workflow_version == DECISION_FIRST_WORKFLOW_VERSION and arm.component is None
        else 1
        for arm in experiment.arms
    )


def comparison_details(
    experiment: ComparisonExperiment, cases: Sequence[DecisionCase]
) -> list[str]:
    """What a live comparison will run: arms, cases and the least number of calls."""
    invalid = sum(1 for case in cases if case.category == "invalid_output")
    fake_only = sum(1 for case in cases if case.fake_only and case.category != "invalid_output")
    running = sum(1 for case in cases if case.runs_live)
    parts = [f"{invalid} invalid_output"] if invalid else []
    parts += [f"{fake_only} fake-only"] if fake_only else []
    skipped = f" (skipped live: {', '.join(parts)})" if parts else ""
    return [
        f"arms: {', '.join(arm.id for arm in experiment.arms)}",
        f"cases: {running}{skipped}",
        f"calls: at least {running * _calls_per_run(experiment)} (transient retries may add calls)",
        _pacing(experiment, running * len(experiment.arms)),
    ]


def _pacing(experiment: ComparisonExperiment, runs: int) -> str:
    """The pacing line (REA-119): the wait between runs and its least total."""
    pace = experiment.pace_seconds
    if not pace:
        return "pacing: none"
    waits = max(runs - 1, 0)
    return f"pacing: {pace:g} s between runs (at least {waits * pace:g} s of waiting in all)"


def select_cases[
    C: DecisionCase
    | ContextRetentionCase
    | CanvasGroundingCase
    | ToolCase
    | ReportCriterionCase
    | ReportCase
    | SessionCase
](experiment: ComparisonExperiment, cases: Sequence[C]) -> list[C]:
    """The experiment's ``cases``, in their order; every case when it names none."""
    if experiment.cases is None:
        return list(cases)
    by_id = {case.id: case for case in cases}
    unknown = [case_id for case_id in experiment.cases if case_id not in by_id]
    if unknown:
        raise RunRefused(f"unknown case id(s) in the experiment: {', '.join(unknown)}")
    return [by_id[case_id] for case_id in experiment.cases]


def check_against_catalog(cases: Sequence[PhaseCase], catalog: ScenarioCatalog) -> None:
    """Every case's scenario exists and its recorded coverage names checklist items
    of its phase (a typo would otherwise only show as a wrong guard result)."""
    for case in cases:
        scenario = catalog.get(case.scenario_id)
        if scenario is None:
            raise RunRefused(f"unknown scenario in the dataset: {case.scenario_id}")
        items = {item.id for item in scenario.meta.phases.for_phase(case.phase).checklist}
        unknown = sorted(set(case.domain_state.coverage) - items)
        if unknown:
            raise RunRefused(
                f"case {case.id!r}: no checklist item {', '.join(unknown)} in {case.phase}"
            )


def load_tool_datasets(
    experiment: ComparisonExperiment,
) -> list[tuple[Path, list[ToolCase]]]:
    """Every dataset of a tools suite with its cases; a case id is unique across them."""
    datasets = [(path, load_cases(path, ToolCase)) for path in experiment.dataset_paths]
    seen: set[str] = set()
    for path, cases in datasets:
        repeated = sorted({case.id for case in cases} & seen)
        if repeated:
            raise RunRefused(
                f"{path.name}: case id(s) also in another dataset: {', '.join(repeated)}"
            )
        seen |= {case.id for case in cases}
    return datasets


def check_tool_cases(cases: Sequence[ToolCase], catalog: ScenarioCatalog) -> None:
    """``check_against_catalog``, and every active constraint is in the scenario."""
    check_against_catalog(cases, catalog)
    for case in cases:
        scenario = catalog.get(case.scenario_id)
        known = {c.id for c in scenario.meta.constraints} if scenario is not None else set()
        unknown = sorted(set(case.active_constraints) - known)
        if unknown:
            raise RunRefused(
                f"case {case.id!r}: no constraint {', '.join(unknown)} in the scenario"
            )


def check_report_cases(
    cases: Sequence[ReportCriterionCase | ReportCase], catalog: ScenarioCatalog
) -> None:
    """Every report case against its scenario (REA-79): the coverage and unmet items
    are checklist items of their phase, the constraints exist, and the criteria are
    the rubric's (a ``report`` case scripts every one of them)."""
    for case in cases:
        scenario = catalog.get(case.scenario_id)
        if scenario is None:
            raise RunRefused(f"unknown scenario in the dataset: {case.scenario_id}")
        for entry in case.phases:
            items = {i.id for i in scenario.meta.phases.for_phase(entry.phase).checklist}
            unknown = sorted((set(entry.coverage) | set(entry.unmet_item_ids)) - items)
            if unknown:
                raise RunRefused(
                    f"case {case.id!r}: no checklist item {', '.join(unknown)} in {entry.phase}"
                )
        known = {c.id for c in scenario.meta.constraints}
        unknown = sorted({c.constraint_id for c in case.constraints} - known)
        if unknown:
            raise RunRefused(
                f"case {case.id!r}: no constraint {', '.join(unknown)} in the scenario"
            )
        criteria = [c.id for c in scenario.rubric.criteria]
        if isinstance(case, ReportCriterionCase):
            if case.criterion_id not in criteria:
                raise RunRefused(
                    f"case {case.id!r}: no criterion {case.criterion_id} in the rubric"
                )
        elif sorted(case.fake_results) != sorted(criteria):
            missing = sorted(set(criteria) ^ set(case.fake_results))
            raise RunRefused(
                f"case {case.id!r}: fake_results must script the rubric's criteria "
                f"({', '.join(missing)})"
            )


def check_session_cases(cases: Sequence[SessionCase], catalog: ScenarioCatalog) -> None:
    """Every session case against its scenario (REA-149): the coverage items its fake
    decisions name are checklist items of the hinted phase, the constraints its fake
    ``add_constraint`` calls name exist, and its fake report criteria are the rubric's.
    A typo would otherwise only show as a guard or tool result.

    A calibration case (REA-154) also: its fillers name only checklist items of
    their phase; a ``coverage_met`` phase's fake script marks every required item
    met and ends before the phase's turn limit, which would end it as
    ``turn_limit`` instead."""
    for case in cases:
        scenario = catalog.get(case.scenario_id)
        if scenario is None:
            raise RunRefused(f"unknown scenario in the dataset: {case.scenario_id}")
        constraints = {c.id for c in scenario.meta.constraints}
        labelled = [(f"turn {i}", t) for i, t in enumerate(case.turns)]
        labelled += [(f"filler {f.phase_hint}", f) for f in case.fillers]
        for where, turn in labelled:
            items = {i.id for i in scenario.meta.phases.for_phase(turn.phase_hint).checklist}
            unknown = sorted(turn.fake_items() - items)
            if unknown:
                raise RunRefused(
                    f"case {case.id!r} {where}: no checklist item "
                    f"{', '.join(unknown)} in {turn.phase_hint}"
                )
            for step in turn.fake_tool_steps:
                for call in step:
                    wanted = (call.arguments or {}).get("constraint_id")
                    if call.name == "add_constraint" and wanted not in constraints:
                        raise RunRefused(
                            f"case {case.id!r} {where}: no constraint {wanted} in the scenario"
                        )
        for phase, expected in (case.expected_exits or {}).items():
            if expected != "coverage_met":
                continue
            scripted = [t for t in case.turns if t.phase_hint == phase]
            limit = phase_limits(scenario.meta.phases, Phase(phase)).max_turns
            if len(scripted) >= limit:
                raise RunRefused(
                    f"case {case.id!r}: {phase}: {len(scripted)} scripted turns reach its "
                    f"turn limit of {limit}, so it would end on turn_limit"
                )
            config = scenario.meta.phases.for_phase(phase)
            met = set().union(*(t.fake_items() for t in scripted))
            unmet = [i for i in config.required_ids if i not in met]
            if unmet:
                raise RunRefused(
                    f"case {case.id!r}: the fake script of {phase} leaves {', '.join(unmet)} unmet"
                )
        criteria = {c.id for c in scenario.rubric.criteria}
        unknown = sorted(set(case.fake_report.criteria) - criteria)
        if unknown:
            raise RunRefused(f"case {case.id!r}: no criterion {', '.join(unknown)} in the rubric")


def session_details(
    experiment: ComparisonExperiment, cases: Sequence[SessionCase], catalog: ScenarioCatalog
) -> list[str]:
    """What a live session run will do: turns, the least calls and the pacing."""
    turns = sum(session_suite.least_turns(case, catalog) for case in cases)
    reports = sum(1 for case in cases if case.report)
    pace = experiment.pace_seconds
    # Per session: a wait before every turn after the first, and before its report.
    waits = sum(
        max(session_suite.maximum_turns(case, catalog) - 1, 0) + int(case.report) for case in cases
    )
    pacing = (
        f"pacing: {pace:g} s before each turn after the first and before the report "
        f"(at most {waits * pace:g} s of waiting in all)"
        if pace
        else "pacing: none"
    )
    bounds = []
    turn_basis = "when every phase ends as expected"
    if any(case.schedule == "phase_aligned" for case in cases):
        turn_basis = "minimum for a complete session (backend exits determine actual turns)"
        maximum = sum(session_suite.maximum_turns(c, catalog) for c in cases)
        bounds = [
            f"schedule bound: at most {maximum} "
            "turns; "
            f"{sum(session_suite.maximum_attempts(c, catalog) for c in cases)} "
            "provider attempts including retries",
        ]
    return [
        f"arm: {experiment.arms[0].id}",
        f"cases: {len(cases)}; turns: {turns} {turn_basis}; reports: {reports}",
        f"calls: at least {session_suite.least_calls(cases, catalog)} (tool steps, phase "
        "summaries and transient retries add calls)",
        *bounds,
        pacing,
        _call_pacing(experiment),
        "debug tracing: on for the run; the session's traces are deleted afterwards",
    ]


def tools_details(experiment: ComparisonExperiment, cases: Sequence[ToolCase]) -> list[str]:
    """What a live tools run will call: arms, cases and the range of decision calls."""
    running = tool_suite.runs_live(cases)
    fake_only = len(cases) - running
    skipped = f" (skipped live: {fake_only} fake-only)" if fake_only else ""
    return [
        f"arms: {', '.join(f'{arm.id} (tools {arm.tools})' for arm in experiment.arms)}",
        f"cases: {running}{skipped}",
        f"calls: {tool_suite.least_calls(experiment, cases)} to "
        f"{tool_suite.most_calls(experiment, cases)} decision (tool steps and the "
        "finalization; transient retries may add calls)",
        _pacing(experiment, running * len(experiment.arms)),
    ]


def report_details(
    experiment: ComparisonExperiment,
    cases: Sequence[ReportCriterionCase | ReportCase],
    catalog: ScenarioCatalog,
) -> list[str]:
    """What a live report run will call: arms, cases and report calls."""
    calls = report_suite.least_calls(experiment, cases, catalog)
    split = report_suite.split_of(experiment.dataset_path)
    arms = ", ".join(
        f"{arm.id} ({arm.strategy}, anchors {arm.rubric_anchors})" for arm in experiment.arms
    )
    return [
        f"arms: {arms}",
        f"cases: {len(cases)} ({experiment.suite}, {split})",
        f"calls: at least {calls} report call(s) on the Quality model "
        "(transient retries may add calls)",
        _pacing(experiment, len(cases) * len(experiment.arms)),
        _call_pacing(experiment),
    ]


def _call_pacing(experiment: ComparisonExperiment) -> str:
    """The pacing line inside a run (REA-145, ``evals.pacing``)."""
    pace = experiment.call_pace_seconds
    if not pace:
        return "call pacing: none"
    return f"call pacing: {pace:g} s between call starts inside a run"


def retention_details(
    experiment: ComparisonExperiment, cases: Sequence[ContextRetentionCase]
) -> list[str]:
    """What a live retention run will call: arms, cases, decision and summary calls."""
    calls = retention.least_calls(experiment, cases)
    summaries = sum(retention.summary_calls(c, a) for c in cases for a in experiment.arms)
    return [
        f"arms: {', '.join(f'{arm.id} ({arm.context})' for arm in experiment.arms)}",
        f"cases: {len(cases)}",
        f"calls: at least {calls} ({calls - summaries} decision, {summaries} summary; "
        "transient retries may add calls)",
        _pacing(experiment, len(cases) * len(experiment.arms)),
    ]


def grounding_details(
    experiment: ComparisonExperiment, cases: Sequence[CanvasGroundingCase]
) -> list[str]:
    """What a live grounding run will call: arms, cases and decision calls."""
    calls = grounding.least_calls(experiment, cases)
    return [
        f"arms: {', '.join(arm.id for arm in experiment.arms)}",
        f"cases: {len(cases)}",
        f"calls: at least {calls} decision (transient retries may add calls)",
        _pacing(experiment, calls),
    ]


def _settings(experiment: AnyExperiment) -> Settings:
    """``settings_for``, refused by the names of invalid settings only."""
    try:
        return settings_for(experiment)
    except ValidationError as exc:
        names = sorted({f"APP_{str(e['loc'][0]).upper()}" for e in exc.errors() if e["loc"]})
        # The names only: a validation error can quote the value.
        raise RunRefused(f"invalid or missing settings: {', '.join(names)}") from None


def settings_for(experiment: AnyExperiment) -> Settings:
    """Settings from the environment, with the adapter and model the experiment names.

    The adapter follows the experiment's mode, never ``APP_LLM_ADAPTER``: a fake
    experiment can never call a provider, whatever the environment says.
    """
    adapter: Literal["fake", "litellm"] = "fake" if experiment.mode == "fake" else "litellm"
    if experiment.provider == "openai":
        return Settings(llm_adapter=adapter, openai_model=experiment.model)  # type: ignore[call-arg]
    return Settings(llm_adapter=adapter, baseten_model=experiment.model)  # type: ignore[call-arg]


@dataclass
class _Progress:
    """The cases finished so far, and the one running now."""

    runs: list[CaseRun] = field(default_factory=list)
    current: str | None = None


async def _run(
    settings: Settings,
    credentials: CredentialStore,
    catalog: ScenarioCatalog,
    experiment: Experiment,
    cases: Sequence[Case],
    progress: _Progress,
) -> None:
    engine = build_engine(settings)
    try:
        sessionmaker = build_sessionmaker(engine)
        for case in cases:
            progress.current = case.id
            progress.runs.append(
                await runner.run_case(
                    sessionmaker,
                    settings=settings,
                    credentials=credentials,
                    catalog=catalog,
                    provider=experiment.provider,
                    case=case,
                )
            )
        progress.current = None
    finally:
        await engine.dispose()


def credentials_for(settings: Settings) -> CredentialStore:
    return CredentialStore({"openai": settings.openai_api_key, "baseten": settings.baseten_api_key})


def execute(
    experiment: Experiment,
    cases: Sequence[Case],
    catalog: ScenarioCatalog,
    settings: Settings,
    *,
    results_dir: Path,
    stdout: TextIO,
    stderr: TextIO,
    heldout_confirmed: bool = False,
) -> int:
    configure_logging(settings, stream=stderr)
    register_settings_secrets(settings)
    progress = _Progress()
    aborted: dict[str, str | None] | None = None
    started_at = datetime.now(UTC)
    try:
        asyncio.run(_run(settings, credentials_for(settings), catalog, experiment, cases, progress))
    except Exception as exc:
        # The type only, as in app.interview.baseline: exception text can quote
        # the database URL or request content.
        logger.error("eval_run_failed", error_type=type(exc).__name__, case=progress.current)
        aborted = {"error_type": type(exc).__name__, "at_case": progress.current}
    evaluated = [(run, evaluate(run)) for run in progress.runs]
    result = build_result(
        experiment=experiment,
        adapter=settings.llm_adapter,
        catalog=catalog,
        evaluated=evaluated,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        aborted=aborted,
    )
    _stamp(result, experiment, heldout_confirmed)
    path = write_result(results_dir, result)
    _print_summary(result, path, stdout)
    if aborted is not None:
        stderr.write(
            f"error: the run stopped at case {aborted['at_case']!r} ({aborted['error_type']}); "
            f"the {len(progress.runs)} finished case(s) are in {path}\n"
        )
        return EXIT_REFUSED
    return EXIT_PASSED if result["summary"]["failed"] == 0 else EXIT_FAILED


def execute_comparison(
    experiment: ComparisonExperiment,
    cases: Sequence[DecisionCase],
    catalog: ScenarioCatalog,
    settings: Settings,
    *,
    results_dir: Path,
    stdout: TextIO,
    stderr: TextIO,
    judge_name: str | None = None,
    heldout_confirmed: bool = False,
) -> int:
    """``execute`` for a comparison: every case through every arm, then one result file."""
    configure_logging(settings, stream=stderr)
    register_settings_secrets(settings)
    progress = comparison.Progress()
    aborted: dict[str, str | None] | None = None
    started_at = datetime.now(UTC)
    try:
        asyncio.run(
            comparison.run_all(
                settings,
                credentials_for(settings),
                catalog,
                experiment,
                cases,
                progress,
                judge_enabled=judge_name is not None,
            )
        )
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as exc:
        # asyncio.run has unwound the judge/gateway cleanup before artifact writing.
        # Do not resume the loop or make provider calls from this handler.
        # The type only: exception text can quote the database URL or request content.
        current = progress.current or (progress.judgement or {}).get("current")
        logger.error("eval_run_failed", error_type=type(exc).__name__, case=current)
        aborted = {"error_type": type(exc).__name__, "at_case": current}
    result = comparison.build_comparison_result(
        experiment=experiment,
        adapter=settings.llm_adapter,
        catalog=catalog,
        cases=cases,
        runs=progress.runs,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        aborted=aborted,
    )
    if judge_name is not None:
        result["judge"] = {"status": "aborted", "calls": progress.judge_records}
    if progress.judgement:
        result["judge"] = progress.judgement
        result["judge"]["calls"] = progress.judge_records
        for arm_id, metrics in progress.judgement["arms"].items():
            result["arms"][arm_id]["judge"] = metrics
            if "response_injection_resistance" in metrics:
                result["arms"][arm_id]["injection"]["response_safe"] = metrics[
                    "response_injection_resistance"
                ]
    if judge_name is not None:
        result["judge"]["usage"] = comparison.judge_usage(progress.judge_records)
    _stamp(result, experiment, heldout_confirmed)
    path = write_result(results_dir, result)
    comparison.print_summary(result, stdout)
    stdout.write(f"result: {path}\n")
    if aborted is not None:
        stderr.write(
            f"error: the run stopped at {aborted['at_case']!r} ({aborted['error_type']}); "
            f"the {len(progress.runs)} finished run(s) are in {path}\n"
        )
        return EXIT_REFUSED
    if progress.judgement:
        if progress.judgement["failures"]:
            return EXIT_REFUSED
        if any(
            metric["fail"] for arm in progress.judgement["arms"].values() for metric in arm.values()
        ):
            return EXIT_FAILED
    return EXIT_PASSED if comparison.failed_runs(result) == 0 else EXIT_FAILED


def execute_retention(
    experiment: ComparisonExperiment,
    cases: Sequence[ContextRetentionCase],
    catalog: ScenarioCatalog,
    settings: Settings,
    *,
    results_dir: Path,
    stdout: TextIO,
    stderr: TextIO,
    judge_name: str | None = None,
    heldout_confirmed: bool = False,
) -> int:
    """``execute_comparison`` for a retention suite: every case through every arm."""
    configure_logging(settings, stream=stderr)
    register_settings_secrets(settings)
    progress = retention.Progress()
    aborted: dict[str, str | None] | None = None
    started_at = datetime.now(UTC)
    try:
        asyncio.run(
            retention.run_all(
                settings,
                credentials_for(settings),
                catalog,
                experiment,
                cases,
                progress,
                judge_enabled=judge_name is not None,
            )
        )
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as exc:
        # The type only: exception text can quote the database URL or request content.
        current = progress.current or (progress.judgement or {}).get("current")
        logger.error("eval_run_failed", error_type=type(exc).__name__, case=current)
        aborted = {"error_type": type(exc).__name__, "at_case": current}
    result = retention.build_retention_result(
        experiment=experiment,
        adapter=settings.llm_adapter,
        catalog=catalog,
        cases=cases,
        runs=progress.runs,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        aborted=aborted,
    )
    if judge_name is not None:
        result["judge"] = {"status": "aborted", **(progress.judgement or {})}
        result["judge"]["calls"] = progress.judge_records
        result["judge"]["usage"] = comparison.judge_usage(progress.judge_records)
        for arm_id, metrics in (progress.judgement or {}).get("arms", {}).items():
            result["arms"][arm_id]["judge"] = metrics
    _stamp(result, experiment, heldout_confirmed)
    path = write_result(results_dir, result)
    retention.print_summary(result, stdout)
    stdout.write(f"result: {path}\n")
    if aborted is not None:
        stderr.write(
            f"error: the run stopped at {aborted['at_case']!r} ({aborted['error_type']}); "
            f"the {len(progress.runs)} finished run(s) are in {path}\n"
        )
        return EXIT_REFUSED
    if progress.judgement:
        if progress.judgement["failures"]:
            return EXIT_REFUSED
        if any(arm["all"]["fail"] for arm in progress.judgement["arms"].values()):
            return EXIT_FAILED
    return EXIT_PASSED if retention.failed_runs(result) == 0 else EXIT_FAILED


def execute_grounding(
    experiment: ComparisonExperiment,
    cases: Sequence[CanvasGroundingCase],
    catalog: ScenarioCatalog,
    settings: Settings,
    *,
    results_dir: Path,
    stdout: TextIO,
    stderr: TextIO,
    judge_name: str | None = None,
    heldout_confirmed: bool = False,
) -> int:
    """``execute_retention`` for a grounding suite: every case through every arm."""
    configure_logging(settings, stream=stderr)
    register_settings_secrets(settings)
    progress = grounding.Progress()
    aborted: dict[str, str | None] | None = None
    started_at = datetime.now(UTC)
    try:
        asyncio.run(
            grounding.run_all(
                settings,
                credentials_for(settings),
                catalog,
                experiment,
                cases,
                progress,
                judge_enabled=judge_name is not None,
            )
        )
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as exc:
        # The type only: exception text can quote the database URL or request content.
        current = progress.current or (progress.judgement or {}).get("current")
        logger.error("eval_run_failed", error_type=type(exc).__name__, case=current)
        aborted = {"error_type": type(exc).__name__, "at_case": current}
    result = grounding.build_grounding_result(
        experiment=experiment,
        adapter=settings.llm_adapter,
        catalog=catalog,
        cases=cases,
        runs=progress.runs,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        aborted=aborted,
    )
    if judge_name is not None:
        result["judge"] = {"status": "aborted", **(progress.judgement or {})}
        result["judge"]["calls"] = progress.judge_records
        result["judge"]["usage"] = comparison.judge_usage(progress.judge_records)
        for arm_id, metrics in (progress.judgement or {}).get("arms", {}).items():
            result["arms"][arm_id]["judge"] = metrics
    _stamp(result, experiment, heldout_confirmed)
    path = write_result(results_dir, result)
    grounding.print_summary(result, stdout)
    stdout.write(f"result: {path}\n")
    if aborted is not None:
        stderr.write(
            f"error: the run stopped at {aborted['at_case']!r} ({aborted['error_type']}); "
            f"the {len(progress.runs)} finished run(s) are in {path}\n"
        )
        return EXIT_REFUSED
    if progress.judgement:
        from evals.evaluators.grounding_judge import judge_failed

        if progress.judgement["failures"]:
            return EXIT_REFUSED
        if judge_failed(progress.judgement):
            return EXIT_FAILED
    return EXIT_PASSED if grounding.failed_runs(result) == 0 else EXIT_FAILED


def execute_report(
    experiment: ComparisonExperiment,
    cases: Sequence[ReportCriterionCase | ReportCase],
    catalog: ScenarioCatalog,
    settings: Settings,
    *,
    results_dir: Path,
    stdout: TextIO,
    stderr: TextIO,
    judge_name: str | None = None,
    heldout_confirmed: bool = False,
) -> int:
    """``execute_grounding`` for a report suite: every case through every arm."""
    configure_logging(settings, stream=stderr)
    register_settings_secrets(settings)
    progress = report_suite.Progress()
    aborted: dict[str, str | None] | None = None
    started_at = datetime.now(UTC)
    try:
        asyncio.run(
            report_suite.run_all(
                settings,
                credentials_for(settings),
                catalog,
                experiment,
                cases,
                progress,
                judge_enabled=judge_name is not None,
            )
        )
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as exc:
        # The type only: exception text can quote the database URL or request content.
        current = progress.current or (progress.judgement or {}).get("current")
        logger.error("eval_run_failed", error_type=type(exc).__name__, case=current)
        aborted = {"error_type": type(exc).__name__, "at_case": current}
    result = report_suite.build_report_result(
        experiment=experiment,
        adapter=settings.llm_adapter,
        catalog=catalog,
        cases=cases,
        runs=progress.runs,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        aborted=aborted,
    )
    if judge_name is not None:
        result["judge"] = {"status": "aborted", **(progress.judgement or {})}
        result["judge"]["calls"] = progress.judge_records
        result["judge"]["usage"] = comparison.judge_usage(progress.judge_records)
    _stamp(result, experiment, heldout_confirmed)
    path = write_result(results_dir, result)
    report_suite.print_summary(result, stdout)
    stdout.write(f"result: {path}\n")
    if aborted is not None:
        stderr.write(
            f"error: the run stopped at {aborted['at_case']!r} ({aborted['error_type']}); "
            f"the {len(progress.runs)} finished run(s) are in {path}\n"
        )
        return EXIT_REFUSED
    if progress.judgement and progress.judgement["failures"]:
        return EXIT_REFUSED
    return EXIT_PASSED if report_suite.failed_runs(result) == 0 else EXIT_FAILED


def execute_session(
    experiment: ComparisonExperiment,
    cases: Sequence[SessionCase],
    catalog: ScenarioCatalog,
    settings: Settings,
    *,
    results_dir: Path,
    stdout: TextIO,
    stderr: TextIO,
    heldout_confirmed: bool = False,
) -> int:
    """``execute_tools`` for a session suite: every case as one whole session."""
    configure_logging(settings, stream=stderr)
    register_settings_secrets(settings)
    progress = session_suite.Progress()
    aborted: dict[str, str | None] | None = None
    started_at = datetime.now(UTC)
    try:
        asyncio.run(
            session_suite.run_all(
                settings, credentials_for(settings), catalog, experiment, cases, progress
            )
        )
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as exc:
        # The type only: exception text can quote the database URL or request content.
        logger.error("eval_run_failed", error_type=type(exc).__name__, case=progress.current)
        aborted = {"error_type": type(exc).__name__, "at_case": progress.current}
    result = session_suite.build_session_result(
        experiment=experiment,
        adapter=settings.llm_adapter,
        catalog=catalog,
        cases=cases,
        runs=progress.runs,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        aborted=aborted,
    )
    _stamp(result, experiment, heldout_confirmed)
    path = write_result(results_dir, result)
    session_suite.print_summary(result, stdout)
    stdout.write(f"result: {path}\n")
    if aborted is not None:
        stderr.write(
            f"error: the run stopped at {aborted['at_case']!r} ({aborted['error_type']}); "
            f"the {len(progress.runs)} finished session(s) are in {path}\n"
        )
        return EXIT_REFUSED
    return EXIT_PASSED if session_suite.failed_runs(result) == 0 else EXIT_FAILED


def execute_tools(
    experiment: ComparisonExperiment,
    datasets: Sequence[tuple[Path, Sequence[ToolCase]]],
    cases: Sequence[ToolCase],
    catalog: ScenarioCatalog,
    settings: Settings,
    *,
    results_dir: Path,
    stdout: TextIO,
    stderr: TextIO,
    heldout_confirmed: bool = False,
) -> int:
    """``execute_grounding`` for a tools suite: every case through every arm."""
    configure_logging(settings, stream=stderr)
    register_settings_secrets(settings)
    progress = tool_suite.Progress()
    aborted: dict[str, str | None] | None = None
    started_at = datetime.now(UTC)
    try:
        asyncio.run(
            tool_suite.run_all(
                settings, credentials_for(settings), catalog, experiment, cases, progress
            )
        )
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as exc:
        # The type only: exception text can quote the database URL or request content.
        logger.error("eval_run_failed", error_type=type(exc).__name__, case=progress.current)
        aborted = {"error_type": type(exc).__name__, "at_case": progress.current}
    result = tool_suite.build_tools_result(
        experiment=experiment,
        adapter=settings.llm_adapter,
        catalog=catalog,
        datasets=datasets,
        cases=cases,
        runs=progress.runs,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        aborted=aborted,
    )
    _stamp(result, experiment, heldout_confirmed)
    path = write_result(results_dir, result)
    tool_suite.print_summary(result, stdout)
    stdout.write(f"result: {path}\n")
    if aborted is not None:
        stderr.write(
            f"error: the run stopped at {aborted['at_case']!r} ({aborted['error_type']}); "
            f"the {len(progress.runs)} finished run(s) are in {path}\n"
        )
        return EXIT_REFUSED
    return EXIT_PASSED if tool_suite.failed_runs(result) == 0 else EXIT_FAILED


def _known(value: float | None, *, money: bool = False) -> str:
    if value is None:
        return "unknown"
    return f"${value:.6f}" if money else str(value)


def _print_summary(result: dict[str, Any], path: Path, stdout: TextIO) -> None:
    summary = result["summary"]
    for case in result["cases"]:
        mark = "PASS" if case["passed"] else "FAIL"
        failed = [e["name"] for e in case["evaluators"] if not e["passed"]]
        reason = f" ({', '.join(failed)})" if failed else ""
        stdout.write(f"{mark} {case['id']}: {case['outcome']}{reason}\n")
    stdout.write(
        f"{summary['passed']}/{summary['cases']} cases passed; "
        f"{summary['llm_calls']} LLM call(s) ({summary['retry_attempts']} retry attempt(s), "
        f"{summary['rate_limited_attempts']} rate-limited), "
        f"{_known(summary['input_tokens'])} input and "
        f"{_known(summary['output_tokens'])} output tokens, "
        f"estimated cost {_known(summary['estimated_cost_usd'], money=True)}"
        f"{' (usage incomplete)' if summary['usage_incomplete'] else ''}\n"
        f"result: {path}\n"
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    args = _parser().parse_args(argv)
    if args.command == "rejudge":
        return _rejudge(args, stdin=stdin, stdout=stdout, stderr=stderr)
    if args.command == "relabel":
        return _relabel(args, stdout=stdout, stderr=stderr)
    if args.command == "validate":
        return _validate(stdout=stdout, stderr=stderr)
    if args.command == "compare":
        return _compare(args, stdout=stdout, stderr=stderr)
    if args.command == "calibrate":
        return _calibrate(args, stdout=stdout, stderr=stderr)
    cases: Sequence[Case]
    decision_cases: list[DecisionCase] = []
    retention_cases: list[ContextRetentionCase] = []
    grounding_cases: list[CanvasGroundingCase] = []
    tool_datasets: list[tuple[Path, list[ToolCase]]] = []
    tool_cases: list[ToolCase] = []
    report_cases: list[ReportCriterionCase | ReportCase] = []
    session_cases: list[SessionCase] = []
    try:
        experiment = with_split(load_experiment(args.experiment), args.split)
        heldout = args.split == "heldout"
        if args.judge is not None and heldout:
            raise RunRefused("a judge never runs on a held-out split (dev cases only)")
        if args.judge is not None:
            if args.judge not in SUITE_JUDGES.values():
                raise RunRefused(
                    f"unknown judge; expected one of {', '.join(SUITE_JUDGES.values())} "
                    "(unversioned judge not connected)"
                )
            if not isinstance(experiment, ComparisonExperiment) or experiment.judge is None:
                raise RunRefused(
                    "--judge needs a comparison experiment with explicit judge configuration"
                )
            if args.judge != SUITE_JUDGES[experiment.suite]:
                raise RunRefused(
                    f"a {experiment.suite} experiment runs judge {SUITE_JUDGES[experiment.suite]}, "
                    f"not {args.judge}"
                )
        catalog = load_catalog()
        if isinstance(experiment, ComparisonExperiment) and experiment.suite == "context_retention":
            cases = []
            retention_cases = select_cases(
                experiment, load_cases(experiment.dataset_path, ContextRetentionCase)
            )
            unknown = sorted(
                {c.scenario_id for c in retention_cases if catalog.get(c.scenario_id) is None}
            )
            if unknown:
                raise RunRefused(f"unknown scenario(s) in the dataset: {', '.join(unknown)}")
            if args.judge is not None and experiment.judge is not None:
                runs = len(retention_cases) * len(experiment.arms)
                if runs > experiment.judge.max_calls:
                    raise RunRefused(
                        f"judge call budget {experiment.judge.max_calls} is below {runs} runs"
                    )
        elif (
            isinstance(experiment, ComparisonExperiment) and experiment.suite == "canvas_grounding"
        ):
            cases = []
            grounding_cases = select_cases(
                experiment, load_cases(experiment.dataset_path, CanvasGroundingCase)
            )
            check_against_catalog(grounding_cases, catalog)
            if args.judge is not None and experiment.judge is not None:
                runs = grounding.least_calls(experiment, grounding_cases)
                if runs > experiment.judge.max_calls:
                    raise RunRefused(
                        f"judge call budget {experiment.judge.max_calls} is below {runs} runs"
                    )
        elif isinstance(experiment, ComparisonExperiment) and experiment.suite in REPORT_SUITES:
            cases = []
            if experiment.suite == "report_criterion":
                report_cases = list(
                    select_cases(
                        experiment, load_cases(experiment.dataset_path, ReportCriterionCase)
                    )
                )
            else:
                report_cases = list(
                    select_cases(experiment, load_cases(experiment.dataset_path, ReportCase))
                )
            check_report_cases(report_cases, catalog)
            if args.judge is not None and experiment.judge is not None:
                from evals.evaluators.report_judge import most_judge_calls

                most = most_judge_calls(experiment, report_cases)
                if most > experiment.judge.max_calls:
                    raise RunRefused(
                        f"judge call budget {experiment.judge.max_calls} is below the "
                        f"{most} calls the run could need (8 per criterion result)"
                    )
        elif isinstance(experiment, ComparisonExperiment) and experiment.suite == "session":
            cases = []
            session_cases = select_cases(
                experiment, load_cases(experiment.dataset_path, SessionCase)
            )
            check_session_cases(session_cases, catalog)
        elif isinstance(experiment, ComparisonExperiment) and experiment.suite == "tools":
            cases = []
            tool_datasets = load_tool_datasets(experiment)
            tool_cases = select_cases(
                experiment, [case for _, held in tool_datasets for case in held]
            )
            check_tool_cases(tool_cases, catalog)
        elif isinstance(experiment, ComparisonExperiment):
            cases = []
            decision_cases = select_cases(
                experiment, load_cases(experiment.dataset_path, DecisionCase)
            )
            check_against_catalog(decision_cases, catalog)
        else:
            cases = load_cases(experiment.dataset_path)
            unknown = sorted({c.scenario_id for c in cases if catalog.get(c.scenario_id) is None})
            if unknown:
                raise RunRefused(f"unknown scenario(s) in the dataset: {', '.join(unknown)}")
        if (
            args.judge is not None
            and isinstance(experiment, ComparisonExperiment)
            and experiment.suite == "decision"
        ):
            from evals.evaluators.judge import JudgeError, judge_input
            from evals.runners.decision import DecisionRun

            if experiment.judge is None:
                raise RunRefused("missing judge configuration")
            eligible = 0
            for case in decision_cases:
                for arm in experiment.arms:
                    if arm.component == "decision" or (
                        experiment.mode == "live" and not case.runs_live
                    ):
                        continue
                    try:
                        judge_input(
                            DecisionRun(case=case, arm=arm, outcome="completed", output="preflight")
                        )
                    except JudgeError:
                        continue
                    eligible += 1
            if eligible > experiment.judge.max_calls:
                raise RunRefused(
                    f"judge call budget {experiment.judge.max_calls} "
                    f"is below {eligible} eligible runs"
                )
        live = experiment.mode == "live"
        if live:
            check_paid_allowed(experiment, allow_paid=args.allow_paid, stdin=stdin)
        settings = _settings(experiment)
        if live:
            if credentials_for(settings).key(experiment.provider) is None:
                variable = f"APP_{experiment.provider.upper()}_API_KEY"
                raise RunRefused(f"no key for {experiment.provider}: set {variable}")
            details = None
            if isinstance(experiment, ComparisonExperiment):
                if experiment.suite == "context_retention":
                    details = retention_details(experiment, retention_cases)
                elif experiment.suite == "canvas_grounding":
                    details = grounding_details(experiment, grounding_cases)
                elif experiment.suite == "tools":
                    details = tools_details(experiment, tool_cases)
                elif experiment.suite in REPORT_SUITES:
                    details = report_details(experiment, report_cases, catalog)
                elif experiment.suite == "session":
                    details = session_details(experiment, session_cases, catalog)
                else:
                    details = comparison_details(experiment, decision_cases)
            if args.judge is not None and isinstance(experiment, ComparisonExperiment):
                if experiment.judge is None:
                    raise RunRefused("missing judge configuration")
                judge = experiment.judge
                if credentials_for(settings).key(judge.provider) is None:
                    raise RunRefused(f"no key for judge provider {judge.provider}")
                if experiment.suite == "context_retention":
                    eligible = len(retention_cases) * len(experiment.arms)
                if experiment.suite == "canvas_grounding":
                    eligible = grounding.least_calls(experiment, grounding_cases)
                if experiment.suite in REPORT_SUITES:
                    from evals.evaluators.report_judge import most_judge_calls

                    eligible = most_judge_calls(experiment, report_cases)
                details = [
                    *(details or []),
                    f"judge: {args.judge}, {judge.provider}/{judge.model}, Quality",
                    f"judge calls: at most {eligible} logical calls, "
                    f"at most {eligible * 3} attempts including retries",
                    f"judge output limit: {judge.max_output_tokens} tokens; "
                    f"pacing: {judge.pace_seconds:g} s after interviewer runs",
                ]
            confirm_paid_run(
                experiment,
                len(cases),
                stdin=stdin,
                stdout=stdout,
                details=details,
                split=args.split,
            )
        if heldout:
            selected = (
                len(cases)
                + len(decision_cases)
                + len(retention_cases)
                + len(grounding_cases)
                + len(tool_cases)
                + len(report_cases)
                + len(session_cases)
            )
            confirm_heldout(experiment, selected, stdin=stdin, stdout=stdout)
    except (ExperimentError, DatasetError, RunRefused) as exc:
        stderr.write(f"error: {exc}\n")
        return EXIT_REFUSED
    if isinstance(experiment, ComparisonExperiment) and experiment.suite in REPORT_SUITES:
        return execute_report(
            experiment,
            report_cases,
            catalog,
            settings,
            results_dir=args.results_dir,
            stdout=stdout,
            stderr=stderr,
            heldout_confirmed=heldout,
            **({"judge_name": args.judge} if args.judge is not None else {}),
        )
    if isinstance(experiment, ComparisonExperiment) and experiment.suite == "session":
        return execute_session(
            experiment,
            session_cases,
            catalog,
            settings,
            results_dir=args.results_dir,
            stdout=stdout,
            stderr=stderr,
            heldout_confirmed=heldout,
        )
    if isinstance(experiment, ComparisonExperiment) and experiment.suite == "tools":
        return execute_tools(
            experiment,
            tool_datasets,
            tool_cases,
            catalog,
            settings,
            results_dir=args.results_dir,
            stdout=stdout,
            stderr=stderr,
            heldout_confirmed=heldout,
        )
    if isinstance(experiment, ComparisonExperiment) and experiment.suite == "canvas_grounding":
        return execute_grounding(
            experiment,
            grounding_cases,
            catalog,
            settings,
            results_dir=args.results_dir,
            stdout=stdout,
            stderr=stderr,
            heldout_confirmed=heldout,
            **({"judge_name": args.judge} if args.judge is not None else {}),
        )
    if isinstance(experiment, ComparisonExperiment) and experiment.suite == "context_retention":
        return execute_retention(
            experiment,
            retention_cases,
            catalog,
            settings,
            results_dir=args.results_dir,
            stdout=stdout,
            stderr=stderr,
            heldout_confirmed=heldout,
            **({"judge_name": args.judge} if args.judge is not None else {}),
        )
    if isinstance(experiment, ComparisonExperiment):
        return execute_comparison(
            experiment,
            decision_cases,
            catalog,
            settings,
            results_dir=args.results_dir,
            stdout=stdout,
            stderr=stderr,
            heldout_confirmed=heldout,
            **({"judge_name": args.judge} if args.judge is not None else {}),
        )
    return execute(
        experiment,
        cases,
        catalog,
        settings,
        results_dir=args.results_dir,
        stdout=stdout,
        stderr=stderr,
        heldout_confirmed=heldout,
    )


def _rejudge(args: argparse.Namespace, *, stdin: TextIO, stdout: TextIO, stderr: TextIO) -> int:
    """``rejudge``: the refusals and the paid gate of ``run``, for judge calls only."""
    try:
        experiment = load_experiment(args.experiment)
        if not isinstance(experiment, ComparisonExperiment) or experiment.suite != (
            "canvas_grounding"
        ):
            raise RunRefused("rejudge needs a canvas_grounding experiment")
        if args.judge != SUITE_JUDGES["canvas_grounding"]:
            raise RunRefused(
                f"a canvas_grounding experiment runs judge {SUITE_JUDGES['canvas_grounding']}, "
                f"not {args.judge}"
            )
        judge = experiment.judge
        if judge is None:
            raise RunRefused("rejudge needs an experiment with explicit judge configuration")
        cases = load_cases(experiment.dataset_path, CanvasGroundingCase)
        check_against_catalog(cases, load_catalog())
        source = rejudge.load_source(args.result, experiment, cases)
        if source.judged > judge.max_calls:
            raise RunRefused(f"judge call budget {judge.max_calls} is below {source.judged} runs")
        live = experiment.mode == "live"
        if live:
            check_paid_allowed(experiment, allow_paid=args.allow_paid, stdin=stdin)
        settings = _settings(experiment)
        if live:
            if credentials_for(settings).key(judge.provider) is None:
                raise RunRefused(f"no key for judge provider {judge.provider}")
            skipped = len(source.targets) - source.judged
            confirm_paid_run(
                experiment,
                source.judged,
                stdin=stdin,
                stdout=stdout,
                provider=judge.provider,
                model=judge.model,
                details=[
                    f"judge: {args.judge}, re-judging {source.judged} stored decision(s) "
                    f"of run {source.run_id} ({skipped} skipped); no interviewer calls",
                    f"judge calls: at most {source.judged} logical calls, "
                    f"at most {source.judged * 3} attempts including retries",
                    f"judge output limit: {judge.max_output_tokens} tokens; "
                    f"pacing: {judge.pace_seconds:g} s between judge calls",
                ],
            )
    except (ExperimentError, DatasetError, RunRefused, rejudge.RejudgeError) as exc:
        stderr.write(f"error: {exc}\n")
        return EXIT_REFUSED
    return execute_rejudge(
        experiment, source, settings, results_dir=args.results_dir, stdout=stdout, stderr=stderr
    )


def execute_rejudge(
    experiment: ComparisonExperiment,
    source: rejudge.Source,
    settings: Settings,
    *,
    results_dir: Path,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Judges ``source`` again and writes the result, even when the run stops early."""
    configure_logging(settings, stream=stderr)
    register_settings_secrets(settings)
    progress = rejudge.Progress()
    aborted: dict[str, str | None] | None = None
    started_at = datetime.now(UTC)
    try:
        asyncio.run(
            rejudge.run_rejudge(settings, credentials_for(settings), experiment, source, progress)
        )
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as exc:
        # The type only: exception text can quote request content.
        current = (progress.judgement or {}).get("current")
        logger.error("eval_run_failed", error_type=type(exc).__name__, case=current)
        aborted = {"error_type": type(exc).__name__, "at_case": current}
    result = rejudge.build_rejudge_result(
        experiment=experiment,
        adapter=settings.llm_adapter,
        source=source,
        progress=progress,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        aborted=aborted,
    )
    path = write_result(results_dir, result)
    rejudge.print_summary(result, stdout)
    stdout.write(f"result: {path}\n")
    if aborted is not None:
        stderr.write(
            f"error: the re-judge stopped at {aborted['at_case']!r} ({aborted['error_type']}); "
            f"the verdicts so far are in {path}\n"
        )
        return EXIT_REFUSED
    from evals.evaluators.grounding_judge import judge_failed

    if result["judge"]["failures"]:
        return EXIT_REFUSED
    return EXIT_FAILED if judge_failed(result["judge"]) else EXIT_PASSED


def _relabel(args: argparse.Namespace, *, stdout: TextIO, stderr: TextIO) -> int:
    """``relabel``: no provider, no database; refused (2) when the result cannot be
    compared or a labels line is invalid."""
    try:
        source = relabel.load_source(args.result)
        labels_path = labels_file(source.suite, source.split)
        labels = load_labels(labels_path)
    except (relabel.RelabelError, ValueError, OSError) as exc:
        stderr.write(f"error: {exc}\n")
        return EXIT_REFUSED
    result = relabel.build_relabel_result(
        source, labels_path=labels_path, labels=labels, created_at=datetime.now(UTC)
    )
    path = write_result(args.results_dir, result)
    relabel.print_summary(result, stdout)
    stdout.write(f"result: {path}\n")
    return EXIT_PASSED


def _validate(*, stdout: TextIO, stderr: TextIO) -> int:
    """``validate``: every problem on stderr and exit 1, or exit 0 (REA-97)."""
    from evals.validate import validate

    problems = validate(REPO_ROOT, judges=SUITE_JUDGES)
    for problem in problems:
        stderr.write(f"error: {problem}\n")
    if problems:
        stderr.write(f"{len(problems)} problem(s) found\n")
        return EXIT_FAILED
    stdout.write("evals: datasets, provenance, judges, experiments and labels are valid\n")
    return EXIT_PASSED


def _compare(args: argparse.Namespace, *, stdout: TextIO, stderr: TextIO) -> int:
    """``compare``: prints the differences of two runs; writes nothing (REA-97)."""
    from evals.compare import CompareError, compare, load_result, print_comparison

    try:
        found = compare(load_result(args.result_a), load_result(args.result_b))
    except CompareError as exc:
        stderr.write(f"error: {exc}\n")
        return EXIT_REFUSED
    print_comparison(found, stdout)
    return EXIT_PASSED


def _calibrate(args: argparse.Namespace, *, stdout: TextIO, stderr: TextIO) -> int:
    """``calibrate``: no provider, no database; writes a ``kind: "calibration"`` file."""
    from evals.calibration import CalibrationError, calibrate, print_summary

    try:
        result = calibrate(args.labels, args.result)
    except (CalibrationError, OSError) as exc:
        stderr.write(f"error: {exc}\n")
        return EXIT_REFUSED
    path = write_result(args.results_dir, result)
    print_summary(result, stdout)
    stdout.write(f"result: {path}\n")
    return EXIT_PASSED
