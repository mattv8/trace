"""Run the methods of a study on any problem that can evaluate one vector of inputs."""

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import count, pairwise
from math import inf
from statistics import fmean

from ..matrix import Case, CaseResult, Outcome, run_matrix
from ..study_contracts import Plan, Search
from . import planned
from .report import (
    Design,
    Effect,
    Ending,
    Finding,
    Refined,
    SampleSummary,
    Screening,
    SearchSummary,
    Sensitivity,
    StudyReport,
    Worst,
    limitations,
)
from .search import Descent, starting_points
from .space import Position, Space, Vector, replaced
from .statistics import Fraction, fraction, moments
from .verdict import Evidence, Objective, Record, judge, numerical_change

REFINEMENT = "solver.refinement"
REFINED_BY = 4
REFINED_STAGE = "refinement"
OBSERVED = ("solver", "environment")  # What the engine adds to the identity of a problem.
_MOST_DRAWS = 1000  # In a row without a new allowed point, before a search gives up.
_FLAT_SHARE = 1e-6  # Margins that differ by less, relative to the largest of them, count as equal.
_RESOLVED_SHARE = 1e-3  # The search ignores smaller improvements.
_SIGNIFICANT_SHARE = 1e-2  # Statements about the shape of a margin leave room for numerical noise.
_EXPLAINED_CASES = 2


@dataclass(frozen=True)
class Problem:
    """Uncertain inputs, the bounds they may break and a function that evaluates one vector.

    `evaluate` follows the case-matrix rules: worker processes import it. Its case axes hold the
    parameter values. With `refinable` they may also hold REFINEMENT, the divisor for solver steps, and
    the provenance needs `compiled_sha256`, a digest of what was solved and how.
    Whatever it objects to fails the study, except for a finding that starts with the name of an
    assertion and a colon while that assertion has no value or no bound: that evidence is missing.
    `unbounded` names the assertions without a bound. `identity` states as texts what else decides
    the results.
    """

    name: str
    plan: Plan
    objectives: tuple[Objective, ...]
    evaluate: Callable[[Case], Outcome]
    identity: Mapping[str, str] = field(default_factory=dict)
    refinable: bool = False
    unbounded: tuple[str, ...] = ()

    def __post_init__(self):
        if not self.objectives:
            raise ValueError("a study needs an assertion with a bound")
        for name, uses in Counter(objective.id for objective in self.objectives).items():
            if uses > 1:
                raise ValueError(f"{name} has {uses} limits")
        if not isinstance(self.name, str) or not all(isinstance(text, str) for fact in self.identity.items() for text in fact):
            raise ValueError("a problem needs a name, and its identity maps names to texts")
        if taken := self.identity.keys() & OBSERVED:
            raise ValueError(f"the study itself records {', '.join(sorted(taken))}, so the identity cannot state it")
        if not isinstance(self.plan, Plan):
            raise TypeError("a problem needs a Plan")
        # The fields of a plan can still be set after it was read, so read it again.
        object.__setattr__(self, "plan", type(self.plan).model_validate(self.plan.model_dump()))


@dataclass(frozen=True)
class Execution:
    """How many cases run at once and how long one may take."""

    workers: int = 1
    timeout_s: float = 60.0


def run_study(problem: Problem, execution: Execution | None = None) -> StudyReport:
    """Run every declared method and report the worst margins with the cases that show them."""
    return _Exploration(problem, execution or Execution()).run()


class _Exploration:
    def __init__(self, problem: Problem, execution: Execution):
        self._problem, self._execution, self._plan = problem, execution, problem.plan
        self._space = Space(problem.plan)
        self._corners = planned.corners(self._space)
        self._nominal = self._key(self._space.nominal)
        self._records: dict[tuple, Record] = {}
        self._measured: dict[Objective, list[tuple[float, Record]]] = {objective: [] for objective in problem.objectives}
        self._margins: dict[Objective, dict[Position, float]] = {objective: {} for objective in problem.objectives}
        self._explained: dict[Objective, Record] = {}
        # The lowest margin that the finished descents have reached, and whether a neighbour of it has none.
        self._settled: dict[Objective, tuple[float, bool]] = {}
        self._runs: Counter[str] = Counter()
        self._cases: dict[str, set[tuple]] = defaultdict(set)

    def run(self) -> StudyReport:
        plan = self._plan
        self._run_positions("nominal", [self._space.nominal])
        [nominal] = self._records.values()
        if not nominal.observed:
            raise ValueError(f"the nominal case shows nothing: {'; '.join(nominal.result.findings)}")
        singles = self._move_alone() if plan.one_at_a_time else None
        combination = self._combine(plan.extremes.max_runs) if plan.extremes else None
        samples = self._sample() if plan.sampling else []
        search = self._search(plan.search) if plan.search else None
        if combination or plan.sampling or search:
            self._attribute()
        refined = self._refine() if self._problem.refinable else None
        declared = {"one-at-a-time": singles, "extremes": combination, "sampling": plan.sampling, "search": search}
        evidence = Evidence(self._problem.objectives, self._problem.unbounded, tuple(self._records.values()), refined,
                            {method: len(self._cases[method]) for method, used in declared.items() if used})
        return StudyReport(
            name=self._problem.name, study=plan.model_dump(exclude_none=True), identity=self._identity(nominal),
            unbounded=tuple(self._problem.unbounded), refinement=REFINED_BY if self._problem.refinable else None,
            axes=tuple(axis.id for axis in self._space.axes), records=evidence.runs,
            findings=tuple(self._finding(objective, evidence) for objective in self._problem.objectives),
            one_at_a_time=singles, combination=combination, search=search,
            sampling=self._summarize(samples, evidence) if plan.sampling else None,
            verdict=judge(evidence), limitations=limitations(self._problem.refinable))

    # Evaluation

    def _run_positions(self, stage: str, positions: Iterable[Position], budget: int | None = None) -> int:
        return self._run_vectors(stage, [(self._space.vector(position), position) for position in positions], budget)

    def _run_vectors(self, stage: str, vectors: Iterable[tuple[Vector, Position | None]], budget: int | None = None) -> int:
        """Evaluate the vectors that no earlier stage has run, as far as the budget goes; return how many those were."""
        wanted = {tuple(vector.values()): (vector, position) for vector, position in vectors}
        fresh = [key for key in wanted if key not in self._records][:budget]
        cases = [Case(f"{stage}-{number:04d}", wanted[key][0]) for number, key in enumerate(fresh, self._runs[stage] + 1)]
        for key, result in zip(fresh, self._evaluate(cases), strict=True):
            vector, position = wanted[key]
            self._learn(key, Record(result.case.id, stage, position, vector, self._space.derived(vector), result))
        self._runs[stage] += len(fresh)
        self._cases[stage].update(key for key in wanted if key in self._records and key != self._nominal)
        return len(fresh)

    def _learn(self, key: tuple, record: Record) -> None:
        self._records[key] = record
        for objective in self._problem.objectives if record.observed else ():
            margin = objective.margin(record.result.metrics)
            if margin is not None:
                self._measured[objective].append((margin, record))
                if record.position is not None:
                    self._margins[objective][record.position] = margin

    def _evaluate(self, cases: Sequence[Case]) -> tuple[CaseResult, ...]:
        if not cases:
            return ()
        execution = self._execution
        return run_matrix(cases, self._problem.evaluate, workers=execution.workers, timeout_s=execution.timeout_s).results

    def _key(self, position: Position) -> tuple:
        return tuple(self._space.vector(position).values())

    def _has_run(self, position: Position) -> bool:
        return self._key(position) in self._records

    # Methods

    def _move_alone(self) -> Design:
        return self._run_design("one-at-a-time", "one-at-a-time", planned.single_changes(self._space))

    def _run_design(self, stage: str, kind: str, allowed: Mapping[Position, list[Position]], budget: int | None = None) -> Design:
        """Run the planned positions that are allowed, then the allowed ones next to the others."""
        as_planned = [position for position, found in allowed.items() if found == [position]]
        moved = [found for position, found in allowed.items() if found and found != [position]]
        nearby = dict.fromkeys(position for found in moved for position in found)
        runs = self._run_positions(stage, [*as_planned, *nearby], budget)
        return Design(kind, planned=len(allowed), as_planned=len(as_planned), moved=len(moved),
                      forbidden=len(allowed) - len(as_planned) - len(moved), replacements_found=len(nearby),
                      replacements_run=sum(map(self._has_run, nearby)), runs=runs)

    def _combine(self, budget: int) -> Design:
        allowed, combinations = {corner: self._space.admit(corner) for corner in self._corners}, 2 ** len(self._space.axes)
        if len(allowed) == combinations:
            return self._run_design("extremes", "vertices", allowed, budget)
        design = self._run_design("extremes", "screening", allowed, budget)
        predictions = {objective: self._predicted_corner(objective) for objective in self._problem.objectives
                       if self._main_effects(objective)}
        wanted = [corner for corner in predictions.values() if self._space.admit(corner) == [corner]]
        runs = design.runs + self._run_positions("extremes", wanted, budget - design.runs)
        predicted = [objective.id for objective, corner in predictions.items() if self._has_run(corner)]
        return Screening(**vars(design) | {"runs": runs}, replaced=combinations,
                         balanced=len(predictions) == len(self._problem.objectives), predicted=tuple(predicted),
                         unpredicted=tuple(objective.id for objective in predictions if objective.id not in predicted))

    def _predicted_corner(self, objective: Objective) -> Position:
        changes = {effect.axis: effect.change for effect in self._main_effects(objective)}
        return tuple(axis.high if changes[axis.id] < 0 else axis.low for axis in self._space.axes)

    def _main_effects(self, objective: Objective) -> tuple[Effect, ...]:
        """The mean change of a margin from the low to the high end of each axis, largest first.

        A design with a missing or moved row is no longer balanced, so nothing is said about its effects.
        """
        margins = self._margins[objective]
        if not self._corners or any(corner not in margins for corner in self._corners):
            return ()
        effects = [Effect(axis.id, fmean(margins[corner] for corner in self._corners if corner[index] == axis.high)
                          - fmean(margins[corner] for corner in self._corners if corner[index] == axis.low))
                   for index, axis in enumerate(self._space.axes)]
        return tuple(sorted(effects, key=lambda effect: -abs(effect.change)))

    def _sample(self) -> list[Record]:
        allowed = planned.samples(self._space)
        self._run_vectors("sampling", allowed)
        return [self._records[tuple(vector.values())] for vector, _ in allowed]

    def _summarize(self, samples: Sequence[Record], evidence: Evidence) -> SampleSummary:
        """Count the samples and, if they can carry one, add an estimate."""
        sampling, undistributed = self._plan.sampling, self._space.undistributed
        unmeasured = sum(not record.observed or any(
            objective.margin(record.result.metrics) is None for objective in evidence.objectives) for record in samples)
        errors = {objective: numerical_change(evidence, objective) if self._problem.refinable else 0.0
                  for objective in evidence.objectives}
        unresolved = tuple(objective.id for objective, error in errors.items() if error is None)
        summary = SampleSummary(sampling.kind, sampling.seed, len(samples), sampling.samples - len(samples),
                                bool(self._plan.orderings), unmeasured, undistributed, unresolved)
        if undistributed or unmeasured or unresolved or len(samples) < 2:
            return summary
        return self._estimate(summary, [record.result.metrics for record in samples], errors)

    def _estimate(self, summary: SampleSummary, samples: Sequence[Mapping[str, float]],
                  errors: Mapping[Objective, float]) -> SampleSummary:
        """Add probabilities. Only independent samples have intervals and an error of the mean.

        Once finer settings have shown the error of a bound, a margin no larger than that can count either way.
        """
        def broken(objectives: Sequence[Objective]) -> Fraction:
            margins = [[(objective.margin(metrics), errors[objective]) for objective in objectives] for metrics in samples]
            least = most = sum(any(margin < -error for margin, error in sample) for sample in margins)
            if self._problem.refinable:
                most = sum(any(margin <= error for margin, error in sample) for sample in margins)
            return fraction(least, most, len(samples))

        assertions = dict.fromkeys(objective.assertion for objective in errors)
        failing = broken(list(errors))
        by_assertion = {name: broken([objective for objective in errors if objective.assertion == name]) for name in assertions}
        metrics = {name: moments([sample[name] for sample in samples]) for name in assertions}
        if summary.kind != "monte_carlo":
            failing, by_assertion = _bare(failing), {name: _bare(share) for name, share in by_assertion.items()}
            metrics = {name: replace(found, mean_error=None) for name, found in metrics.items()}
        return replace(summary, failing=failing, failing_by_assertion=by_assertion, metrics=metrics)

    def _search(self, search: Search) -> SearchSummary:
        """Walk downhill from the worst points. Where all margins are the same, look at more points instead."""
        spent = descents = converged = draws = 0
        is_trapped = False  # Whether no draw gives a new allowed point any more.
        unfinished: set[Objective] = set()
        seeds = count(search.seed)
        if not any(record.stage == "sampling" and record.position for record in self._records.values()):
            spent, draws = self._scatter(search, seeds, search.max_runs)
        while spent < search.max_runs and not unfinished and not is_trapped:
            varying = [objective for objective in self._problem.objectives if self._varies(objective)]
            queues = {objective: self._starts(objective, search.starts) for objective in varying if self._is_unsettled(objective)}
            if queues:
                descents += sum(map(len, queues.values()))
                runs, reached, unfinished = self._descend(queues, search, search.max_runs - spent)
                spent, converged = spent + runs, converged + reached
            elif len(varying) == len(self._problem.objectives):
                break
            else:
                found, draws = self._scatter(search, seeds, search.max_runs - spent)
                spent, is_trapped = spent + found, not found
        endings = {objective.id: self._ending(objective, is_trapped, is_unfinished=objective in unfinished)
                   for objective in self._problem.objectives}
        return SearchSummary(spent, search.max_runs, descents, converged, search.finest_step, draws, endings)

    def _ending(self, objective: Objective, is_trapped: bool, is_unfinished: bool) -> Ending:
        """Why the search went no further for this bound."""
        if not self._varies(objective):
            if is_trapped:
                return "no new admissible point"
            return "nothing to follow" if self._margins[objective] else "no measured point"
        if is_unfinished or self._is_unsettled(objective):
            return "budget used"
        _, is_blind = self._settled[objective]
        return "a neighbour could not be measured" if is_blind else "nothing worse nearby"

    def _scatter(self, search: Search, seeds: Iterator[int], budget: int) -> tuple[int, int]:
        """Look at some seeded points spread over the box; return how many were new and how many draws that took."""
        points, draws = min(planned.batch(search), budget), 0
        while draws < _MOST_DRAWS:
            draws += points
            if found := self._run_positions("search", planned.scattered(self._space, points, next(seeds)), points):
                return found, draws
        return 0, draws

    def _descend(self, queues: dict[Objective, list[Position]], search: Search, budget: int) -> tuple[int, int, set[Objective]]:
        """Descend from the starts of every bound, one at a time each, until the budget cannot pay for the next step.

        Return the runs spent, the descents that reached a local minimum and the bounds that have not come to an end.
        """
        spent = converged = 0
        active: dict[Objective, Descent] = {}
        while True:
            for objective, starts in queues.items():
                if objective not in active and starts:
                    start = starts.pop(0)
                    active[objective] = Descent(self._space, start, self._margins[objective][start],
                                                finest_step=search.finest_step,
                                                resolution=_RESOLVED_SHARE * self._spread(objective))
            wanted = dict.fromkeys(position for descent in active.values() for position in descent.wanted)
            fresh = [position for position in wanted if not self._has_run(position)]
            if not active or len(fresh) > budget - spent:
                return spent, converged, active.keys() | {objective for objective, starts in queues.items() if starts}
            spent += self._run_positions("search", fresh)
            for objective, descent in list(active.items()):
                margins = {position: self._margin_at(objective, position) for position in descent.wanted}
                descent.learn({position: margin for position, margin in margins.items() if margin is not None})
                if descent.converged:
                    del active[objective]
                    converged += not descent.blind
                    reached = (descent.margin, descent.blind)
                    self._settled[objective] = min(self._settled.get(objective, reached), reached)

    def _margin_at(self, objective: Objective, position: Position) -> float | None:
        """The margin of these inputs. They may have run at another position that rounding does not tell apart."""
        if position in self._margins[objective]:
            return self._margins[objective][position]
        record = self._records.get(self._key(position))
        return objective.margin(record.result.metrics) if record and record.observed else None

    def _starts(self, objective: Objective, most: int) -> list[Position]:
        """The worst separate points so far, the last of them from inside the box."""
        margins = self._margins[objective]
        inside = {position: margin for position, margin in margins.items()
                  if any(axis.low < coordinate < axis.high and coordinate
                         for axis, coordinate in zip(self._space.axes, position, strict=True))}
        worst = starting_points(margins, most)
        if most > 1 and inside and not set(worst) & set(inside):
            worst[most - 1:] = starting_points(inside, 1)
        return worst

    def _spread(self, objective: Objective) -> float:
        margins = self._margins[objective].values()
        return max(margins) - min(margins) if margins else 0.0

    def _varies(self, objective: Objective) -> bool:
        """Whether any input has changed this margin, by more than rounding."""
        return self._spread(objective) > _FLAT_SHARE * max(map(abs, self._margins[objective].values()), default=0.0)

    def _is_unsettled(self, objective: Objective) -> bool:
        """Whether some point is worse than all that the descents of this bound have reached."""
        lowest_reached, _ = self._settled.get(objective, (inf, False))
        return min(self._margins[objective].values(), default=inf) < lowest_reached

    def _attribute(self) -> None:
        """Put one input at a time of each worst case back to nominal.

        If that finds a worse case, explain it too, but stop there: going further down is a search.
        """
        for objective in self._problem.objectives:
            for _ in range(_EXPLAINED_CASES):
                worst = self._worst(objective)
                if worst is None or worst.position is None or worst is self._explained.get(objective):
                    break
                self._explained[objective] = worst
                self._run_positions("attribution", [
                    found for position in self._alternatives(worst.position) for found in self._space.admit(position)])

    def _alternatives(self, position: Position) -> list[Position]:
        """One input changed at a time: to nominal, and after a search also to both bounds of an inner value."""
        found = []
        for index, axis in enumerate(self._space.axes):
            found_inside = self._plan.search and axis.low < position[index] < axis.high
            ends = {0.0, axis.low, axis.high} if found_inside else {0.0}
            found += [replaced(position, index, end) for end in sorted(ends - {position[index]})]
        return found

    def _refine(self) -> dict[str, Record]:
        """Solve the worst case of each bound again with finer solver settings, to separate the circuit from its numerics."""
        worst = {record.id: record for objective in self._problem.objectives if (record := self._worst(objective))}
        cases = [Case(f"{REFINED_STAGE}-{case}", {**record.vector, REFINEMENT: REFINED_BY}) for case, record in worst.items()]
        return {case: replace(record, id=result.case.id, stage=REFINED_STAGE, result=result)
                for (case, record), result in zip(worst.items(), self._evaluate(cases), strict=True)}

    # Findings

    def _worst(self, objective: Objective) -> Record | None:
        return min(self._measured[objective], key=lambda item: item[0], default=(0.0, None))[1]

    def _finding(self, objective: Objective, evidence: Evidence) -> Finding:
        by_stage: dict[str, Worst] = {}
        improvements: list[tuple[int, float]] = []
        for number, (margin, record) in enumerate(self._measured[objective], 1):
            if record.stage not in by_stage or margin < by_stage[record.stage].margin:
                by_stage[record.stage] = Worst(record.id, record.result.metrics[objective.assertion], margin)
            if not improvements or margin < improvements[-1][1]:
                improvements.append((number, margin))
        worst = min(by_stage.values(), key=lambda item: item.margin, default=None)
        nominal, explained = by_stage.pop("nominal", None), self._explained.get(objective)
        refined = self._lowest_refined(objective, evidence.refined or {})
        has_lower = refined is not None and refined.margin < worst.margin
        return Finding(
            objective, nominal and nominal.margin, worst=worst, refined=refined,
            lowest=Worst(evidence.refined[refined.case].id, refined.value, refined.margin) if has_lower else worst,
            numerical_change=numerical_change(evidence, objective), worst_by_stage=by_stage,
            sensitivities=self._sensitivities(objective), main_effects=self._main_effects(objective),
            explained=explained and explained.id, restored=self._restored(objective), interior=self._interior(objective),
            improvements=tuple(improvements))

    def _lowest_refined(self, objective: Objective, refined: Mapping[str, Record]) -> Refined | None:
        """The lowest margin that the finer settings show for this bound, whichever worst case it belongs to."""
        normal = {record.id: margin for margin, record in self._measured[objective]}
        found = [Refined(case, run.result.metrics[objective.assertion], margin, margin - normal[case])
                 for case, run in refined.items() if case in normal and run.observed
                 and (margin := objective.margin(run.result.metrics)) is not None]
        return min(found, key=lambda item: item.margin, default=None)

    def _sensitivities(self, objective: Objective) -> tuple[Sensitivity, ...]:
        """Each axis moved alone, ranked by how far it swings the margin."""
        margins, found = self._margins[objective], []
        for index, axis in enumerate(self._space.axes):
            levels = sorted((position[index], margin) for position, margin in margins.items()
                            if not any(value for other, value in enumerate(position) if other != index))
            if len(levels) < 2:
                continue
            values = [margin for _, margin in levels]
            steps = [later - earlier for earlier, later in pairwise(values)]
            tolerance = _SIGNIFICANT_SHARE * self._spread(objective)
            monotone = all(step >= -tolerance for step in steps) or all(step <= tolerance for step in steps)
            found.append(Sensitivity(axis.id, max(values) - min(values), monotone, tuple(levels)))
        return tuple(sorted(found, key=lambda item: -item.swing))

    def _restored(self, objective: Objective) -> tuple[Effect, ...]:
        """How much margin each axis alone gives back when it returns to nominal in the explained case."""
        explained, margins = self._explained.get(objective), self._margins[objective]
        if explained is None:
            return ()
        lowest = margins[explained.position]
        effects = [Effect(axis.id, margins[restored] - lowest) for index, axis in enumerate(self._space.axes)
                   if explained.position[index] and (restored := replaced(explained.position, index, 0.0)) in margins]
        return tuple(sorted(effects, key=lambda effect: -effect.change))

    def _interior(self, objective: Objective) -> tuple[str, ...]:
        """The axes whose worst value in the explained case lies between the bounds: both bounds give a better margin."""
        explained, margins = self._explained.get(objective), self._margins[objective]
        if explained is None:
            return ()
        threshold = margins[explained.position] + _SIGNIFICANT_SHARE * self._spread(objective)

        def better(index: int, end: float) -> bool:
            return margins.get(replaced(explained.position, index, end), threshold) > threshold

        return tuple(axis.id for index, axis in enumerate(self._space.axes)
                     if axis.low < explained.position[index] < axis.high
                     and better(index, axis.low) and better(index, axis.high))

    def _identity(self, nominal: Record) -> dict[str, str]:
        provenance = nominal.result.provenance
        return {**self._problem.identity, **{key: provenance[key] for key in OBSERVED if key in provenance}}


def _bare(share: Fraction) -> Fraction:
    return Fraction(share.least, share.most, share.samples, share.estimate)
