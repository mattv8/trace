"""Decide what the runs of a study have shown. Nothing else may call a study passed."""

import sys
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from reprlib import repr as shortened
from typing import Literal, get_args

from ..matrix import CaseResult, MatrixReport
from .space import Position, Vector

Bound = Literal["minimum", "maximum"]
_CIRCUIT = "compiled_sha256"
_LARGEST = 1e300  # Differences and sums of such numbers, which a report is made of, still fit into a float.
_FIRST_ROUNDED = 2.0 ** 53  # From here on a float can stand for a whole number next to it.
MOST_SHARING = 4  # Of the cases that share the worst margin exactly, so many are explained and solved again.


def is_exact(value: object) -> bool:
    """Whether this is a finite number that a float holds without rounding."""
    return (isinstance(value, int | float) and not isinstance(value, bool)
            and -sys.float_info.max <= value <= sys.float_info.max and float(value) == value)


@dataclass(frozen=True)
class Objective:
    """One bound of an assertion; its margin is negative where the bound is broken."""

    assertion: str
    bound: Bound
    limit: float
    unit: str = ""

    def __post_init__(self):
        if not isinstance(self.assertion, str) or not self.assertion or ":" in self.assertion:
            raise ValueError(f"an assertion needs a name without a colon, not {self.assertion!r}")
        if self.bound not in get_args(Bound):
            raise ValueError(f"{self.assertion}: a bound is a minimum or a maximum, not {self.bound!r}")
        if not is_exact(self.limit):
            raise ValueError(f"{self.id}: a limit is a finite number that a float holds exactly, not {shortened(self.limit)}")
        if not isinstance(self.unit, str):
            raise TypeError(f"{self.id}: a unit is a text, not {self.unit!r}")
        object.__setattr__(self, "limit", float(self.limit))

    @property
    def id(self) -> str:
        return f"{self.assertion}.{self.bound}"

    def margin(self, metrics: Mapping[str, float]) -> float | None:
        """None if there is no value, or if it is so large that nothing can be concluded from it."""
        if self.assertion not in metrics:
            return None
        value = metrics[self.assertion]
        margin = value - self.limit if self.bound == "minimum" else self.limit - value
        is_known = max(abs(value), abs(margin)) <= _LARGEST and (margin != 0 or abs(value) < _FIRST_ROUNDED)
        return margin if is_known else None


@dataclass(frozen=True)
class Record:
    """One evaluated vector of inputs, with the values derived from it. Sampled vectors have no position on the axes."""

    id: str
    stage: str
    position: Position | None
    vector: Vector
    derived: Vector
    result: CaseResult

    @property
    def observed(self) -> bool:
        return self.result.status in ("pass", "fail")


@dataclass(frozen=True)
class Evidence:
    """Everything that a verdict rests on.

    `refined` holds the runs with finer solver settings by the case that they repeat, or is None for a
    problem that has none. `methods` counts the cases of each declared method besides the nominal one.
    """

    objectives: tuple[Objective, ...]
    unbounded: tuple[str, ...]
    records: tuple[Record, ...]
    refined: Mapping[str, Record] | None
    methods: Mapping[str, int]

    @property
    def runs(self) -> tuple[Record, ...]:
        return (*self.records, *(self.refined or {}).values())


@dataclass(frozen=True)
class Verdict:
    """What broke and what was not shown. Either keeps a study from passing."""

    failures: tuple[str, ...]
    gaps: tuple[str, ...]

    @property
    def status(self) -> Literal["pass", "fail", "incomplete"]:
        if self.failures:
            return "fail"
        return "incomplete" if self.gaps else "pass"


def sharing_the_worst[Case](margins: Mapping[Case, float], vector: Callable[[Case], Vector]) -> list[Case]:
    """All cases that have exactly the lowest margin, in the order of their inputs by name.

    Clipped margins, counted results and inputs without an effect make cases equal. Then neither the time at which a
    case ran nor the method that ran it may decide which of them counts as the worst.
    """
    lowest = min(margins.values(), default=None)
    return sorted((case for case, margin in margins.items() if margin == lowest), key=lambda case: sorted(vector(case).items()))


def judge(evidence: Evidence) -> Verdict:
    """Name every bound and case that failed and everything that a pass would need besides.

    A pass means that a case matrix of all runs passes, that no margin is as small as its numerical
    change, that every method ran cases of its own and that every assertion has a bound. Of cases that
    share the worst margin exactly, the first few have to be solved again.
    """
    objections = [(run, finding) for run in evidence.runs for finding in run.result.findings if run.observed]
    failures = [*_broken_bounds(evidence),
                *(f"{run.id}: {finding}" for run, finding in objections if not _is_explained(finding, run, evidence))]
    gaps = [*_matrix_gaps(evidence),
            *(f"{run.id}: {finding}" for run, finding in objections if _concerns(finding) in _unmeasured(run, evidence)),
            *_unmeasured_without_a_finding(evidence),
            *_oversized(evidence),
            *_numerical_gaps(evidence),
            *(["no assertion has a bound"] if not evidence.objectives else []),
            *(["no method ran a case"] if not evidence.methods else []),
            *(f"{method}: the orderings left it no case to run" for method, cases in evidence.methods.items() if not cases),
            *(f"{assertion}: no acceptance bounds" for assertion in evidence.unbounded)]
    return Verdict(tuple(dict.fromkeys(failures)), tuple(dict.fromkeys(gaps)))


def numerical_change(evidence: Evidence, objective: Objective) -> float | None:
    """The largest change of a margin of this bound between the normal and the finer solver settings.

    It stands for the error of all its margins, because only the worst cases are solved again. It is None if
    no case has a margin in both runs, or if nothing shows that their settings differ.
    """
    normal, margins = {run.id: run for run in evidence.records}, usable_margins(evidence.records, objective)
    return max((abs(margin - margins[case]) for case, finer in (evidence.refined or {}).items() if case in margins
                for margin in usable_margins((finer,), objective).values() if _why_not_finer(normal[case], finer) is None), default=None)


def _why_not_finer(normal: Record, finer: Record) -> str | None:
    """Why the run that repeats a case shows nothing about the solver, although it has a result."""
    circuits = [run.result.provenance.get(_CIRCUIT) for run in (normal, finer)]
    if not all(circuits):
        return f"without a digest of both circuits nothing shows that its solver settings are finer than those of {normal.id}"
    if len(set(circuits)) == 1:
        return f"its circuit and solver settings are those of {normal.id}, so it shows nothing about the solver"
    return None


def usable_margins(runs: Iterable[Record], objective: Objective) -> dict[str, float]:
    """The margin of every run that shows one, by the name of the run."""
    return {run.id: margin for run in runs
            if run.observed and (margin := objective.margin(run.result.metrics)) is not None}


def _worst(runs: tuple[Record, ...], margins: Mapping[str, float]) -> list[str]:
    vectors = {run.id: run.vector for run in runs}
    return sharing_the_worst(margins, vectors.__getitem__)


def _broken_bounds(evidence: Evidence) -> Iterator[str]:
    for objective in evidence.objectives:
        broken = {run: margin for run, margin in usable_margins(evidence.runs, objective).items() if margin < 0}
        if broken:
            worst = _worst(evidence.runs, broken)[0]
            others = f" and in {len(broken) - 1} more runs" if len(broken) > 1 else ""
            yield f"{objective.id}: broken by {-broken[worst]:.4g} {objective.unit} in {worst}{others}"


def _concerns(finding: str) -> str | None:
    """The name before the first colon of a finding, as in `rail: measurement unavailable`."""
    name, colon, _ = finding.partition(":")
    return name if colon else None


def _unmeasured(run: Record, evidence: Evidence) -> set[str]:
    return {objective.assertion for objective in evidence.objectives} - run.result.metrics.keys()


def _is_explained(finding: str, run: Record, evidence: Evidence) -> bool:
    """Whether the study accounts for what an evaluator objects to by a broken bound or as missing evidence."""
    name = _concerns(finding)
    return name in evidence.unbounded or name in _unmeasured(run, evidence) or any(
        objective.assertion == name and (objective.margin(run.result.metrics) or 0) < 0 for objective in evidence.objectives)


def _matrix_gaps(evidence: Evidence) -> list[str]:
    """Why a case matrix of all runs would not pass, without the cases that failed: those are judged by their findings."""
    results = tuple(run.result for run in evidence.runs)
    matrix = MatrixReport(tuple(result.case for result in results), results,
                          {objective.assertion: "min" for objective in evidence.objectives}, {}, ("solver",))
    failed = tuple(f"{result.case.id}: fail: " for result in results if result.status == "fail")
    return [problem for problem in matrix.case_problems if not problem.startswith(failed)]


def _unmeasured_without_a_finding(evidence: Evidence) -> Iterator[str]:
    """The metrics that a failed case lacks without a word. The case matrix looks at passed cases only."""
    for run in evidence.runs:
        if run.result.status == "fail":
            for assertion in sorted(_unmeasured(run, evidence) - set(map(_concerns, run.result.findings))):
                yield f"{run.id}: {assertion} was not measured"


def _oversized(evidence: Evidence) -> Iterator[str]:
    for objective in evidence.objectives:
        for run in evidence.runs:
            if run.observed and objective.assertion in run.result.metrics and objective.margin(run.result.metrics) is None:
                yield (f"{run.id}: {objective.id} has no usable margin, because {run.result.metrics[objective.assertion]:.4g} "
                       f"against {objective.limit:.4g} {objective.unit} is too large to compare")


def _numerical_gaps(evidence: Evidence) -> Iterator[str]:
    """Which margins are not known to be larger than the error of the solver, whichever run they come from."""
    if evidence.refined is None:
        return
    normal = {run.id: run for run in evidence.records}
    for case, finer in evidence.refined.items():
        if finer.observed and (reason := _why_not_finer(normal[case], finer)):
            yield f"{finer.id}: {reason}"
    for objective in evidence.objectives:
        margins = usable_margins(evidence.records, objective)
        if not margins:
            continue  # Each case without this metric is named already.
        missing = [worst for worst in _worst(evidence.records, margins)[:MOST_SHARING] if worst not in evidence.refined]
        yield from (f"{objective.id}: its worst case {worst} was not solved again with finer solver settings" for worst in missing)
        if missing:
            continue
        change = numerical_change(evidence, objective)
        lowest = min(usable_margins(evidence.runs, objective).values())
        if change is not None and 0 <= lowest <= change:
            yield (f"{objective.id}: not resolved, because finer solver settings change a margin by {change:.3g} "
                   f"{objective.unit} and the smallest margin is {lowest:.3g} {objective.unit}")
