"""Run the methods of a study on any problem that can evaluate one vector of inputs."""

from collections import Counter, defaultdict
from collections.abc import Callable, Container, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import count, pairwise
from math import inf
from statistics import fmean

from ..matrix import Case, CaseResult, Outcome, matrix_crew, run_matrix
from ..study_contracts import Plan, Search
from ..supervision import Crew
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
from .verdict import (
    MOST_SHARING,
    Evidence,
    Objective,
    Record,
    Verdict,
    judge,
    numerical_change,
    sharing_the_worst,
    usable_margins,
)

Inputs = tuple[float, ...]  # The values of all parameters, in the order in which the plan declares them.
Family = dict[Inputs, Position | None]
REFINEMENT = "solver.refinement"
REFINED_BY = 4
REFINED_STAGE = "refinement"
OBSERVED = ("solver", "environment")  # What the engine adds to the identity of a problem.
_MOST_DRAWS = 1000  # In a row without a new allowed point, before a search gives up.
_FLAT_SHARE = 1e-6  # Margins that differ by less, relative to the largest of them, count as equal.
_RESOLVED_SHARE = 1e-3  # The search ignores smaller improvements.
_SIGNIFICANT_SHARE = 1e-2  # Statements about the shape of a margin leave room for numerical noise.
_EXPLAINED_ROUNDS = 2


@dataclass(frozen=True)
class Problem:
    """Uncertain inputs, the bounds they may break and a function that evaluates one vector.

    `evaluate` follows the case-matrix rules: worker processes import it. Its case axes hold the
    parameter values. With `refinable` they may also hold REFINEMENT, the divisor for solver steps, and
    the provenance needs `compiled_sha256`, a digest of what was solved and how.
    Whatever it objects to fails the study, except for a finding that starts with the name of an
    assertion and a colon while that assertion has no value or no bound: that evidence is missing.
    `unbounded` names the assertions without a bound. `identity` states as texts what else decides
    the results, and `limitations` what they leave out although no case shows it.
    """

    name: str
    plan: Plan
    objectives: tuple[Objective, ...]
    evaluate: Callable[[Case], Outcome]
    identity: Mapping[str, str] = field(default_factory=dict)
    refinable: bool = False
    unbounded: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()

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
        # A result belongs to its inputs and not to the method that ran them first, so all of this is kept by inputs.
        self._records: dict[Inputs, Record] = {}
        self._margins: dict[Objective, dict[Inputs, float]] = {objective: {} for objective in problem.objectives}
        self._places: dict[Position, Inputs] = {}  # Every position on the axes that a method has asked for.
        # What each method has asked for besides the nominal case, and what explains its worst cases, with their positions.
        self._cases: dict[str, Family] = defaultdict(dict)
        self._explanations: dict[str, Family] = defaultdict(dict)
        self._explained: dict[Objective, list[Position]] = defaultdict(list)
        # The lowest margin that the finished descents have reached, and whether a neighbour of it has none.
        self._settled: dict[Objective, tuple[float, bool]] = {}
        self._runs: Counter[str] = Counter()
        self._crew: Crew | None = None

    def run(self) -> StudyReport:
        execution = self._execution
        with matrix_crew(self._problem.evaluate, workers=execution.workers, timeout_s=execution.timeout_s) as self._crew:
            self._run_positions("nominal", [self._space.nominal])
            [nominal] = self._records.values()
            ran = self._explore() if nominal.observed else {}  # What stops the nominal case mostly stops every other one.
            refined = self._refine(ran) if self._problem.refinable else None
        evidence = Evidence(self._problem.objectives, self._problem.unbounded, tuple(self._records.values()), refined,
                            {method: len(self._cases[method]) for method in ran})
        verdict = judge(evidence)
        return StudyReport(
            name=self._problem.name, study=self._plan.model_dump(exclude_none=True), identity=self._identity(nominal),
            unbounded=tuple(self._problem.unbounded), refinement=REFINED_BY if self._problem.refinable else None,
            axes=tuple(axis.id for axis in self._space.axes), records=evidence.runs,
            findings=tuple(self._finding(objective, evidence) for objective in self._problem.objectives),
            one_at_a_time=ran.get("one-at-a-time"), combination=ran.get("extremes"), search=ran.get("search"),
            sampling=self._summarize(ran["sampling"], evidence, verdict) if "sampling" in ran else None,
            verdict=verdict, limitations=(
                *self._problem.limitations, *limitations(self._problem.refinable, search_has_company="search" in ran and len(ran) > 1)))

    def _explore(self) -> dict[str, Design | list[Record] | SearchSummary]:
        """Run every declared method and explain their worst cases, unless inputs only moved alone.

        What depends on results comes last, so that no result changes the names in `planned.fixed_cases`.
        """
        plan, ran = self._plan, {}
        if plan.one_at_a_time:
            ran["one-at-a-time"] = self._move_alone()
        if plan.sampling:
            ran["sampling"] = self._sample()
        if plan.extremes:
            ran["extremes"] = self._combine(plan.extremes.max_runs)
        if plan.search:
            ran["search"] = self._search(plan.search)
        if ran.keys() - {"one-at-a-time"}:
            for method in ran:
                self._explain(method)
        return ran

    # Evaluation

    def _run_positions(self, stage: str, positions: Iterable[Position], budget: int | None = None) -> int:
        return self._run_vectors(stage, [(self._space.vector(position), position) for position in positions], budget)

    def _run_vectors(self, stage: str, vectors: Iterable[tuple[Vector, Position | None]], budget: int | None = None) -> int:
        """Evaluate the vectors that no earlier stage has run and return how many those were.

        A budget counts all that the stage asks for besides the nominal case. What others have run already counts as
        well, or else another method would change how far this one gets.
        """
        vectors = [(tuple(vector.values()), vector, position) for vector, position in vectors]
        wanted = {key: (vector, position) for key, vector, position in vectors}
        charged = [key for key in wanted if key != self._nominal and key not in self._cases[stage]]
        left_out = set(charged) - set(charged[:budget])
        asked = [key for key in wanted if key not in left_out]
        fresh = [key for key in asked if key not in self._records]
        cases = [Case(f"{stage}-{number:04d}", wanted[key][0]) for number, key in enumerate(fresh, self._runs[stage] + 1)]
        for key, result in zip(fresh, self._evaluate(cases), strict=True):
            vector, position = wanted[key]
            self._learn(key, Record(result.case.id, stage, position, vector, self._space.derived(vector), result))
        self._runs[stage] += len(fresh)
        self._cases[stage] |= {key: wanted[key][1] for key in asked if key != self._nominal}
        self._places |= {position: key for key, _, position in vectors if position is not None and key in self._records}
        return len(fresh)

    def _learn(self, key: Inputs, record: Record) -> None:
        self._records[key] = record
        for objective in self._problem.objectives if record.observed else ():
            margin = objective.margin(record.result.metrics)
            if margin is not None:
                self._margins[objective][key] = margin

    def _evaluate(self, cases: Sequence[Case]) -> tuple[CaseResult, ...]:
        if not cases:
            return ()
        execution = self._execution
        return run_matrix(cases, self._problem.evaluate, workers=execution.workers,
                          timeout_s=execution.timeout_s, crew=self._crew).results

    def _key(self, position: Position) -> Inputs:
        return tuple(self._space.vector(position).values())

    def _has_run(self, position: Position) -> bool:
        return self._key(position) in self._records

    def _margin_at(self, objective: Objective, position: Position) -> float | None:
        """The margin of the inputs at a position, whoever has run them."""
        return self._margins[objective].get(self._places.get(position) or self._key(position))

    def _placed(self, objective: Objective) -> dict[Position, float]:
        """The margins at all positions that a method has asked for, whoever has run their inputs."""
        margins = self._margins[objective]
        return {position: margins[key] for position, key in self._places.items() if key in margins}

    # Methods

    def _move_alone(self) -> Design:
        return self._run_design("one-at-a-time", "one-at-a-time", planned.single_changes(self._space))

    def _run_design(self, stage: str, kind: str, allowed: Mapping[Position, list[Position]], budget: int | None = None) -> Design:
        """Run what the orderings leave of the planned positions, and count what became of them."""
        as_planned = sum(found == [position] for position, found in allowed.items())
        moved = [found for position, found in allowed.items() if found and found != [position]]
        nearby = dict.fromkeys(position for found in moved for position in found)
        runs = self._run_positions(stage, planned.in_order(allowed), budget)
        return Design(kind, planned=len(allowed), as_planned=as_planned, moved=len(moved),
                      forbidden=len(allowed) - as_planned - len(moved), replacements_found=len(nearby),
                      replacements_run=sum(map(self._has_run, nearby)), runs=runs)

    def _combine(self, budget: int) -> Design:
        allowed, combinations = {corner: self._space.admit(corner) for corner in self._corners}, 2 ** len(self._space.axes)
        if len(allowed) == combinations:
            return self._run_design("extremes", "vertices", allowed, budget)
        design = self._run_design("extremes", "screening", allowed, budget)
        predictions = {objective: self._predicted_corner(objective) for objective in self._problem.objectives
                       if self._main_effects(objective)}
        wanted = [corner for corner in predictions.values() if self._space.admit(corner) == [corner]]
        runs = design.runs + self._run_positions("extremes", wanted, budget - len(self._cases["extremes"]))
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
        margins = {corner: self._margin_at(objective, corner) for corner in self._corners}
        if not margins or None in margins.values():
            return ()
        effects = [Effect(axis.id, fmean(margins[corner] for corner in self._corners if corner[index] == axis.high)
                          - fmean(margins[corner] for corner in self._corners if corner[index] == axis.low))
                   for index, axis in enumerate(self._space.axes)]
        return tuple(sorted(effects, key=lambda effect: -abs(effect.change)))

    def _sample(self) -> list[Record]:
        allowed = planned.samples(self._space)
        self._run_vectors("sampling", allowed)
        return [self._records[tuple(vector.values())] for vector, _ in allowed]

    def _summarize(self, samples: Sequence[Record], evidence: Evidence, verdict: Verdict) -> SampleSummary:
        """Count the samples and, unless the verdict misses something, add an estimate."""
        sampling, undistributed = self._plan.sampling, self._space.undistributed
        unmeasured = sum(not record.observed or any(
            objective.margin(record.result.metrics) is None for objective in evidence.objectives) for record in samples)
        summary = SampleSummary(sampling.kind, sampling.seed, len(samples), sampling.samples - len(samples),
                                bool(self._plan.orderings), unmeasured, undistributed, next(iter(verdict.gaps), None))
        if undistributed or verdict.gaps or len(samples) < 2:
            return summary
        errors = {objective: numerical_change(evidence, objective) if self._problem.refinable else 0.0
                  for objective in evidence.objectives}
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
        descents = converged = 0
        unfinished: set[Objective] = set()
        seeds = count(search.seed)
        spent, draws = self._scatter(search, seeds, search.max_runs)
        is_trapped = not spent  # Whether no draw gives a new allowed point any more.
        while spent < search.max_runs and not unfinished:
            varying = [objective for objective in self._problem.objectives if self._varies(objective)]
            queues = {objective: self._starts(objective, search.starts) for objective in varying if self._is_unsettled(objective)}
            if queues:
                descents += sum(map(len, queues.values()))
                runs, reached, unfinished = self._descend(queues, search, search.max_runs - spent)
                spent, converged = spent + runs, converged + reached
            elif is_trapped or len(varying) == len(self._problem.objectives):
                break
            else:
                found, draws = self._scatter(search, seeds, search.max_runs - spent)
                spent, is_trapped = spent + found, not found
        endings = {objective.id: self._ending(objective, is_trapped, is_unfinished=objective in unfinished)
                   for objective in self._problem.objectives}
        return SearchSummary(spent, search.max_runs, descents, converged, search.finest_step, _RESOLVED_SHARE, draws, endings)

    def _ending(self, objective: Objective, is_trapped: bool, is_unfinished: bool) -> Ending:
        """Why the search went no further for this bound."""
        if not self._placed(objective):
            return "no measured point"
        if not self._varies(objective):
            return "no new admissible point" if is_trapped else "nothing to follow"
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
                    active[objective] = Descent(self._space, start, self._margin_at(objective, start),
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

    def _starts(self, objective: Objective, most: int) -> list[Position]:
        """The worst separate points so far, the last of them from inside the box."""
        margins = self._placed(objective)
        inside = {position: margin for position, margin in margins.items()
                  if any(axis.low < coordinate < axis.high and coordinate
                         for axis, coordinate in zip(self._space.axes, position, strict=True))}
        worst = starting_points(margins, most)
        if most > 1 and inside and not set(worst) & set(inside):
            worst[most - 1:] = starting_points(inside, 1)
        return worst

    def _spread(self, objective: Objective) -> float:
        margins = self._placed(objective).values()
        return max(margins) - min(margins) if margins else 0.0

    def _varies(self, objective: Objective) -> bool:
        """Whether any input has changed this margin, by more than rounding."""
        return self._spread(objective) > _FLAT_SHARE * max(map(abs, self._placed(objective).values()), default=0.0)

    def _is_unsettled(self, objective: Objective) -> bool:
        """Whether some point is worse than all that the descents of this bound have reached."""
        lowest_reached, _ = self._settled.get(objective, (inf, False))
        return min(self._placed(objective).values(), default=inf) < lowest_reached

    def _family(self, method: str) -> Family:
        """All that a study with only this method would have run. A search starts from everything that the others have found."""
        if method == "search":
            return dict.fromkeys(self._records) | {key: position for position, key in self._places.items()}
        return {self._nominal: self._space.nominal} | self._explanations[method] | self._cases[method]

    def _explain(self, method: str) -> None:
        """Put one input at a time of the worst case of a method back to nominal, for every bound.

        If that finds cases that are worse or as bad, explain them too, but stop there: going further down is a search. Each
        method has its own worst case explained, because the explanation can find a worse one, and no other method may take
        that away. For the same reason several cases that share the worst margin are all explained.
        """
        for objective in self._problem.objectives:
            explained: set[Inputs] = set()
            for _ in range(_EXPLAINED_ROUNDS):
                family = self._family(method)
                worst = [key for key in self._worst(objective, family) if family[key] is not None and key not in explained][:MOST_SHARING]
                explained.update(worst)
                for position in [family[key] for key in worst]:
                    self._explained[objective].append(position)
                    changed = self._alternatives(position, with_bounds=method == "search")
                    allowed = [found for alternative in changed for found in self._space.admit(alternative)]
                    self._run_positions("attribution", allowed)
                    self._explanations[method] |= {self._key(found): found for found in allowed}

    def _alternatives(self, position: Position, with_bounds: bool) -> list[Position]:
        """One input changed at a time: to nominal, and after a search also to both bounds of an inner value."""
        found = []
        for index, axis in enumerate(self._space.axes):
            ends = {0.0, axis.low, axis.high} if with_bounds and axis.low < position[index] < axis.high else {0.0}
            found += [replaced(position, index, end) for end in sorted(ends - {position[index]})]
        return found

    def _refine(self, methods: Iterable[str]) -> dict[str, Record]:
        """Solve the worst cases of each bound and method again with finer solver settings, to separate the circuit from its numerics."""
        found = [key for method in methods for objective in self._problem.objectives
                 for key in self._worst(objective, self._family(method))[:MOST_SHARING]]
        worst = {self._records[key].id: self._records[key] for key in found}
        cases = [Case(f"{REFINED_STAGE}-{case}", {**record.vector, REFINEMENT: REFINED_BY}) for case, record in worst.items()]
        return {case: replace(record, id=result.case.id, stage=REFINED_STAGE, result=result)
                for (case, record), result in zip(worst.items(), self._evaluate(cases), strict=True)}

    # Findings

    def _worst(self, objective: Objective, among: Container[Inputs]) -> list[Inputs]:
        """The inputs that share the lowest margin among these, in the order of the verdict."""
        margins = {key: margin for key, margin in self._margins[objective].items() if key in among}
        return sharing_the_worst(margins, lambda key: self._records[key].vector)

    def _finding(self, objective: Objective, evidence: Evidence) -> Finding:
        margins, improvements = self._margins[objective], []
        for number, margin in enumerate(margins.values(), 1):
            if not improvements or margin < improvements[-1][1]:
                improvements.append((number, margin))

        def shown(run: Record, margin: float) -> Worst:
            return Worst(run.id, run.result.metrics[objective.assertion], margin)

        def worst_of(cases: Container[Inputs]) -> Worst | None:
            worst = self._worst(objective, cases)
            return shown(self._records[worst[0]], margins[worst[0]]) if worst else None

        def lowest_of_all() -> Worst | None:
            runs = {run.id: run for run in evidence.runs}
            known = {self._records[key].id: margin for key, margin in margins.items()} | usable_margins((evidence.refined or {}).values(), objective)
            lowest = sharing_the_worst(known, lambda case: runs[case].vector)
            return shown(runs[lowest[0]], known[lowest[0]]) if lowest else None

        by_method = {method: found for method, cases in self._cases.items() if (found := worst_of(cases))}
        nominal, worst, explained = worst_of({self._nominal}), worst_of(margins), self._explained_position(objective)
        return Finding(
            objective, nominal and nominal.margin, lowest=lowest_of_all(), worst=worst, sharing=len(self._worst(objective, margins)),
            refined=self._lowest_refined(objective, evidence.refined or {}),
            numerical_change=numerical_change(evidence, objective), worst_by_stage=by_method,
            sensitivities=self._sensitivities(objective), main_effects=self._main_effects(objective),
            explained=explained and self._records[self._key(explained)].id, restored=self._restored(objective, explained),
            interior=self._interior(objective, explained), improvements=tuple(improvements))

    def _explained_position(self, objective: Objective) -> Position | None:
        """The worst of the cases that were explained, of equal ones the first by its inputs."""
        margins = {position: self._margin_at(objective, position) for position in self._explained[objective]}
        return next(iter(sharing_the_worst(margins, self._space.vector)), None)

    def _lowest_refined(self, objective: Objective, refined: Mapping[str, Record]) -> Refined | None:
        """The lowest margin that the finer settings show for this bound, whichever worst case it belongs to."""
        normal = {self._records[key].id: margin for key, margin in self._margins[objective].items()}
        finer = {case: margin for case, run in refined.items() if case in normal for margin in usable_margins([run], objective).values()}
        lowest = sharing_the_worst(finer, lambda case: refined[case].vector)
        return Refined(lowest[0], refined[lowest[0]].result.metrics[objective.assertion], finer[lowest[0]],
                       finer[lowest[0]] - normal[lowest[0]]) if lowest else None

    def _sensitivities(self, objective: Objective) -> tuple[Sensitivity, ...]:
        """Each axis moved alone, ranked by how far it swings the margin."""
        margins, tolerance, found = self._placed(objective), _SIGNIFICANT_SHARE * self._spread(objective), []
        for index, axis in enumerate(self._space.axes):
            levels = sorted((position[index], margin) for position, margin in margins.items()
                            if not any(value for other, value in enumerate(position) if other != index))
            if len(levels) < 2:
                continue
            values = [margin for _, margin in levels]
            steps = [later - earlier for earlier, later in pairwise(values)]
            monotone = all(step >= -tolerance for step in steps) or all(step <= tolerance for step in steps)
            found.append(Sensitivity(axis.id, max(values) - min(values), monotone, tuple(levels)))
        return tuple(sorted(found, key=lambda item: -item.swing))

    def _restored(self, objective: Objective, explained: Position | None) -> tuple[Effect, ...]:
        """How much margin each axis alone gives back when it returns to nominal in the explained case."""
        if explained is None:
            return ()
        lowest = self._margin_at(objective, explained)
        effects = [Effect(axis.id, margin - lowest) for index, axis in enumerate(self._space.axes)
                   if explained[index] and (margin := self._margin_at(objective, replaced(explained, index, 0.0))) is not None]
        return tuple(sorted(effects, key=lambda effect: -effect.change))

    def _interior(self, objective: Objective, explained: Position | None) -> tuple[str, ...]:
        """The axes whose worst value in the explained case lies between the bounds: both bounds give a better margin."""
        if explained is None:
            return ()
        threshold = self._margin_at(objective, explained) + _SIGNIFICANT_SHARE * self._spread(objective)

        def better(index: int, end: float) -> bool:
            margin = self._margin_at(objective, replaced(explained, index, end))
            return margin is not None and margin > threshold

        return tuple(axis.id for index, axis in enumerate(self._space.axes)
                     if axis.low < explained[index] < axis.high
                     and better(index, axis.low) and better(index, axis.high))

    def _identity(self, nominal: Record) -> dict[str, str]:
        provenance = nominal.result.provenance
        return {**self._problem.identity, **{key: provenance[key] for key in OBSERVED if key in provenance}}


def _bare(share: Fraction) -> Fraction:
    return Fraction(share.least, share.most, share.samples, share.estimate)
