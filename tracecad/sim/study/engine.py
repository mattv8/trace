"""Run the methods of a study on any problem that can evaluate one vector of inputs."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from statistics import fmean

from ..matrix import Case, CaseResult, Outcome, run_matrix
from ..study_contracts import Plan, Sampling, Search
from . import designs
from .report import (
    Combination,
    Effect,
    Finding,
    Objective,
    Record,
    SampleSummary,
    SearchSummary,
    Sensitivity,
    StudyReport,
    Worst,
)
from .search import Descent, starting_points
from .space import Position, Space, Vector
from .statistics import fraction, moments

REFINEMENT = "solver.refinement"
_REFINED_BY = 4
_EXPLORATION_SHARE = 4
_NEGLIGIBLE_CHANGE = 1e-3
_LIMITATION = ("A worst case found by runs is a bound from below on how bad the circuit can get inside the declared "
               "ranges. It is not a proof, and nothing outside the ranges or the models was examined.")


@dataclass(frozen=True)
class Problem:
    """Uncertain inputs, the bounds they may break and a function that evaluates one vector.

    `evaluate` follows the case-matrix rules: worker processes import it. Its case axes hold the
    parameter values. With `refinable` they may also hold the REFINEMENT divisor for solver steps.
    """

    name: str
    plan: Plan
    objectives: tuple[Objective, ...]
    evaluate: Callable[[Case], Outcome]
    identity: Mapping[str, str] = field(default_factory=dict)
    refinable: bool = False


@dataclass(frozen=True)
class Execution:
    """How many cases run at once, how long one may take and who hears about each result."""

    workers: int = 1
    timeout_s: float = 60.0
    on_result: Callable[[Record], None] | None = None


def run_study(problem: Problem, execution: Execution | None = None) -> StudyReport:
    """Run every declared method and report the worst margins with the cases that show them."""
    if not problem.objectives:
        raise ValueError("a study needs an assertion with a bound")
    return _Exploration(problem, execution or Execution()).run()


class _Exploration:
    def __init__(self, problem: Problem, execution: Execution):
        self._problem, self._execution, self._plan = problem, execution, problem.plan
        self._space = Space(problem.plan)
        self._records: dict[tuple, Record] = {}
        self._refined: dict[str, Record] = {}
        self._corners: list[Position] = []

    def run(self) -> StudyReport:
        plan = self._plan
        self._run_positions("nominal", [self._space.nominal])
        if plan.one_at_a_time:
            self._run_positions("one-at-a-time", self._admitted(
                designs.one_at_a_time(self._space.axes, plan.one_at_a_time.levels_per_side)))
        combination = self._combine() if plan.extremes else None
        sampling = self._sample(plan.sampling) if plan.sampling else None
        search = self._search(plan.search) if plan.search else None
        self._attribute()
        if self._problem.refinable:
            self._refine()
        records = (*self._records.values(), *self._refined.values())
        return StudyReport(
            name=self._problem.name, study=plan.model_dump(exclude_none=True), identity=self._identity(records),
            axes=tuple(axis.id for axis in self._space.axes), records=records,
            findings=tuple(self._finding(objective) for objective in self._problem.objectives),
            combination=combination, sampling=sampling, search=search,
            problems=self._problems(records), limitations=self._limitations())

    # Evaluation

    def _run_positions(self, stage: str, positions: Iterable[Position]) -> int:
        return self._run_vectors(stage, [(self._space.vector(position), position) for position in positions])

    def _run_vectors(self, stage: str, vectors: Iterable[tuple[Vector, Position | None]]) -> int:
        """Evaluate the vectors that no earlier stage has run; return how many those were."""
        fresh = {tuple(vector.values()): (vector, position) for vector, position in vectors
                 if tuple(vector.values()) not in self._records}
        first = 1 + sum(record.stage == stage for record in self._records.values())
        cases = {key: Case(f"{stage}-{number:04d}", vector)
                 for number, (key, (vector, _)) in enumerate(fresh.items(), first)}
        for key, result in zip(cases, self._evaluate(list(cases.values()), stage), strict=True):
            vector, position = fresh[key]
            self._records[key] = Record(result.case.id, stage, position, vector, result)
        return len(cases)

    def _evaluate(self, cases: Sequence[Case], stage: str) -> tuple[CaseResult, ...]:
        if not cases:
            return ()
        listen = self._execution.on_result
        return run_matrix(
            cases, self._problem.evaluate, workers=self._execution.workers, timeout_s=self._execution.timeout_s,
            on_result=listen and (lambda result: listen(Record(result.case.id, stage, None, dict(result.case.axes), result))),
        ).results

    def _admitted(self, positions: Iterable[Position]) -> list[Position]:
        return [admitted for position in positions for admitted in self._space.admit(position)]

    # Methods

    def _combine(self) -> Combination:
        axes, budget = self._space.axes, self._plan.extremes.max_runs
        complete = 2 ** len(axes) <= budget
        if not complete and designs.screening_runs(len(axes)) > budget:
            raise ValueError(f"screening {len(axes)} axes takes {designs.screening_runs(len(axes))} runs")
        corners = self._corners = designs.vertices(axes) if complete else designs.screening(axes)
        self._run_positions("extremes", self._admitted(corners))
        moved = sum(self._space.admit(corner) != [corner] for corner in corners)
        if complete:
            statement = f"All {len(corners)} combinations of the bounds were run."
        else:
            self._run_positions("extremes", self._admitted(map(self._predicted_corner, self._problem.objectives)))
            statement = (f"A two-level Plackett-Burman design of {len(corners) // 2} runs and its mirror image replaced "
                         f"{2 ** len(axes)} combinations. Main effects are clear of two-axis interactions, which are "
                         "confounded with each other. The corner that the main effects predict was run for each bound.")
        if moved:
            statement += f" Orderings moved {moved} combinations to the nearest admissible inputs."
        return Combination("vertices" if complete else "screening", len(corners), moved, statement)

    def _predicted_corner(self, objective: Objective) -> Position:
        changes = {effect.axis: effect.change for effect in self._main_effects(objective)}
        return tuple(axis.high if changes.get(axis.id, 0.0) < 0 else axis.low for axis in self._space.axes)

    def _main_effects(self, objective: Objective) -> tuple[Effect, ...]:
        """The mean change of a margin from the low to the high end of each axis, largest first."""
        margins = self._margins(objective)
        effects = []
        for index, axis in enumerate(self._space.axes):
            low, high = ([margins[corner] for corner in self._corners if corner[index] == end and corner in margins]
                         for end in (axis.low, axis.high))
            if low and high:
                effects.append(Effect(axis.id, fmean(high) - fmean(low)))
        return tuple(sorted(effects, key=lambda effect: -abs(effect.change)))

    def _sample(self, sampling: Sampling) -> SampleSummary:
        axes, space = self._space.axes, self._space
        points = designs.SAMPLERS[sampling.kind](axes, sampling.samples, sampling.seed)
        missing = space.undistributed
        if missing:
            positions = [designs.spread(axes, point) for point in points]
            drawn = [(space.vector(position), position) for position in positions]
        else:
            drawn = [(space.vector_at_shares(point), None) for point in points]
        admitted = [item for item in drawn if not space.violated(space.values(item[0]))]
        self._run_vectors("sampling", admitted)
        shared = {"kind": sampling.kind, "samples": len(admitted), "rejected": len(drawn) - len(admitted),
                  "seed": sampling.seed}
        if missing:
            return SampleSummary(
                **shared, interpretation="coverage", failing=None, failing_by_assertion={}, metrics={},
                statement=f"{len(admitted)} samples cover the ranges. They give no probability or yield, because "
                          f"{len(missing)} parameters declare no distribution: {', '.join(missing)}.")
        return self._estimate(shared, [self._records[tuple(vector.values())] for vector, _ in admitted])

    def _estimate(self, shared: dict, samples: Sequence[Record]) -> SampleSummary:
        objectives, assertions = self._problem.objectives, dict.fromkeys(item.assertion for item in self._problem.objectives)
        if len(samples) < 2 or any(name not in record.result.metrics for record in samples for name in assertions):
            return SampleSummary(**shared, interpretation="coverage", failing=None, failing_by_assertion={}, metrics={},
                                 statement="Some samples were not observed, so no probability is estimated.")
        broken = [{objective.assertion for objective in objectives if objective.margin(record.result.metrics) < 0}
                  for record in samples]
        failing = fraction(sum(map(bool, broken)), len(broken))
        interval = "exact" if shared["kind"] == "monte_carlo" else "approximate for a Latin hypercube"
        return SampleSummary(
            **shared, interpretation="probability", failing=failing,
            failing_by_assertion={name: fraction(sum(name in names for names in broken), len(broken)) for name in assertions},
            metrics={name: moments([record.result.metrics[name] for record in samples]) for name in assertions},
            statement=f"Under the declared distributions {failing.estimate:.3g} of all circuits break a bound. The "
                      f"{failing.confidence:.0%} interval, {failing.low:.3g} to {failing.high:.3g}, is {interval}.")

    def _search(self, search: Search) -> SearchSummary:
        explored = self._explore(search)
        queues = {objective: self._starts(objective, search.starts) for objective in self._problem.objectives
                  if self._resolution(objective) > 0}
        descents = sum(map(len, queues.values()))
        spent, converged = self._descend(queues, search, search.max_runs - explored)
        statement = (f"The search spent {explored + spent} of {search.max_runs} runs; {converged} of {descents} descents "
                     f"reached a local minimum at steps of {search.finest_step:g}. A worse point may still exist.")
        return SearchSummary(explored + spent, search.max_runs, descents, converged, statement)

    def _explore(self, search: Search) -> int:
        """Look inside the box first, unless the study has already sampled it."""
        if any(record.stage == "sampling" and record.position for record in self._records.values()):
            return 0
        axes, count = self._space.axes, max(2, search.max_runs // _EXPLORATION_SHARE)
        points = (designs.spread(axes, point) for point in designs.latin_hypercube(axes, count, search.seed))
        return self._run_positions("search", self._admitted(points)[:count])

    def _descend(self, queues: dict[Objective, list[Position]], search: Search, budget: int) -> tuple[int, int]:
        """Descend from the starts of every bound, one at a time each; return the runs spent and the descents converged."""
        spent = converged = 0
        active: dict[Objective, Descent] = {}
        while True:
            for objective, starts in queues.items():
                if objective not in active and starts:
                    start = starts.pop(0)
                    active[objective] = Descent(self._space, start, self._margins(objective)[start],
                                                finest_step=search.finest_step, resolution=self._resolution(objective))
            wanted = dict.fromkeys(position for descent in active.values() for position in descent.wanted)
            fresh = [position for position in wanted if tuple(self._space.vector(position).values()) not in self._records]
            if not active or len(fresh) > budget - spent:
                return spent, converged
            spent += self._run_positions("search", fresh)
            for objective, descent in list(active.items()):
                margins = self._margins(objective)
                descent.learn({position: margins[position] for position in descent.wanted if position in margins})
                if descent.converged:
                    del active[objective]
                    converged += 1

    def _starts(self, objective: Objective, count: int) -> list[Position]:
        """The worst separate points so far, the last of them from inside the box."""
        margins = self._margins(objective)
        inside = {position: margin for position, margin in margins.items()
                  if any(axis.low < coordinate < axis.high and coordinate
                         for axis, coordinate in zip(self._space.axes, position, strict=True))}
        worst = starting_points(margins, count)
        if count > 1 and inside and not set(worst) & set(inside):
            worst[count - 1:] = starting_points(inside, 1)
        return worst

    def _resolution(self, objective: Objective) -> float:
        """Changes below this share of the observed spread count as no change; zero means nothing changes it."""
        margins = self._margins(objective).values()
        return _NEGLIGIBLE_CHANGE * (max(margins) - min(margins)) if margins else 0.0

    def _attribute(self) -> None:
        """Put one input at a time back to nominal in each worst case, and try both bounds of inner values."""
        for objective in self._problem.objectives:
            examined = None
            while (worst := self._worst(objective)) is not None and worst.position is not None and worst is not examined:
                examined = worst
                self._run_positions("attribution", self._admitted(self._alternatives(worst.position)))

    def _alternatives(self, position: Position) -> list[Position]:
        found = []
        for index, axis in enumerate(self._space.axes):
            inner = axis.low < position[index] < axis.high
            ends = {0.0, axis.low, axis.high} if inner else {0.0}
            found += [_with(position, index, end) for end in sorted(ends - {position[index]})]
        return found

    def _refine(self) -> None:
        """Solve each worst case again with finer steps, to separate the circuit from its numerics."""
        worst = {record.id: record for objective in self._problem.objectives if (record := self._worst(objective))}
        cases = [Case(f"refinement-{case}", {**record.vector, REFINEMENT: _REFINED_BY}) for case, record in worst.items()]
        for (case, record), result in zip(worst.items(), self._evaluate(cases, "refinement"), strict=True):
            self._refined[case] = Record(result.case.id, "refinement", record.position, record.vector, result)

    # Findings

    def _margins(self, objective: Objective) -> dict[Position, float]:
        """The observed margins of every record that lies on the axes."""
        return {record.position: margin for record in self._records.values()
                if record.position is not None and record.observed
                and (margin := objective.margin(record.result.metrics)) is not None}

    def _ranked(self, objective: Objective) -> list[tuple[float, Record]]:
        """All observed margins in run order."""
        return [(margin, record) for record in self._records.values()
                if record.observed and (margin := objective.margin(record.result.metrics)) is not None]

    def _worst(self, objective: Objective) -> Record | None:
        return min(self._ranked(objective), key=lambda item: item[0], default=(0.0, None))[1]

    def _finding(self, objective: Objective) -> Finding:
        ranked = self._ranked(objective)
        by_stage: dict[str, Worst] = {}
        improvements: list[tuple[int, float]] = []
        for number, (margin, record) in enumerate(ranked, 1):
            if record.stage not in by_stage or margin < by_stage[record.stage].margin:
                by_stage[record.stage] = Worst(record.id, record.result.metrics[objective.assertion], margin)
            if not improvements or margin < improvements[-1][1]:
                improvements.append((number, margin))
        worst = min(by_stage.values(), key=lambda item: item.margin, default=None)
        nominal = by_stage.pop("nominal", None)
        refined = self._refined.get(worst.case) if worst else None
        return Finding(
            objective, nominal.margin if nominal else None, worst, by_stage, self._sensitivities(objective),
            self._main_effects(objective), self._restored(objective), self._interior(objective),
            tuple(improvements), objective.margin(refined.result.metrics) if refined and refined.observed else None)

    def _sensitivities(self, objective: Objective) -> tuple[Sensitivity, ...]:
        """Each axis moved alone, ranked by how far it swings the margin."""
        margins, found = self._margins(objective), []
        for index, axis in enumerate(self._space.axes):
            levels = sorted((position[index], margin) for position, margin in margins.items()
                            if not any(value for other, value in enumerate(position) if other != index))
            if len(levels) < 2:
                continue
            values = [margin for _, margin in levels]
            steps = [later - earlier for earlier, later in pairwise(values)]
            tolerance = self._resolution(objective)
            monotone = all(step >= -tolerance for step in steps) or all(step <= tolerance for step in steps)
            found.append(Sensitivity(axis.id, max(values) - min(values), monotone, tuple(levels)))
        return tuple(sorted(found, key=lambda item: -item.swing))

    def _restored(self, objective: Objective) -> tuple[Effect, ...]:
        """How much margin each axis alone gives back when it returns to nominal in the worst case."""
        worst, margins = self._worst(objective), self._margins(objective)
        if worst is None or worst.position is None:
            return ()
        lowest = margins[worst.position]
        effects = [Effect(axis.id, margins[restored] - lowest) for index, axis in enumerate(self._space.axes)
                   if worst.position[index] and (restored := _with(worst.position, index, 0.0)) in margins]
        return tuple(sorted(effects, key=lambda effect: -effect.change))

    def _interior(self, objective: Objective) -> tuple[str, ...]:
        """The axes whose worst value lies between the bounds: both bounds give a better margin."""
        worst, margins = self._worst(objective), self._margins(objective)
        if worst is None or worst.position is None:
            return ()
        threshold = margins[worst.position] + self._resolution(objective)

        def better(index: int, end: float) -> bool:
            return margins.get(_with(worst.position, index, end), threshold) > threshold

        return tuple(axis.id for index, axis in enumerate(self._space.axes)
                     if axis.low < worst.position[index] < axis.high
                     and better(index, axis.low) and better(index, axis.high))

    # Evidence

    def _problems(self, records: Sequence[Record]) -> tuple[str, ...]:
        """Every case or bound without evidence. A failed refinement only limits confidence."""
        problems = [f"{record.id}: {record.result.status}: {'; '.join(record.result.findings)}"
                    for record in self._records.values() if not record.observed]
        problems += [f"{record.id}: {objective.assertion} was not measured"
                     for record in self._records.values() if record.observed
                     for objective in self._problem.objectives if objective.margin(record.result.metrics) is None]
        solvers = {record.result.provenance.get("solver", "unknown") for record in records if record.observed}
        if len(solvers) > 1:
            problems.append(f"the solver differs between cases: {', '.join(sorted(solvers))}")
        return tuple(dict.fromkeys(problems))

    def _identity(self, records: Sequence[Record]) -> dict[str, str]:
        provenance = next((record.result.provenance for record in records if record.observed), {})
        return {**self._problem.identity, **{key: provenance[key] for key in ("solver", "environment") if key in provenance}}

    def _limitations(self) -> tuple[str, ...]:
        unverified = [f"{record.id} could not run, so the numerical error of that worst case is unknown: "
                      f"{'; '.join(record.result.findings)}" for record in self._refined.values() if not record.observed]
        return (_LIMITATION, *unverified)


def _with(position: Position, index: int, coordinate: float) -> Position:
    return (*position[:index], coordinate, *position[index + 1:])
