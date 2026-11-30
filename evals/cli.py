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

Exit codes: 0 every case passed, 1 a case failed an evaluator, 2 refused,
invalid input, or the run stopped early.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TextIO

import structlog
from pydantic import ValidationError

from app.config import Settings
from app.content.loader import ScenarioCatalog, load_catalog
from app.observability.logging import configure_logging, register_settings_secrets
from app.persistence.database import build_engine, build_sessionmaker
from app.settings.credentials import CredentialStore
from evals.dataset import Case, DatasetError, load_cases
from evals.evaluators.deterministic import evaluate
from evals.experiment import Experiment, ExperimentError, load_experiment
from evals.results import RESULTS_DIR, build_result, write_result
from evals.runners import baseline as runner
from evals.runners.baseline import CaseRun

logger = structlog.stdlib.get_logger(__name__)

EXIT_PASSED = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2


class RunRefused(Exception):
    """The run must not start. The message says why."""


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
    return parser


def check_paid_allowed(experiment: Experiment, *, allow_paid: bool, stdin: TextIO) -> None:
    """Raises ``RunRefused`` for a live run without ``--allow-paid`` or a terminal."""
    if not allow_paid:
        raise RunRefused(
            f"experiment {experiment.id!r} is live and makes paid provider calls; "
            "pass --allow-paid to run it"
        )
    if not stdin.isatty():
        raise RunRefused("a live run needs an interactive terminal to confirm it")


def confirm_paid_run(
    experiment: Experiment, case_count: int, *, stdin: TextIO, stdout: TextIO
) -> None:
    """Shows what will be paid for; raises ``RunRefused`` unless the answer is ``yes``."""
    stdout.write(
        "This run makes PAID provider calls.\n"
        f"  provider: {experiment.provider}\n"
        f"  model:    {experiment.model}\n"
        f"  cases: {case_count} (at least one call each; transient retries may add calls)\n"
        "Type 'yes' to start: "
    )
    stdout.flush()
    if stdin.readline().strip() != "yes":
        raise RunRefused("live run not confirmed")


def settings_for(experiment: Experiment) -> Settings:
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
    path = write_result(results_dir, result)
    _print_summary(result, path, stdout)
    if aborted is not None:
        stderr.write(
            f"error: the run stopped at case {aborted['at_case']!r} ({aborted['error_type']}); "
            f"the {len(progress.runs)} finished case(s) are in {path}\n"
        )
        return EXIT_REFUSED
    return EXIT_PASSED if result["summary"]["failed"] == 0 else EXIT_FAILED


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
        f"{summary['llm_calls']} LLM call(s), {_known(summary['input_tokens'])} input and "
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
    try:
        experiment = load_experiment(args.experiment)
        cases = load_cases(experiment.dataset_path)
        catalog = load_catalog()
        unknown = sorted({c.scenario_id for c in cases if catalog.get(c.scenario_id) is None})
        if unknown:
            raise RunRefused(f"unknown scenario(s) in the dataset: {', '.join(unknown)}")
        live = experiment.mode == "live"
        if live:
            check_paid_allowed(experiment, allow_paid=args.allow_paid, stdin=stdin)
        try:
            settings = settings_for(experiment)
        except ValidationError as exc:
            names = sorted({f"APP_{str(e['loc'][0]).upper()}" for e in exc.errors() if e["loc"]})
            # The names only: a validation error can quote the value.
            raise RunRefused(f"invalid or missing settings: {', '.join(names)}") from None
        if live:
            if credentials_for(settings).key(experiment.provider) is None:
                variable = f"APP_{experiment.provider.upper()}_API_KEY"
                raise RunRefused(f"no key for {experiment.provider}: set {variable}")
            confirm_paid_run(experiment, len(cases), stdin=stdin, stdout=stdout)
    except (ExperimentError, DatasetError, RunRefused) as exc:
        stderr.write(f"error: {exc}\n")
        return EXIT_REFUSED
    return execute(
        experiment,
        cases,
        catalog,
        settings,
        results_dir=args.results_dir,
        stdout=stdout,
        stderr=stderr,
    )
