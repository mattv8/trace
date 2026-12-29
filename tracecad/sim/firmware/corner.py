"""The loops of one corner: the nominal one, the others that are held against it, and the reasons against its result."""

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from inspect import getattr_static
from itertools import pairwise, zip_longest
from queue import SimpleQueue
from threading import Lock

from ..backends import ngspice
from ..supervision import Crew
from .chip import ChipBoundary
from .history import (
    ENABLE,
    NS,
    Doubt,
    GuestRun,
    InputEvent,
    Observation,
    first_difference,
    first_disorder,
    history_digest,
    loop_ends_s,
    matters_until_s,
    shifts,
)
from .lineage import enacts_triple
from .locate import MOST_SOLUTIONS, SolverFailure
from .loop import (
    Circuit,
    Closure,
    Guest,
    GuestFailure,
    HistoryChanged,
    Limits,
    SampleSupport,
    close,
)
from .validity import Assumed, problems
from .variants import NOMINAL, Fact, Pair, Triple, Variant, listed


@dataclass(frozen=True)
class Setup:
    """What the loops of one corner need."""

    coupling: dict
    guest: Guest
    circuit_for: Callable[[Variant], Circuit]


@dataclass(frozen=True)
class BenchSetup(Setup):
    """A declared bench whose fresh adapters can cross a process boundary."""

    corner: str


# Allow as long for reading and checking the results as for all the individually bounded ngspice calls.
_MOVED_LIMIT_S = 2 * MOST_SOLUTIONS * ngspice.MAX_TIMEOUT_SECONDS


def limits(coupling: dict, horizon_s: float) -> Limits:
    """The declared budget of one closed loop."""
    budget = coupling["budget"]
    return Limits(horizon_ns=round(horizon_s * NS), until_ns=round(matters_until_s(coupling["tolerance_s"], horizon_s) * NS),
                  ends_ns=round(loop_ends_s(coupling["tolerance_s"], horizon_s) * NS), tolerance_ns=coupling["tolerance_s"] * NS, rounds=budget["rounds"], events=budget["events"],
                  emulated_ns=round(budget["emulated_s"] * NS))


class IncompleteObservation(ValueError):
    """An observation did not cover the history needed to judge this corner."""

    def __init__(self, reason: str):
        super().__init__(f"refinement needs a complete observation: {reason}")
        self.reason = reason

    def __reduce__(self):
        return type(self), (self.reason,)


@dataclass(frozen=True)
class _Window:
    """The three unrounded times the adapter must implement, set independently of what it returns."""

    horizon_s: float
    until_s: float
    end_s: float

    def check(self, observed: Observation, run: GuestRun) -> None:
        # These are in-memory configuration values, not timestamps read back from a solver.
        if observed.pads != run.pads:
            raise IncompleteObservation("the circuit used different pad drives")
        if observed.end_s != self.horizon_s:
            raise IncompleteObservation("the clipped solution ends at a different horizon")
        view = observed.view
        if getattr(view, "horizon_s", None) != self.horizon_s or getattr(view, "until_s", None) != self.until_s:
            raise IncompleteObservation("the chip view has a different horizon or verification cutoff")
        errors = (observed.resolution_s, view.passed_s, view.waves.error_v)
        if any(type(value) not in (float, int) or not 0 <= value < math.inf for value in errors):
            raise IncompleteObservation("invalid error estimate in the observation")
        if type(observed.coarse_from_s) not in (float, int) or not 0 <= observed.coarse_from_s <= math.inf:
            raise IncompleteObservation("invalid start of coarse sampling")


def _check_coverage(observation: Observation, end_s: float) -> float:
    # The full axis goes beyond the displayed solution. Allow only conversion of the endpoint to text and back.
    times = observation.times
    support = getattr(observation.solution, "sample_support", SampleSupport())
    if (not isinstance(support, SampleSupport) or len(times) < 2 or not 0 <= times[0] == support.initial_until_s or
            not math.isclose(times[-1], end_s, rel_tol=0, abs_tol=8 * math.ulp(end_s))):
        raise IncompleteObservation("missing the start or the extension after the bench")
    waves = getattr(observation.view, "waves", None)
    if waves is None or observation.events != observation.view.events:
        raise IncompleteObservation("missing or inconsistent chip view")
    if any(len(values) != len(waves.times) for values in (waves.supply, waves.enable, *waves.pins.values()) if values is not None):
        raise IncompleteObservation("incomplete chip waveform")
    # Check both grids in one pass without copying the solver's vectors. An extra jig edge may coincide with a raw point.
    jig = sorted((s for s in support.jig_s if times[0] < s < times[-1]), reverse=True)
    view = iter(waves.times) if jig or waves.times is not times else None
    if view is not None and next(view, None) != times[0]:
        raise IncompleteObservation("the chip view starts at a different time")
    largest = 0.0
    for earlier, later in pairwise(times):
        gap = later - earlier
        if not 0 < gap < math.inf:
            raise IncompleteObservation("sample times are not finite and strictly increasing")
        largest = max(largest, gap)
        if view is not None:
            while jig and jig[-1] <= later:
                edge = jig.pop()
                if edge < later and next(view, None) != edge:
                    raise IncompleteObservation("the chip view is missing a declared jig edge")
            if next(view, None) != later:
                raise IncompleteObservation("the solver and chip view have different time axes")
    if view is not None and next(view, None) is not None:
        raise IncompleteObservation("the chip view contains extra samples")
    return largest


@dataclass
class _CheckedCircuit:
    """Check every round before it can supply events, including fresh, alternative and moved-output solves."""

    adapter: Circuit
    window: _Window
    records: SimpleQueue
    largest_gap_s: float = 0.0

    @property
    def max_step_s(self) -> float:
        return self.adapter.max_step_s

    def follow(self, other: "_CheckedCircuit") -> None:
        self.adapter.follow(other.adapter)

    def solve(self, run: GuestRun, inputs: tuple[InputEvent, ...]) -> Observation:
        observed = self.adapter.solve(run, inputs)
        try:
            self.window.check(observed, run)
            self.largest_gap_s = _check_coverage(observed, self.window.end_s)
            if not callable(getattr(observed.solution, "checks", None)):
                raise IncompleteObservation("missing or uncheckable clipped solution")
            # A digest can be a property that hashes the whole waveform. Only the final report needs its value.
            if any(getattr_static(observed.solution, key, None) is None for key in ("compiled_sha256", "waveform_sha256")):
                raise IncompleteObservation("missing solution digest")
        except (AttributeError, TypeError, IndexError, OverflowError) as error:
            raise IncompleteObservation("missing or malformed observation metadata") from error
        step = getattr(self.adapter, "max_step_s", None)
        # Some decks write the maximum with nine significant digits. Denser adaptive samples earn no extra credit.
        credible = (type(step) in (float, int) and 0 < step < math.inf and
                    self.largest_gap_s <= step * (1 + 1e-8))
        self.records.put((observed.times[0], observed.times[-1], self.largest_gap_s, credible))
        return observed


def _solved(circuit: Circuit, closure: Closure) -> Closure:
    return replace(closure, observation=circuit.solve(closure.run, closure.inputs))


def digest(closure: Closure) -> str:
    return history_digest(closure.shown_inputs, closure.shown.pads, closure.shown.resets)


def checks(closure: Closure) -> list[dict]:
    return closure.solution.checks()


def other_edges(usual: Closure, now: Closure, until_ns: int) -> list[str]:
    """The channels on which the chip, or any other valid chip, sees other edges up to here. Their times do not matter."""
    def seen(closure: Closure) -> dict[tuple, list[tuple[float, object]]]:
        found = defaultdict(list)
        for event in closure.observation.events:
            found[event.channel, "this chip"].append((event.at_ns, event.value))
        for channel, passes in closure.observation.view.passes.items():
            found[channel, "any chip"] = [(start_s * NS, levels) for start_s, *levels in passes]
        return found

    one, other = seen(usual), seen(now)
    return sorted({key[0] for key in one | other if _part(one[key], other[key], until_ns)})


def _part(one: Sequence[tuple[float, object]], other: Sequence[tuple[float, object]], until_ns: int) -> bool:
    """Whether two lists of times and values have other values up to here. After it, one can have more than the other."""
    for first, second in zip_longest(one, other):
        if first is None or second is None or first[1] != second[1]:
            return min(item[0] for item in (first, second) if item) < until_ns
    return False


def verdicts(closure: Closure) -> list[str]:
    return [check["status"] for check in checks(closure)]


@dataclass(frozen=True)
class _Judged:
    """What stays of a solution without its samples."""

    found: list[dict]

    def checks(self) -> list[dict]:
        return self.found


def _without_samples(closure: Closure, supply: dict) -> Closure:
    seen = closure.observation
    view = seen.view
    starts = view._spell_starts
    if view.waves is not None:
        try:
            from .validity import spells_below_range

            starts = tuple((start, next((i for i, (a, b) in enumerate(view.on) if a * NS - 1 < start <= b * NS), None))
                           for start, _ in spells_below_range(supply, view))
        except Exception:  # noqa: BLE001 - missing additive evidence must not affect the verdict
            starts = ()
    return replace(closure, observation=replace(seen, solution=_Judged(checks(closure)), times=(),
                                                view=replace(view, waves=None, _spell_starts=starts)))


@dataclass(frozen=True)
class _MovedSolve:
    adapter: Circuit
    window: _Window
    closure: Closure
    supply: dict

    def solve(self) -> tuple[Observation, tuple]:
        records: SimpleQueue = SimpleQueue()
        circuit = _CheckedCircuit(self.adapter, self.window, records)
        after = _without_samples(_solved(circuit, self.closure), self.supply)
        return after.observation, records.get_nowait()


def _work_moved(order: tuple[int, _MovedSolve]) -> tuple[Observation, tuple] | ValueError:
    _, move = order
    try:
        return move.solve()
    except (IncompleteObservation, SolverFailure) as error:
        return error
    except ValueError as error:
        return ValueError(str(error))


def lasting_resets(run: GuestRun, slack_ns: float) -> list[tuple]:
    """The resets without those so shortly before the chip switches off that they may as well not have happened."""
    offs = [reset.at_ns for reset in run.resets if reset.origin == ENABLE]
    return [reset.state for reset in run.resets
            if reset.origin == ENABLE or not any(0 <= off_ns - reset.at_ns <= slack_ns for off_ns in offs)]


class CountedGuest:
    """Counts the runs of a guest, and answers a history it has already run from memory unless told to run it again.

    Several loops can ask at the same time. One that asks for a history that is being run waits for it.
    """

    def __init__(self, guest: Guest):
        self._guest, self._known = guest, {}
        self._certified: dict[tuple[InputEvent, ...], GuestRun] = {}
        self.idle, self.doubts = guest.idle, guest.doubts
        self.runs = 0
        self.fresh = True
        self._books = Lock()
        self._running: dict[tuple[InputEvent, ...], Lock] = {}

    def run(self, inputs: tuple[InputEvent, ...]) -> GuestRun:
        with self._books:
            running = self._running.setdefault(inputs, Lock())
        with running:
            with self._books:
                if not self.fresh and inputs in self._known:
                    return self._known[inputs]
                self.runs += 1
            found = self._guest.run(inputs)
            with self._books:
                self._known[inputs] = found
            return found

    def replay(self, inputs: tuple[InputEvent, ...]) -> GuestRun:
        """Replay exact inputs for a witness, without using speculative close-loop cache entries."""
        if inputs not in self._certified:
            self.runs += 1
            self._certified[inputs] = self._guest.run(inputs)
        return self._certified[inputs]

    def snapshot(self) -> tuple[set[tuple[InputEvent, ...]], int]:
        with self._books:
            return set(self._known), self.runs

    def restore(self, known_before: set[tuple[InputEvent, ...]], runs_before: int,
                batches: Sequence[Sequence[tuple[tuple[InputEvent, ...], bool]]]) -> None:
        seen = set(known_before)
        runs = runs_before
        for batch in batches:
            for inputs, ok in batch:
                if inputs not in seen:
                    runs += 1
                    if ok:
                        seen.add(inputs)
        with self._books:
            for key in [*self._known]:
                if key not in seen:
                    del self._known[key]
            self.runs = runs


@dataclass
class _SiblingGuest:
    """Records one sibling's guest requests so an aborted batch leaves the guest count as serial execution would."""

    guest: CountedGuest
    calls: list[tuple[tuple[InputEvent, ...], bool]]

    @property
    def idle(self) -> GuestRun:
        return self.guest.idle

    def doubts(self, inputs: tuple[InputEvent, ...], observation: Observation) -> list[Doubt]:
        return self.guest.doubts(inputs, observation)

    def run(self, inputs: tuple[InputEvent, ...]) -> GuestRun:
        ok = False
        try:
            found = self.guest.run(inputs)
            ok = True
            return found
        finally:
            self.calls.append((inputs, ok))


@dataclass(frozen=True)
class Comparison:
    """A loop held against the nominal one, and why it does not confirm it. Without a closure one of its sides failed."""

    variant: Variant
    problem: str | None = None
    from_s: float = 0.0
    closure: Closure | None = None
    circuit: Circuit | None = None
    same_checks: bool = False
    same_resets: bool = False
    input_shifts: list[int] | None = None
    pad_shifts: list[int] | None = None

    @property
    def finished(self) -> bool:
        return self.closure is not None and self.closure.unfinished is None

    @property
    def same_events(self) -> bool:
        return self.finished and self.input_shifts is not None and self.pad_shifts is not None

    @property
    def largest_shift_s(self) -> float | None:
        return max(map(abs, (*self.input_shifts, *self.pad_shifts)), default=0) / NS if self.same_events else None

    @property
    def found_facts(self) -> frozenset[Fact]:
        """Everything that a valid chip or the solver's error can settle in more than one way in this loop."""
        return self.closure.observation.view.uncertain if self.finished else frozenset()

    @property
    def open_facts(self) -> list[Fact]:
        """What nothing settles in this loop, always in the same order."""
        return sorted((fact for fact in self.found_facts if fact not in self.variant.settled), key=str)


Attempt = tuple[Circuit | None, Closure | ValueError]  # A loop, or why there is none.

# The samples of one solution can take tens of megabytes, and a loop with two boots has over a hundred states of its unknown
# pads. So this many solutions are made and judged at a time. It does not follow the number of solvers, because the search ends
# with the first of these batches that has a problem, and the report has to be the same.
AT_A_TIME = 16


class Loops:
    """Closes loops, holds them against the nominal one, and collects the reasons why its result does not hold."""

    def __init__(self, setup: Setup, horizon_s: float):
        self.coupling, self.horizon_s, self._new_circuit = setup.coupling, horizon_s, setup.circuit_for
        self.corner = setup.corner if isinstance(setup, BenchSetup) else None
        self._observations = SimpleQueue()
        self._pool: ThreadPoolExecutor | None = None
        self.moved_crew: Crew | None = None
        tolerance_s = self.coupling["tolerance_s"]
        self._window = _Window(horizon_s, matters_until_s(tolerance_s, horizon_s), loop_ends_s(tolerance_s, horizon_s))
        self.limits = limits(setup.coupling, horizon_s)
        # A chip may take its time to notice a low enable, and may reset itself in that time. Then the enable resets it anyway.
        notices_s = setup.coupling.get("enable", {}).get("minimum_low_s", 0.0)
        self._lost_ns = 2 * self.limits.tolerance_ns + notices_s * NS
        self.guest = CountedGuest(setup.guest)
        self.count = self.solves = self.moved = 0
        self.compared: list[Comparison] = []
        self.repeats: list[Comparison] = []
        self.assumed: list[Assumed] = []
        self._reasons: dict[str, float] = {}
        self.additional_distances: list[Doubt] = []
        self.unmatched_events: list[Doubt] = []
        circuit = self.circuit_for(NOMINAL)
        self.nominal = Comparison(NOMINAL, closure=self.close(circuit), circuit=circuit)
        # A verifying loop only has to report the doubts that are not already a reason against the nominal one.
        self._known = {doubt.text for doubt in self.doubts(self.nominal.closure)} if self.nominal.finished else set()

    @property
    def rests(self) -> list[Comparison]:
        """Every loop on which the verdict rests. The finer solver's own loop is none: it measures the error of these."""
        return [self.nominal, *self.repeats, *(item for item in self.compared if not item.variant.refined)]

    @property
    def reasons(self) -> list[dict]:
        """Why the result does not hold, the earliest first."""
        return [{"time_s": time_s, "text": text} for text, time_s in sorted(self._reasons.items(), key=lambda item: item[1])]

    def add(self, time_s: float, text: str) -> None:
        """A reason against the result, and the earliest time from which it matters."""
        self._reasons[text] = min(time_s, self._reasons.get(text, math.inf))

    # Runs

    @contextmanager
    def shared_pool(self) -> Iterator[None]:
        """Keep this corner's workers alive across verification and collect all of them at its end."""
        if self._pool is not None or self.moved_crew is not None:
            yield
            return
        width = self.coupling["budget"]["solvers"]
        with ExitStack() as pools:
            try:
                if width > 1:
                    pool = self._pool = ThreadPoolExecutor(width)
                    pools.callback(pool.shutdown, wait=True, cancel_futures=True)
                if self.corner is not None:
                    # Moved pads change the deck's inputs, not the set of compiled models.
                    solution = self.nominal.closure.solution
                    if not ngspice.check_request(solution.compiled, solution.bench):
                        self.moved_crew = pools.enter_context(Crew(_work_moved, width, _MOVED_LIMIT_S))
                yield
            finally:
                self._pool = self.moved_crew = None

    @contextmanager
    def executor(self, limit: int) -> Iterator[ThreadPoolExecutor | None]:
        """A worker pool up to the declared solver limit, reusing the corner pool when open."""
        width = min(self.coupling["budget"]["solvers"], limit)
        if width < 2:
            yield None
            return
        if self._pool is not None:
            yield self._pool
            return
        pool = ThreadPoolExecutor(width)
        try:
            yield pool
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    def coverage(self) -> dict | None:
        """Reduce per-solve receipts once, after the workers have joined. No samples or worker counters are shared."""
        count = initial = 0
        first_s = gap_s = 0.0
        last_s = math.inf
        while not self._observations.empty():
            start, end, gap, credible = self._observations.get_nowait()
            if not credible:
                self.add(0.0, "refinement needs a credible configured maximum step for every observation")
                return None
            count += 1
            initial += start > 0
            first_s, last_s, gap_s = max(first_s, start), min(last_s, end), max(gap_s, gap)
        if count != self.solves and not self._reasons:
            self.add(0.0, "refinement did not verify every requested observation")
            return None
        return {"verified_observations": count, "expected_end_s": self._window.end_s, "earliest_end_s": last_s,
                "latest_start_s": first_s, "initial_intervals": initial, "largest_gap_s": gap_s}

    def circuit_for(self, variant: Variant, near: Circuit | None = None) -> _CheckedCircuit:
        """A circuit that looks for abrupt events where a similar one found them."""
        circuit = _CheckedCircuit(self._new_circuit(variant), self._window, self._observations)
        if near:
            circuit.follow(near)
        return circuit

    def close(self, circuit: Circuit) -> Closure:
        """Close the loop from the start."""
        return self._counted(close(self.guest, circuit, self.limits))

    def _counted(self, closure: Closure) -> Closure:
        self.count += 1
        self.solves += closure.rounds
        return closure

    def solve(self, circuit: Circuit, closure: Closure) -> Closure:
        """The same histories with the solution of another circuit, or of the same one again."""
        self.solves += 1
        return _solved(circuit, closure)

    def compare(self, variants: Iterable[Variant], base: Comparison | None = None) -> list[Comparison]:
        """Close the loop in other ways, each from the start or from a loop that is probably near."""
        items, start = [*variants], base.closure if base else None
        if min(self.coupling["budget"]["solvers"], len(items)) < 2 or self.guest.fresh:
            attempts = [self._attempt(
                variant, base, lambda circuit: close(self.guest, circuit, self.limits, start)) for variant in items]
        else:
            attempts = self._compare_concurrent(items, base, start)
        compared = []
        for variant, (circuit, result) in zip(items, attempts, strict=True):
            if not isinstance(result, ValueError):
                result = self._counted(result)
                if result.unfinished is None and any(isinstance(fact, Triple) for fact in variant.settled):
                    result = self._replay_triple(result)
            compared.append(self._held(variant, (circuit, result), lambda closure, variant=variant: self._contradicts(variant, closure)))
        return compared

    def _replay_triple(self, closure: Closure) -> Closure | ValueError:
        """Do not credit a placement from tolerated shifts or a speculative guest history."""
        if (closure.guest_runs + 1) * self.limits.ends_ns > self.limits.emulated_ns:
            return GuestFailure("the emulated time budget is exhausted before replaying the three changes")
        inputs = closure.observation.events
        if len(inputs) > self.limits.events:
            return GuestFailure("the exact three-change replay exceeds the input event budget")
        try:
            run = self.guest.replay(inputs)
        except GuestFailure as error:
            return error
        if (run.pads, run.resets) != (closure.run.pads, closure.run.resets):
            return HistoryChanged("the exact three-change replay changes what the guest does")
        return replace(closure, inputs=inputs, run=run)

    def _compare_concurrent(self, items: Sequence[Variant], base: Comparison | None, start: Closure | None) -> list[Attempt]:
        known_before, runs_before = self.guest.snapshot()
        calls: list[list[tuple[tuple[InputEvent, ...], bool]]] = [[] for _ in items]
        return self._side_by_side(
            lambda index: self._attempt(
                items[index], base, lambda circuit: close(_SiblingGuest(self.guest, calls[index]), circuit, self.limits, start)
            ),
            range(len(items)),
            on_abort=lambda failed_at: self.guest.restore(known_before, runs_before, calls[:failed_at + 1]),
        )

    def disturb(self, variants: Iterable[Variant], base: Comparison) -> list[Comparison]:
        """Change the circuit under a closed loop. The chip must not see anything of it, so it does the same."""
        variants = [*variants]
        self.solves += len(variants)
        attempts = self._side_by_side(lambda variant: self._attempt(
            variant, base, lambda circuit: _solved(circuit, base.closure)), variants)
        return [self._held(variant, attempt, lambda closure: self._disturbed(closure, base.closure))
                for variant, attempt in zip(variants, attempts, strict=True)]

    def solve_moved(self, item: Comparison, variant: Variant) -> tuple[Closure, tuple]:
        """Solve one moved-pad variant off the main receipt queue and drop its samples at once."""
        observation, receipt = self.move_order(item, variant).solve()
        return replace(item.closure, observation=observation), receipt

    def move_order(self, item: Comparison, variant: Variant) -> _MovedSolve:
        """Prepare the new circuit in place, so its predecessor's samples never cross into a worker."""
        circuit = self._new_circuit(variant)
        if item.circuit:
            circuit.follow(item.circuit.adapter)
        return _MovedSolve(circuit, self._window, replace(item.closure, observation=Observation(())), self.coupling["supply"])

    def commit_moved(self, receipts: Iterable[tuple], count: int) -> None:
        """Account for a committed batch of moved-pad solves."""
        self.solves += count
        self.moved += count
        for receipt in receipts:
            self._observations.put(receipt)

    def put_away(self, items: Sequence[Comparison], *, bases: bool) -> list[Comparison]:
        """Give up the samples of the last loops, which are judged. What the books and the report need of them stays.

        Others can only start from them if their circuits stay as well.
        """
        kept = [item if item.closure is None else replace(item, closure=_without_samples(item.closure, self.coupling["supply"]), circuit=item.circuit if bases else None)
                for item in items]
        self.compared[len(self.compared) - len(items):] = kept
        return kept

    def boundary(self, variant: Variant) -> ChipBoundary:
        """The chip as its circuits see it."""
        return ChipBoundary(self.coupling, self.horizon_s, variant)

    def _side_by_side[A, B](self, work: Callable[[A], B], items: Sequence[A],
                            on_abort: Callable[[int], None] | None = None) -> list[B]:
        """Loops or solutions that do not depend on each other, as many at the same time as the declaration allows."""
        width = min(self.coupling["budget"]["solvers"], len(items))
        if width < 2:
            return [work(item) for item in items]
        results: list[B | None] = [None] * len(items)
        active: dict[Future[B], int] = {}
        next_index = 0
        failure: tuple[int, Exception] | None = None
        with self.executor(len(items)) as pool:
            assert pool is not None
            while next_index < width:
                active[pool.submit(work, items[next_index])] = next_index
                next_index += 1
            while active:
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                for future in done:
                    index = active.pop(future)
                    try:
                        results[index] = future.result()
                    except Exception as error:  # noqa: BLE001 - re-raised in declaration order
                        if failure is None or index < failure[0]:
                            failure = (index, error)
                while failure is None and next_index < len(items) and len(active) < width:
                    active[pool.submit(work, items[next_index])] = next_index
                    next_index += 1
        if failure is not None:
            if on_abort is not None:
                on_abort(failure[0])
            raise failure[1]
        return results  # type: ignore[return-value]

    def _attempt(self, variant: Variant, base: Comparison | None, run: Callable[[Circuit], Closure]) -> Attempt:
        try:
            circuit = self.circuit_for(variant, base.circuit if base else None)
            return circuit, run(circuit)
        except (SolverFailure, GuestFailure, HistoryChanged) as error:
            return None, error

    def _held(self, variant: Variant, attempt: Attempt, problem: Callable[[Closure], str | None]) -> Comparison:
        """Hold a loop against the nominal one."""
        nominal, (circuit, closure) = self.nominal.closure, attempt
        if isinstance(closure, ValueError):
            found = Comparison(variant, f"failed: {closure}")
        else:
            new = [] if closure.unfinished else self.new_doubts(closure)
            parting = first_difference(nominal.inputs, closure.observation.events, self.limits.tolerance_ns)
            times = [doubt.start_s for doubt in new] + ([parting.at_ns / NS] if parting else [])
            why = f"did not finish: {closure.unfinished}" if closure.unfinished else f"raises a new doubt: {new[0].text}" if new else None
            lost_triples = [fact for fact, order in variant.settled.items() if isinstance(fact, Triple)
                            and not enacts_triple(closure, fact, order, self.limits.tolerance_ns / NS)]
            if lost_triples:
                times += [fact.at_s for fact in lost_triples]
            found = Comparison(
                variant, why or ("did not jointly place all three changes" if lost_triples else problem(closure)), min(times, default=0.0), closure, circuit,
                same_checks=verdicts(closure) == verdicts(nominal), same_resets=self._same_resets(closure),
                input_shifts=self._moves(closure)[0], pad_shifts=self._moves(closure)[1])
        self.compared.append(found)
        return found

    # Judgement

    def _same_resets(self, closure: Closure) -> bool:
        return lasting_resets(closure.shown, self._lost_ns) == lasting_resets(self.nominal.closure.shown, self._lost_ns)

    def _contradicts(self, variant: Variant, closure: Closure) -> str | None:
        """Why a loop does not confirm the conclusion: the checks, or without any checks the events."""
        nominal = self.nominal.closure
        ordered = any(isinstance(fact, Pair | Triple) for fact in variant.settled)
        if ordered and first_disorder(closure.inputs, closure.observation.events, math.inf):
            return "did not take this order"
        if verdicts(closure) != verdicts(nominal) or not (verdicts(nominal) or self._same_events(closure)):
            return "leads to another conclusion"
        return None if self._same_resets(closure) else "resets the chip in another way"

    def _same_events(self, closure: Closure) -> bool:
        return None not in self._moves(closure)

    def _moves(self, closure: Closure) -> tuple[list[int] | None, list[int] | None]:
        """How far the inputs and the pads of a loop moved against the nominal one."""
        nominal, until_ns = self.nominal.closure, self.limits.until_ns
        return shifts(nominal.inputs, closure.observation.events, until_ns), shifts(nominal.run.pads, closure.run.pads, until_ns)

    def _disturbed(self, closure: Closure, base: Closure) -> str | None:
        """Why the chip, or a check, notices another circuit under the same outputs."""
        old, new = base.observation, closure.observation
        parting = first_difference(old.events, new.events, self.limits.tolerance_ns)
        if parting and parting.at_ns < self.limits.until_ns or first_disorder(old.events, new.events, math.inf):
            return "changes what the chip sees at its inputs"
        opened = new.view.uncertain - old.view.uncertain
        if opened:
            return f"leaves {listed(opened)} open"
        return None if verdicts(closure) == verdicts(base) else "leads to another conclusion"

    def doubts(self, closure: Closure) -> list[Doubt]:
        """What nobody can vouch for in this run. What the declaration assumes about it is kept for the report."""
        own = self.guest.doubts(closure.inputs, closure.observation)
        found, assumed = problems(self.coupling, closure.run, closure.observation, own)
        self.assumed += assumed
        return found

    def new_doubts(self, closure: Closure) -> list[Doubt]:
        """The doubts that the nominal loop does not have. Of its own ones only an earlier time is new."""
        found = self.doubts(closure)
        for doubt in found:
            if doubt.text in self._known:
                self.add(doubt.start_s, doubt.text)
        return [doubt for doubt in found if doubt.text not in self._known]

    def add_doubts(self, who: str, doubts: Iterable[Doubt]) -> None:
        for doubt in doubts:
            self.add(doubt.start_s, f"{who} raises a new doubt: {doubt.text}")

    def judge(self, compared: Sequence[Comparison], who: str | None = None) -> None:
        """One reason for every kind of problem, from the earliest time at which a loop with it parts from the nominal one."""
        found = defaultdict(list)
        for item in compared:
            if item.problem:
                found[item.problem].append(item)
        for problem, items in found.items():
            others = f" ({len(items)} of {len(compared)} loops with other valid outcomes)" if len(items) > 1 else ""
            self.add(min(item.from_s for item in items), f"{who or f'the loop with {items[0].variant.name}'} {problem}{others}")
