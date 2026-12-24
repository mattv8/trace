"""Command line of joint-variation studies."""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from .engine import Execution, run_study
from .replay import recorded_case, replay
from .testbench import testbench_problem


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--study", required=True, metavar="ID", help="a study declared in simulation_spec.studies")
    parser.add_argument("--workers", type=int, default=1, help="cases to solve at the same time (default 1)")
    parser.add_argument("--timeout", type=float, default=60.0, metavar="S", help="limit for one case (default 60 s)")
    parser.add_argument("--report", type=Path, metavar="FILE", help="write the JSON report, or read it with --replay")
    parser.add_argument("--replay", metavar="CASE", help="run one case of the report again and compare it")


def execute(design: dict, options: argparse.Namespace) -> int:
    """Return 0 when no bound broke and nothing is missing, or when a replay matches its record; otherwise 1."""
    problem = testbench_problem(design, options.study)
    execution = Execution(workers=options.workers, timeout_s=options.timeout)
    if options.replay:
        if options.report is None:
            raise ValueError("--replay needs the --report that recorded the case")
        repeated = replay(problem, recorded_case(options.report.read_text(encoding="utf-8"), options.replay), execution)
        print(repeated.summary())
        return 0 if repeated.same_circuit and repeated.result.metrics == repeated.recorded["metrics"] else 1
    report = run_study(problem, execution)
    if options.report:
        options.report.write_text(report.to_json(), encoding="utf-8")
    print(report.summary())
    return 0 if report.status == "pass" else 1


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tracecad.sim.study", description=(
        "Vary the uncertain inputs of a testbench together and report the worst margins that the runs found."))
    parser.add_argument("design", type=Path, help="design JSON with a simulation_spec")
    add_arguments(parser)
    options = parser.parse_args(arguments)
    try:
        return execute(json.loads(options.design.read_text(encoding="utf-8")), options)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
