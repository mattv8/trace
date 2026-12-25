"""Command line of joint-variation studies, for `tracecad study` and `python -m tracecad.sim.study`."""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ..host import pool_capacity, worker_request

if TYPE_CHECKING:
    from .engine import Problem


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """How to run a study, whatever it varies; `execute` reads these options."""
    parser.add_argument("--workers", type=worker_request, metavar="N|auto",
                        help="cases to solve at the same time (default: auto, as many as this host can run)")
    parser.add_argument("--timeout", type=float, default=60.0, metavar="S", help="limit for one case (default 60 s)")
    parser.add_argument("--report", type=Path, metavar="FILE", help="write the JSON report, or read it with --replay")
    parser.add_argument("--replay", metavar="CASE", help="run one case of the report again and compare it")


def add_design_arguments(parser: argparse.ArgumentParser) -> None:
    """Which study of a design to run, and how; `run` reads these options."""
    parser.add_argument("--study", required=True, metavar="ID", help="a study declared in simulation_spec.studies")
    add_arguments(parser)


def run(design: dict, options: argparse.Namespace) -> int:
    from .testbench import bench_problem

    return execute(bench_problem(design, options.study), options)


def execute(problem: "Problem", options: argparse.Namespace) -> int:
    """Return 0 for a study that passes and for a replay that is identical in every respect; otherwise 1."""
    # Loading the solver would slow down every other command of tracecad.
    from .engine import Execution, run_study
    from .replay import recorded_case, replay

    if options.replay:
        if options.report is None:
            raise ValueError("--replay needs the --report that recorded the case")
        execution = Execution(workers=1 if options.workers is None else options.workers, timeout_s=options.timeout)
        repeated = replay(problem, recorded_case(options.report.read_text(encoding="utf-8"), options.replay), execution)
        print(repeated.summary())
        return 0 if repeated.identical else 1
    if options.report:
        options.report.open("a").close()  # A path that nobody can write to is refused now, not after hours of runs.
    workers = pool_capacity() if options.workers is None else options.workers
    execution = Execution(workers=workers, timeout_s=options.timeout)
    report = run_study(problem, execution)
    if options.report:
        options.report.write_text(report.to_json(), encoding="utf-8")
    print(report.summary())
    return 0 if report.status == "pass" else 1


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tracecad.sim.study", description=(
        "Vary the uncertain inputs of a testbench together and report the worst margins that the runs found."))
    parser.add_argument("design", type=Path, help="design JSON with a simulation_spec")
    add_design_arguments(parser)
    options = parser.parse_args(arguments)
    try:
        return run(json.loads(options.design.read_text(encoding="utf-8")), options)
    except (OSError, ValueError) as error:
        parser.error(str(error))
