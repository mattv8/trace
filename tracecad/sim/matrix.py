"""Run a declared case matrix and accept it only on complete evidence.

A matrix passes when every declared case ran exactly once and passed. Each case
runs in a worker process that leads its own process group, so the case limit
also ends the solver which that case started.
"""

import argparse
import hashlib
import itertools
import json
import math
import multiprocessing
import os
import platform
import re
import signal
import tempfile
import time
import traceback
from collections import Counter, deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import asdict, dataclass, field, replace
from multiprocessing import connection
from pathlib import Path
from typing import Literal, NamedTuple, get_args

from pydantic import TypeAdapter

from . import service

AxisValue = str | int | float
Status = Literal["pass", "fail", "unavailable", "timeout", "error"]
WorstIs = Mapping[str, Literal["min", "max"]]
Outcome = tuple[Mapping[str, float], Sequence[str], Mapping[str, str]]
Evaluate = Callable[["Case"], Outcome]

SCHEMA = "trace-case-matrix/1"
MAX_WORKERS = 64
_ID_TEXT = re.compile(r"[A-Za-z0-9_.+-]+")
_REASON_LENGTH = 500
_STARTED = "started"
_START_LIMIT_S = 60.0
_EXIT_GRACE_S = 1.0


class Unavailable(RuntimeError):
    """An evaluation could not observe its case, for example without a model or solver."""


class MergeRefused(ValueError):
    """The shards do not belong to one run of the declared matrix."""


@dataclass(frozen=True)
class Case:
    id: str
    axes: Mapping[str, AxisValue]

    def __post_init__(self):
        if not self.id or not all(map(_is_axis_value, self.axes.values())):
            raise ValueError("a case needs an ID and text or finite numbers on its axes")
        object.__setattr__(self, "axes", dict(self.axes))


@dataclass(frozen=True)
class CaseResult:
    case: Case
    status: Status
    metrics: Mapping[str, float]
    findings: tuple[str, ...]
    elapsed_s: float
    provenance: Mapping[str, str]

    def __post_init__(self):
        if self.status not in get_args(Status):
            raise ValueError(f"unknown case status {self.status!r}")
        if (self.status == "pass") == bool(self.findings):
            raise ValueError("a case passes exactly when it has no findings")
        if self.status == "pass" and not self.metrics:
            raise ValueError("a case that measured nothing cannot pass")
        if not all(map(math.isfinite, self.metrics.values())):
            raise ValueError("metrics must be finite")


@dataclass(frozen=True)
class Shard:
    """One of `count` similar parts of a matrix, counted from one."""

    index: int
    count: int

    def __post_init__(self):
        if not 1 <= self.index <= self.count:
            raise ValueError(f"there is no shard {self}")

    def __str__(self) -> str:
        return f"{self.index}/{self.count}"

    @classmethod
    def parse(cls, text: str) -> "Shard":
        match = re.fullmatch(r"(\d+)/(\d+)", text)
        if not match:
            raise ValueError(f"expected a shard such as 2/4, not {text!r}")
        return cls(int(match.group(1)), int(match.group(2)))

    def select(self, cases: Sequence[Case]) -> tuple[Case, ...]:
        return tuple(cases[self.index - 1::self.count])


class Extreme(NamedTuple):
    case: str
    value: float


@dataclass(frozen=True)
class MatrixReport:
    """What ran of a declared matrix, and whether that is enough to pass.

    `worst_is` lists the metrics that every passing case must measure, with the
    end of each that is worst. `uniform` lists the provenance that must be the
    same in every case. A shard alone is incomplete and never passes.
    """

    declared: tuple[Case, ...]
    results: tuple[CaseResult, ...]
    worst_is: WorstIs
    identity: Mapping[str, str]
    uniform: tuple[str, ...]
    shard: Shard | None = None

    @property
    def covered(self) -> tuple[Case, ...]:
        return self.shard.select(self.declared) if self.shard else self.declared

    @property
    def case_problems(self) -> tuple[str, ...]:
        """Why the cases that this report covers do not all count as passed."""
        runs: dict[str, list[CaseResult]] = {}
        for result in self.results:
            runs.setdefault(result.case.id, []).append(result)
        problems = [problem for case in self.covered for problem in self._problems_of(case, runs.pop(case.id, []))]
        part = f" of shard {self.shard}" if self.shard else ""
        problems += [f"{case_id}: not a declared case{part}" for case_id in runs]
        return (*problems, *self._unrecorded(), *self.mixed_provenance)

    @property
    def mixed_provenance(self) -> tuple[str, ...]:
        """Which provenance differs between cases although it must not."""
        problems = []
        for key in self.uniform:
            values = Counter(result.provenance[key] for result in self._observed() if key in result.provenance)
            if len(values) > 1:
                counts = ", ".join(f"{value} in {count}" for value, count in sorted(values.items()))
                problems.append(f"{key} differs between cases: {counts}")
        return tuple(problems)

    @property
    def problems(self) -> tuple[str, ...]:
        """Every reason why the whole declared matrix has not passed."""
        if self.shard is None:
            return self.case_problems
        return (*self.case_problems,
                f"shard {self.shard} covers {len(self.covered)} of {len(self.declared)} declared cases")

    @property
    def status(self) -> Literal["pass", "fail", "incomplete"]:
        if self.case_problems:
            return "fail"
        return "incomplete" if self.shard else "pass"

    @property
    def passed(self) -> bool:
        return self.status == "pass"

    @property
    def worst(self) -> dict[str, Extreme]:
        """The worst value of each metric with the first declared case that reached it."""
        choose = {"min": min, "max": max}
        worst = {}
        for metric, end in self.worst_is.items():
            measured = [Extreme(result.case.id, result.metrics[metric]) for result in self.results if metric in result.metrics]
            if measured:
                worst[metric] = choose[end](measured, key=lambda extreme: extreme.value)
        return worst

    @property
    def content_sha256(self) -> str:
        """Digest of everything but run times, so repeated evidence can be compared."""
        content = asdict(self)
        for result in content["results"]:
            del result["elapsed_s"]
        return hashlib.sha256(json.dumps(content, sort_keys=True, allow_nan=False).encode()).hexdigest()

    def to_json(self) -> str:
        """Serialize so that equal reports have equal bytes."""
        return json.dumps({
            "schema": SCHEMA, "status": self.status, "problems": self.problems,
            "worst": {metric: extreme._asdict() for metric, extreme in self.worst.items()},
            "content_sha256": self.content_sha256, "report": asdict(self),
        }, indent=1, sort_keys=True, allow_nan=False) + "\n"

    @classmethod
    def from_json(cls, text: str) -> "MatrixReport":
        """Read a report back, refusing any text that `to_json` would not have written."""
        data = json.loads(text)
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            raise ValueError(f"not a {SCHEMA} report")
        report = TypeAdapter(cls).validate_json(json.dumps(data.get("report")), strict=True)
        if report.to_json() != text:
            raise ValueError("the report was edited or written by another version")
        return report

    def summary(self) -> str:
        passed = sum(result.status == "pass" for result in self.results)
        lines = [f"{self.status.upper()}: {passed} of {len(self.declared)} declared cases passed"]
        lines += [f"  {problem}" for problem in self.problems]
        width = max(map(len, self.worst_is), default=0)
        lines += [f"  worst {metric:<{width}}  {extreme.value:<12.9g}  {extreme.case}"
                  for metric, extreme in self.worst.items()]
        return "\n".join(lines)

    def _problems_of(self, case: Case, runs: list[CaseResult]) -> list[str]:
        if not runs:
            return [f"{case.id}: not run"]
        if len(runs) > 1:
            return [f"{case.id}: ran {len(runs)} times"]
        [result] = runs
        if result.case != case:
            return [f"{case.id}: ran with other axis values"]
        if result.status != "pass":
            return [f"{case.id}: {result.status}: {'; '.join(result.findings)}"]
        return [f"{case.id}: {metric} was not measured" for metric in self.worst_is if metric not in result.metrics]

    def _observed(self) -> list[CaseResult]:
        return [result for result in self.results if result.status in ("pass", "fail")]

    def _unrecorded(self) -> list[str]:
        return [f"{result.case.id}: {key} was not recorded"
                for result in self._observed() for key in self.uniform if key not in result.provenance]


def product_cases(axes: Mapping[str, Sequence[AxisValue]]) -> tuple[Case, ...]:
    """Cross every axis; the last one varies fastest, and each ID spells out its axis values."""
    if not axes or not all(axes.values()):
        raise ValueError("a matrix needs an axis, and every axis needs a value")
    texts = [str(text) for name, values in axes.items() for text in (name, *values)]
    if not all(map(_ID_TEXT.fullmatch, texts)):
        raise ValueError("axis names and values may hold letters, digits and _ . + -")
    points = [dict(zip(axes, values, strict=True)) for values in itertools.product(*axes.values())]
    return _distinct(Case(",".join(f"{name}={value}" for name, value in point.items()), point) for point in points)


def run_matrix(cases: Sequence[Case], evaluate: Evaluate, *, workers: int, timeout_s: float,
               worst_is: WorstIs | None = None, identity: Mapping[str, str] | None = None,
               uniform: Sequence[str] = ("solver",), shard: Shard | None = None,
               on_result: Callable[[CaseResult], None] | None = None) -> MatrixReport:
    """Evaluate the declared cases, or one shard of them, in at most `workers` processes.

    The workers import `evaluate`, so it must be a module-level function or a
    `functools.partial` of one. It returns metrics, findings and provenance. It
    raises `Unavailable` when it cannot observe the case and `TimeoutError` when
    a limit of its own ran out. `timeout_s` bounds each evaluation, without the
    start of its worker. A worker evaluates several cases one after another, so
    `evaluate` must not keep state between them.
    """
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ValueError(f"workers must be a whole number from 1 to {MAX_WORKERS}")
    if not (math.isfinite(timeout_s) and timeout_s > 0):
        raise ValueError("the case limit must be a positive time")
    report = MatrixReport(_distinct(cases), (), dict(worst_is or {}), _full_identity(identity or {}), tuple(uniform), shard)
    if not report.covered:
        raise ValueError(f"shard {shard} of {len(report.declared)} cases is empty")
    results = []
    with closing(_evaluate_all(report.covered, evaluate, workers, timeout_s)) as arriving:
        for result in arriving:
            results.append(result)
            if on_result:
                on_result(result)
    return replace(report, results=_in_declared_order(report.declared, results))


def merge_reports(cases: Sequence[Case], reports: Iterable[MatrixReport], *,
                  identity: Mapping[str, str] | None = None) -> MatrixReport:
    """Join shards into one report on the declared cases, or refuse shards of different runs.

    With `identity`, the shards must also match the inputs of the merging side.
    """
    reports = tuple(reports)
    if not reports:
        raise MergeRefused("there is nothing to merge")
    cases, first = _distinct(cases), reports[0]
    expected = first.identity if identity is None else _full_identity(identity)
    for report in reports:
        if report.declared != cases:
            raise MergeRefused("a shard has other declared cases")
        if (report.worst_is, report.uniform) != (first.worst_is, first.uniform):
            raise MergeRefused("the shards have other worst-case or uniformity rules")
        for key in sorted(expected.keys() | report.identity.keys()):
            if expected.get(key) != report.identity.get(key):
                raise MergeRefused(f"{key} differs: {expected.get(key)} and {report.identity.get(key)}")
    results = [result for report in reports for result in report.results]
    merged = replace(first, results=_in_declared_order(cases, results), shard=None)
    if merged.mixed_provenance:
        raise MergeRefused("; ".join(merged.mixed_provenance))
    return merged


def solve_case(design: dict, settings: dict) -> Outcome:
    """Solve one declared bench and corner of any design, judged by the bench's own assertions."""
    try:
        solution = service.solve(design, settings)
    except ValueError as error:
        raise Unavailable(str(error)) from error
    metrics, findings = {}, []
    for check in solution.checks():
        name = check["name"]
        if "value" in check:
            metrics[name] = check["value"]
        if "margin" in check:
            metrics[f"{name}.margin"] = check["margin"]
        if check["status"] == "fail":
            findings.append(f"{name}: {check['metric']} of {check['probe']} is {check['value']:.6g} {check['unit']},"
                            f" limits {check['minimum']} to {check['maximum']}")
        elif check["status"] != "pass":
            findings.append(f"{name}: {check['detail']}")
    wave = solution.wave
    return metrics, findings, {
        "solver": f"{wave['engine']}-{wave['version']}", "compiled_sha256": solution.compiled_sha256,
        "waveform_sha256": solution.waveform_sha256, "samples": str(len(wave["x"])),
    }


@dataclass(frozen=True)
class Gate:
    """A declared matrix that can be run, split into shards and merged from the command line.

    `identity` returns digests of further inputs that every shard must share.
    """

    title: str
    cases: tuple[Case, ...]
    evaluate: Evaluate
    timeout_s: float
    worst_is: WorstIs = field(default_factory=dict)
    identity: Callable[[], Mapping[str, str]] = dict

    def main(self, arguments: Sequence[str] | None = None) -> int:
        """Return 0 when all covered cases passed, 1 when they did not; refused input exits with 2."""
        parser = self._parser()
        options = parser.parse_args(arguments)
        try:
            report = self._merge(options.merge) if options.merge else self._run(options)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        if options.out:
            options.out.write_text(report.to_json(), encoding="ascii")
        print(f"{self.title}\n{report.summary()}")
        return 1 if report.case_problems else 0

    def _parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(description=f"{self.title}: {len(self.cases)} cases, all of which must pass.")
        parser.add_argument("--workers", type=int, default=1, help="cases to solve at the same time (default 1)")
        parser.add_argument("--out", type=Path, metavar="FILE", help="write the JSON report")
        part = parser.add_mutually_exclusive_group()
        part.add_argument("--shard", type=Shard.parse, metavar="I/N",
                          help="run part I of N; exit 0 then means that this part passed, not the gate")
        part.add_argument("--merge", type=Path, nargs="+", metavar="FILE", help="judge the reports of all shards instead")
        return parser

    def _run(self, options: argparse.Namespace) -> MatrixReport:
        total = len(options.shard.select(self.cases) if options.shard else self.cases)
        count = itertools.count(1)

        def show(result: CaseResult) -> None:
            print(f"[{next(count)}/{total}] {result.status:<11} {result.elapsed_s:6.2f} s  {result.case.id}", flush=True)

        return run_matrix(self.cases, self.evaluate, workers=options.workers, timeout_s=self.timeout_s,
                          worst_is=self.worst_is, identity=self.identity(), shard=options.shard, on_result=show)

    def _merge(self, paths: Sequence[Path]) -> MatrixReport:
        reports = [MatrixReport.from_json(path.read_text(encoding="ascii")) for path in paths]
        return merge_reports(self.cases, reports, identity=self.identity())


def _is_axis_value(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, AxisValue):
        return False
    return isinstance(value, str) or math.isfinite(value)


def _distinct(cases: Iterable[Case]) -> tuple[Case, ...]:
    cases = tuple(cases)
    repeated = sorted(case_id for case_id, count in Counter(case.id for case in cases).items() if count > 1)
    if not cases or repeated:
        raise ValueError(f"a matrix needs at least one case and distinct IDs; repeated: {', '.join(repeated) or 'none'}")
    return cases


def _in_declared_order(cases: Sequence[Case], results: Iterable[CaseResult]) -> tuple[CaseResult, ...]:
    position = {case.id: index for index, case in enumerate(cases)}
    return tuple(sorted(results, key=lambda result: position.get(result.case.id, len(position))))


def _full_identity(identity: Mapping[str, str]) -> dict[str, str]:
    """Add the digest of this package's code, which also covers uncommitted changes."""
    root = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        digest.update(f"{path.relative_to(root).as_posix()} {hashlib.sha256(path.read_bytes()).hexdigest()}\n".encode())
    return {**identity, "tracecad_sha256": digest.hexdigest()}


def _evaluate_all(cases: Sequence[Case], evaluate: Evaluate, workers: int, timeout_s: float) -> Iterator[CaseResult]:
    """Yield results as they arrive; closing the iterator ends every worker."""
    waiting, busy, idle = deque(cases), [], []
    try:
        while waiting or busy:
            while waiting and len(busy) < workers:
                worker = idle.pop() if idle else _Worker(evaluate, timeout_s)
                worker.assign(waiting.popleft())
                busy.append(worker)
            patience = max(0.0, min(worker.deadline for worker in busy) - time.monotonic())
            readable = connection.wait([worker.link for worker in busy], patience)
            for worker in tuple(busy):
                result = worker.advance(readable=worker.link in readable)
                if result is None:
                    continue
                busy.remove(worker)
                if not worker.ended:
                    idle.append(worker)
                yield result
    finally:
        for worker in (*busy, *idle):
            worker.end()


class _Worker:
    """A process that evaluates one case at a time and ends together with all it started."""

    def __init__(self, evaluate: Evaluate, timeout_s: float):
        context = multiprocessing.get_context("spawn")
        self.link, remote = context.Pipe()
        self.ended = False
        self._timeout_s = timeout_s
        self._scratch = tempfile.TemporaryDirectory(prefix="trace-matrix-", ignore_cleanup_errors=True)
        self._process = context.Process(target=_serve, args=(evaluate, remote, self._scratch.name), daemon=True)
        self._process.start()
        remote.close()

    def assign(self, case: Case) -> None:
        self._case, self._began = case, None
        self.deadline = time.monotonic() + _START_LIMIT_S
        try:
            self.link.send(case)
        except OSError:
            pass  # A dead worker is reported when its link reads as closed.

    def advance(self, *, readable: bool) -> CaseResult | None:
        """Return the result once the case is over, whichever way it ended."""
        if readable:
            return self._read()
        if time.monotonic() < self.deadline:
            return None
        self.end()
        if self._began is None:
            return self._failure("error", f"the worker process did not start within {_START_LIMIT_S:g} s")
        return self._failure("timeout", f"no result within the case limit of {self._timeout_s:g} s")

    def end(self) -> None:
        self.ended = True
        try:
            # The unreaped worker still holds its process ID, so the group cannot be a stranger's.
            os.killpg(self._process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            self._process.kill()  # It has not made its own group yet, or nothing of the group is left.
        self._process.join()
        self.link.close()
        self._scratch.cleanup()

    def _read(self) -> CaseResult | None:
        try:
            message = self.link.recv()
        except (EOFError, OSError):
            connection.wait([self._process.sentinel], _EXIT_GRACE_S)
            self.end()
            return self._failure("error", f"the worker process ended early with {_exit_text(self._process.exitcode)}")
        if message == _STARTED:
            self._began = time.monotonic()
            self.deadline = self._began + self._timeout_s
            return None
        return CaseResult(self._case, *message)

    def _failure(self, status: Status, reason: str) -> CaseResult:
        elapsed = 0.0 if self._began is None else time.monotonic() - self._began
        return CaseResult(self._case, status, {}, (reason,), elapsed, {})


def _exit_text(code: int | None) -> str:
    return signal.Signals(-code).name if code is not None and code < 0 else f"exit code {code}"


def _serve(evaluate: Evaluate, link: connection.Connection, scratch: str) -> None:
    """Evaluate the cases that arrive until the parent ends this process or is gone."""
    os.setsid()
    os.environ["TMPDIR"] = tempfile.tempdir = scratch
    environment = f"{platform.system()} {platform.machine()}, Python {platform.python_version()}"
    while True:
        try:
            case = link.recv()
        except EOFError:
            return
        link.send(_STARTED)
        began = time.monotonic()
        status, metrics, findings, provenance = _judge(evaluate, case)
        link.send((status, metrics, findings, time.monotonic() - began, {"environment": environment, **provenance}))


def _judge(evaluate: Evaluate, case: Case) -> tuple[Status, dict[str, float], tuple[str, ...], dict[str, str]]:
    """Name the outcome of an evaluation; only complete and finite measurements can pass."""
    try:
        metrics, findings, provenance = _checked(evaluate(case))
    except Unavailable as error:
        return "unavailable", {}, (_reason(error),), {}
    except TimeoutError as error:
        return "timeout", {}, (_reason(error),), {}
    except Exception as error:  # noqa: BLE001 - a crashed evaluation is a named case failure
        traceback.print_exc()
        return "error", {}, (f"{type(error).__name__}: {_reason(error)}",), {}
    if not metrics and not findings:
        return "unavailable", {}, ("the evaluation returned no metric",), provenance
    return "fail" if findings else "pass", metrics, findings, provenance


def _checked(outcome: Outcome) -> tuple[dict[str, float], tuple[str, ...], dict[str, str]]:
    metrics, findings, provenance = outcome
    if isinstance(findings, str) or not all(isinstance(text, str) and text for text in findings):
        raise TypeError("findings must be a sequence of texts")
    if not all(isinstance(text, str) for item in provenance.items() for text in item):
        raise TypeError("provenance must map texts to texts")
    metrics = {name: float(value) for name, value in metrics.items()}
    unusable = [name for name, value in metrics.items() if not math.isfinite(value)]
    if unusable:
        raise ValueError(f"not finite: {', '.join(unusable)}")
    return metrics, tuple(findings), dict(provenance)


def _reason(error: Exception) -> str:
    return str(error)[:_REASON_LENGTH] or type(error).__name__
