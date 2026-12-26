"""Run a declared case matrix and accept it only on complete evidence.

A matrix passes when every declared case ran exactly once and passed. Each case
runs in a supervised worker process, so its time limit also ends the solver
which that case started.
"""

import argparse
import hashlib
import inspect
import itertools
import json
import math
import os
import platform
import re
import shutil
import traceback
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import closing
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from numbers import Real
from pathlib import Path
from threading import Lock
from typing import Literal, NamedTuple, get_args
from weakref import WeakKeyDictionary

from pydantic import BaseModel, TypeAdapter

from . import service
from .backends.ngspice import _solver_identity
from .host import MAX_WORKERS, pool_capacity, worker_request
from .supervision import Crew, Ending, supervise

AxisValue = str | int | float
Status = Literal["pass", "fail", "unavailable", "timeout", "error"]
WorstIs = Mapping[str, Literal["min", "max"]]
Expected = Mapping[str, Mapping[str, tuple[str, ...]]]
Outcome = tuple[Mapping[str, float], Sequence[str], Mapping[str, str]]
Evaluate = Callable[["Case"], Outcome]

SCHEMA = "trace-case-matrix/2"
_PACKAGE = Path(__file__).resolve().parents[1]
_ID_TEXT = re.compile(r"[A-Za-z0-9_.+-]+")
_REASON_LENGTH = 500
_CREW_IDENTITIES: WeakKeyDictionary[Crew, dict[str, str]] = WeakKeyDictionary()
_SOLVER_BUILDS: dict[int, tuple[Lock, list]] = {}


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
        _require_finite_numbers(self.metrics)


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
    end of each that is worst. `uniform` lists the provenance that every case
    must record with the same value, and `recorded` what it must record besides.
    `expected` holds, by case ID, the values that only this case's own inputs can
    produce. A shard alone is incomplete and never passes.
    """

    declared: tuple[Case, ...]
    results: tuple[CaseResult, ...]
    worst_is: WorstIs
    identity: Mapping[str, str]
    uniform: tuple[str, ...]
    shard: Shard | None = None
    recorded: tuple[str, ...] = ()
    expected: Expected = field(default_factory=dict)

    def __post_init__(self):
        _distinct(self.declared)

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
        return (*problems, *self._provenance_problems(), *self.mixed_provenance)

    @property
    def mixed_provenance(self) -> tuple[str, ...]:
        """Which provenance differs between cases although it must not."""
        problems = []
        for key in self.uniform:
            values = Counter(result.provenance[key] for result in self._observed() if result.provenance.get(key))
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
        for metric, end in sorted(self.worst_is.items()):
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
        return [f"{case.id}: {metric} was not measured" for metric in sorted(self.worst_is) if metric not in result.metrics]

    def _observed(self) -> list[CaseResult]:
        return [result for result in self.results if result.status in ("pass", "fail")]

    def _provenance_problems(self) -> list[str]:
        problems = []
        for result in self._observed():
            expected = self.expected.get(result.case.id, {})
            for key in dict.fromkeys((*self.uniform, *self.recorded, *sorted(expected))):
                value = result.provenance.get(key)
                if not value:
                    problems.append(f"{result.case.id}: {key} was not recorded")
                elif key in expected and value not in expected[key]:
                    problems.append(f"{result.case.id}: {key} belongs to other inputs")
        return problems


def product_cases(axes: Mapping[str, Sequence[AxisValue]]) -> tuple[Case, ...]:
    """Cross every axis; the last one varies fastest, and each ID spells out its axis values."""
    if not axes or not all(axes.values()):
        raise ValueError("a matrix needs an axis, and every axis needs a value")
    texts = [str(text) for name, values in axes.items() for text in (name, *values)]
    if not all(map(_ID_TEXT.fullmatch, texts)):
        raise ValueError("axis names and values may hold letters, digits and _ . + -")
    points = [dict(zip(axes, values, strict=True)) for values in itertools.product(*axes.values())]
    return _distinct(Case(",".join(f"{name}={value}" for name, value in point.items()), point) for point in points)


def matrix_crew(evaluate: Evaluate, *, workers: int, timeout_s: float) -> Crew:
    """Open a crew of workers that several `run_matrix` calls on `evaluate` can share."""
    _check_execution(workers, timeout_s)
    return Crew(partial(_judge, evaluate), workers, timeout_s)


def run_matrix(cases: Sequence[Case], evaluate: Evaluate, *, workers: int, timeout_s: float,
               worst_is: WorstIs | None = None, identity: Mapping[str, str] | None = None,
               uniform: Sequence[str] = ("solver",), shard: Shard | None = None,
               on_result: Callable[[CaseResult], None] | None = None,
               recorded: Sequence[str] = (), expected: Expected | None = None,
               crew: Crew | None = None) -> MatrixReport:
    """Evaluate the declared cases, or one shard of them, in at most `workers` processes.

    The workers import `evaluate`, so it must be a module-level function or a
    `functools.partial` of one. It returns metrics, findings and provenance. It
    raises `Unavailable` when it cannot observe the case and `TimeoutError` when
    a limit of its own ran out. `timeout_s` bounds each evaluation, without the
    start of its worker. A worker evaluates several cases one after another, so
    `evaluate` must not keep state between them. See `MatrixReport` for the rules
    and `matrix_identity` for what the report identifies.
    """
    _check_execution(workers, timeout_s)
    work = partial(_judge, evaluate)
    if crew is not None and (not _same_call(crew.work, work) or (crew.workers, crew.timeout_s) != (workers, timeout_s)):
        raise ValueError("the crew belongs to another evaluator, worker count or case limit")
    determined = _matrix_identity(evaluate, identity, crew)
    report = MatrixReport(tuple(cases), (), dict(worst_is or {}), determined, tuple(uniform), shard,
                          tuple(recorded), dict(expected or {}))
    if not report.covered:
        raise ValueError(f"shard {shard} of {len(report.declared)} cases is empty")
    results = []
    endings = supervise(work, report.covered, workers, timeout_s) if crew is None else crew.run(report.covered)
    with closing(endings):
        for ending in endings:
            results.append(_result(ending))
            if on_result:
                on_result(results[-1])
    return replace(report, results=_in_declared_order(report.declared, results))


def merge_reports(cases: Sequence[Case], reports: Iterable[MatrixReport], *,
                  worst_is: WorstIs | None = None, identity: Mapping[str, str] | None = None,
                  uniform: Sequence[str] = ("solver",), recorded: Sequence[str] = (),
                  expected: Expected | None = None) -> MatrixReport:
    """Join one report per shard and judge the whole by the rules given here, as `run_matrix` would.

    Refuse reports with other cases or rules, cases outside their shard, or a mixture of runs.
    With the `matrix_identity` of the merging side, also refuse a run of other code or inputs.
    A merge can only tell whether reports fit together, not who wrote them.
    """
    reports = tuple(reports)
    _require_one_report_per_shard(reports)
    rules = MatrixReport(tuple(cases), (), dict(worst_is or {}), dict(reports[0].identity if identity is None else identity),
                         tuple(uniform), None, tuple(recorded), dict(expected or {}))
    for report in reports:
        _refuse_other_rules(report, rules)
        covered = {case.id for case in report.covered}
        strays = [result.case.id for result in report.results if result.case.id not in covered]
        if strays:
            raise MergeRefused(f"shard {report.shard} holds cases outside its part, such as {strays[0]}")
    results = [result for report in reports for result in report.results]
    merged = replace(rules, results=_in_declared_order(rules.declared, results))
    if merged.mixed_provenance:
        raise MergeRefused("; ".join(merged.mixed_provenance))
    return merged


def matrix_identity(evaluate: Evaluate, facts: Mapping[str, str] | None = None) -> dict[str, str]:
    """Identify what decides the results: the given facts, the evaluator, Trace's code and its locked dependencies.

    The digests also cover uncommitted changes. They cannot see what an evaluator outside this
    package reads or imports, so its caller must add that to `facts`. Values bound to the evaluator
    are identified if they or their pydantic models hold only JSON data; others need a fact named `bound`.
    Bound values are the same if their type and their JSON are the same, so an evaluator must not
    change what is bound to it or depend on how it was built.
    """
    stated, call, source = dict(facts or {}), partial(evaluate), _source(evaluate)
    code = hashlib.sha256()
    for path in sorted(_PACKAGE.rglob("*.py")):
        code.update(f"{path.relative_to(_PACKAGE).as_posix()} {_file_sha256(path)}\n".encode())
    lock = _PACKAGE.parent / "uv.lock"
    own = {"evaluator": f"{source.name}:{call.func.__qualname__}", "evaluator_sha256": _file_sha256(source),
           "tracecad_sha256": code.hexdigest(), "lock_sha256": _file_sha256(lock) if lock.exists() else "none"}
    return _joined(stated, own | _bound_identity(call, stated))


def solver_build() -> str:
    """Identify the installed ngspice by its executable, because builds of one version can differ."""
    path = shutil.which("ngspice")
    if path is None:
        raise Unavailable("ngspice is not installed")
    lock, cached = _SOLVER_BUILDS.setdefault(os.getpid(), (Lock(), []))
    with lock:
        identity = _solver_identity(path)
        if not cached or cached[0] != identity:
            digest = _file_sha256(Path(path))
            if _solver_identity(path) != identity:
                raise ValueError("ngspice changed while its executable was being hashed")
            cached[:] = [identity, digest]
        return cached[1]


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
    solver = f"{wave['engine']}-{wave['version']}"
    if solution.compiled.get("private"):
        solver += f" {os.environ['TRACE_NGSPICE_IMAGE']}"
    elif wave["engine"] == "ngspice":
        solver += f" {solver_build()}"
    return metrics, findings, {
        "solver": solver, "compiled_sha256": solution.compiled_sha256,
        "waveform_sha256": solution.waveform_sha256, "samples": str(len(wave["x"])),
    }


@dataclass(frozen=True)
class Gate:
    """A declared matrix that can be run, split into shards and merged from the command line.

    `identity` returns digests of the evaluator's further inputs. An evaluator
    outside this package must have it, even if it returns nothing. `expected`
    returns, for one case and without solving it, the provenance that only this
    case can have, such as the digest of its deck. `MatrixReport` explains the rest.
    """

    title: str
    cases: tuple[Case, ...]
    evaluate: Evaluate
    timeout_s: float
    worst_is: WorstIs = field(default_factory=dict)
    identity: Callable[[], Mapping[str, str]] | None = None
    recorded: tuple[str, ...] = ()
    expected: Callable[[Case], Mapping[str, Sequence[str]]] | None = None

    def __post_init__(self):
        if self.identity is None:
            if not _source(self.evaluate).is_relative_to(_PACKAGE):
                raise ValueError("the evaluator is not part of tracecad, so `identity` must return digests of what it uses")
            object.__setattr__(self, "identity", dict)

    def main(self, arguments: Sequence[str] | None = None) -> int:
        """Return 0 when all covered cases passed, 1 when they did not; refused input exits with 2."""
        parser = self._parser()
        options = parser.parse_args(arguments)
        try:
            report = self._merge(options) if options.merge else self._run(options)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        if options.out:
            options.out.write_text(report.to_json(), encoding="ascii")
        print(f"{self.title}\n{report.summary()}")
        return 1 if report.case_problems else 0

    def _parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(description=f"{self.title}: {len(self.cases)} cases, all of which must pass.")
        parser.add_argument("--workers", type=worker_request, metavar="N|auto",
                            help="cases to solve at the same time (default: auto, as many as this host can run)")
        parser.add_argument("--out", type=Path, metavar="FILE", help="write the JSON report")
        parser.add_argument("--identity", type=_fact, action="append", default=[], metavar="NAME=VALUE",
                            help="state a fact that all parts must share, such as the commit; repeat for more")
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

        # Both callbacks can load numerical libraries with persistent thread pools.
        facts, rules = self._facts(options), self._rules()
        workers = pool_capacity() if options.workers is None else options.workers
        return run_matrix(self.cases, self.evaluate, workers=workers, timeout_s=self.timeout_s,
                          identity=facts, shard=options.shard, on_result=show, **rules)

    def _merge(self, options: argparse.Namespace) -> MatrixReport:
        reports = [MatrixReport.from_json(path.read_text(encoding="ascii")) for path in options.merge]
        return merge_reports(self.cases, reports, identity=matrix_identity(self.evaluate, self._facts(options)), **self._rules())

    def _facts(self, options: argparse.Namespace) -> dict[str, str]:
        return _joined(dict(options.identity), self.identity())

    def _rules(self) -> dict:
        expected = {case.id: {key: tuple(values) for key, values in self.expected(case).items()}
                    for case in self.cases} if self.expected else {}
        return {"worst_is": self.worst_is, "recorded": self.recorded, "expected": expected}


def _fact(text: str) -> tuple[str, str]:
    name, separator, value = text.partition("=")
    if not (name and separator and value):
        raise ValueError(f"expected NAME=VALUE, not {text!r}")
    return name, value


def _check_execution(workers: int, timeout_s: float) -> None:
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ValueError(f"workers must be a whole number from 1 to {MAX_WORKERS}")
    if type(timeout_s) is bool or not (math.isfinite(timeout_s) and timeout_s > 0):
        raise ValueError("the case limit must be a positive time")


def _same_call(first: object, second: object) -> bool:
    if first == second:
        return True
    if isinstance(first, partial) and isinstance(second, partial):
        return (first.func == second.func and len(first.args) == len(second.args)
                and all(map(_same_call, first.args, second.args)) and first.keywords == second.keywords)
    return False


def _matrix_identity(evaluate: Evaluate, facts: Mapping[str, str] | None, crew: Crew | None) -> dict[str, str]:
    if crew is None or facts is not None:
        return matrix_identity(evaluate, facts)
    if crew not in _CREW_IDENTITIES:
        _CREW_IDENTITIES[crew] = matrix_identity(evaluate)
    return dict(_CREW_IDENTITIES[crew])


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


def _require_one_report_per_shard(reports: Sequence[MatrixReport]) -> None:
    if not reports:
        raise MergeRefused("there is nothing to merge")
    shards = [report.shard for report in reports]
    if None in shards:
        if len(shards) > 1:
            raise MergeRefused("a report on the whole matrix cannot be merged with others")
        return
    if len({shard.count for shard in shards}) > 1:
        raise MergeRefused(f"the shards split the matrix differently: {', '.join(map(str, shards))}")
    for shard, count in Counter(shards).items():
        if count > 1:
            raise MergeRefused(f"shard {shard} was reported {count} times")


def _refuse_other_rules(report: MatrixReport, rules: MatrixReport) -> None:
    for name, text in (("declared", "declared cases"), ("worst_is", "worst-case metrics"), ("uniform", "uniform provenance"),
                       ("recorded", "recorded provenance"), ("expected", "expected provenance")):
        if getattr(report, name) != getattr(rules, name):
            raise MergeRefused(f"a report follows other rules: its {text} differ")
    for key in sorted(rules.identity.keys() | report.identity.keys()):
        if rules.identity.get(key) != report.identity.get(key):
            raise MergeRefused(f"{key} differs: {rules.identity.get(key)} and {report.identity.get(key)}")


def _source(evaluate: Evaluate) -> Path:
    """Find the file that defines the function behind an evaluator."""
    function = partial(evaluate).func
    if not inspect.isfunction(function) or function.__closure__:
        raise ValueError(f"{evaluate!r} is neither a plain function nor a functools.partial of one")
    return Path(inspect.getsourcefile(function)).resolve(strict=True)


def _bound_identity(call: partial, stated: Mapping[str, str]) -> dict[str, str]:
    try:  # Nothing is sorted, because an evaluator can see the order of a mapping and of its keyword arguments.
        texts = [*map(_spelled, call.args), *(f"{name}={_spelled(value)}" for name, value in call.keywords.items())]
    except (TypeError, ValueError) as error:
        if "bound" in stated:
            return {}
        raise ValueError(f"state a fact `bound` that identifies what is bound to {call.func.__qualname__}: {error}") from error
    return {"bound_sha256": hashlib.sha256("\n".join(texts).encode()).hexdigest()}


def _spelled(value: object) -> str:
    """Write a bound value as text that no different value shares, or refuse it."""
    data = value.model_dump() if isinstance(value, BaseModel) else value
    text = json.dumps(data, allow_nan=False)
    if not _is_json(data) or (data is not value and type(value).model_validate_json(text) != value):
        raise TypeError(f"JSON does not hold all of {value!r:.80}")
    return f"{type(value).__module__}.{type(value).__qualname__} {text}"


def _is_json(value: object) -> bool:
    """Tell whether a value consists of exactly the types that JSON has, without subclasses."""
    if type(value) is dict:
        return all(type(key) is str for key in value) and all(map(_is_json, value.values()))
    return all(map(_is_json, value)) if type(value) is list else type(value) in (str, int, float, bool, type(None))


def _joined(stated: Mapping[str, str], determined: Mapping[str, str]) -> dict[str, str]:
    if clash := sorted(stated.keys() & determined.keys()):
        raise ValueError(f"{', '.join(clash)} is determined here and cannot be stated")
    return {**stated, **determined}


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _result(ending: Ending) -> CaseResult:
    if ending.failure:
        return CaseResult(ending.item, ending.failure, {}, (ending.reason,), ending.elapsed_s, {})
    status, metrics, findings, provenance = ending.reply
    return CaseResult(ending.item, status, metrics, findings, ending.elapsed_s, provenance)


def _judge(evaluate: Evaluate, case: Case) -> tuple[Status, dict[str, float], tuple[str, ...], dict[str, str]]:
    """Name the outcome of an evaluation; only complete and finite measurements can pass."""
    environment = f"{platform.system()} {platform.machine()}, Python {platform.python_version()}"
    try:
        metrics, findings, provenance = _checked(evaluate(case))
    except Unavailable as error:
        return "unavailable", {}, (_reason(error),), {"environment": environment}
    except TimeoutError as error:
        return "timeout", {}, (_reason(error),), {"environment": environment}
    except Exception as error:  # noqa: BLE001 - a crashed evaluation is a named case failure
        traceback.print_exc()
        return "error", {}, (f"{type(error).__name__}: {_reason(error)}",), {"environment": environment}
    provenance = {"environment": environment, **provenance}
    if not metrics and not findings:
        return "unavailable", {}, ("the evaluation returned no metric",), provenance
    return "fail" if findings else "pass", metrics, findings, provenance


def _checked(outcome: Outcome) -> tuple[dict[str, float], tuple[str, ...], dict[str, str]]:
    metrics, findings, provenance = outcome
    if isinstance(findings, str) or not all(isinstance(text, str) and text for text in findings):
        raise TypeError("findings must be a sequence of texts")
    if not all(isinstance(text, str) for item in provenance.items() for text in item):
        raise TypeError("provenance must map texts to texts")
    _require_finite_numbers(metrics)
    return {name: float(value) for name, value in metrics.items()}, tuple(findings), dict(provenance)


def _require_finite_numbers(metrics: Mapping[str, float]) -> None:
    for name, value in metrics.items():
        if isinstance(value, bool) or not isinstance(value, Real):
            raise TypeError(f"{name} is not a number")
        if not math.isfinite(value):
            raise ValueError(f"{name} is not finite")


def _reason(error: Exception) -> str:
    return str(error)[:_REASON_LENGTH] or type(error).__name__
