"""The loops of one corner: the nominal one, the others that are held against it, and the reasons against its result."""

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from .history import (
    ENABLE,
    NS,
    Doubt,
    GuestRun,
    InputEvent,
    Observation,
    first_difference,
    history_digest,
    shifts,
)
from .locate import SolverFailure
from .loop import (
    Circuit,
    Closure,
    Guest,
    GuestFailure,
    HistoryChanged,
    Limits,
    close,
)
from .validity import problems
from .variants import NOMINAL, Variant


@dataclass(frozen=True)
class Setup:
    """What the loops of one corner need."""

    coupling: dict
    guest: Guest
    circuit_for: Callable[[Variant], Circuit]


def limits(coupling: dict, horizon_s: float) -> Limits:
    """The declared budget of one closed loop."""
    budget = coupling["budget"]
    return Limits(horizon_ns=round(horizon_s * NS), tolerance_ns=coupling["tolerance_s"] * NS, rounds=budget["rounds"],
                  events=budget["events"], emulated_ns=round(budget["emulated_s"] * NS))


def digest(closure: Closure) -> str:
    return history_digest(closure.inputs, closure.run.pads, closure.run.resets)


def checks(closure: Closure) -> list[dict]:
    return closure.observation.solution.checks()


def lasting_resets(run: GuestRun, slack_ns: float) -> list[tuple]:
    """The resets without those so shortly before the chip switches off that they may as well not have happened."""
    offs = [reset.at_ns for reset in run.resets if reset.origin == ENABLE]
    return [reset.state for reset in run.resets
            if reset.origin == ENABLE or not any(0 <= off_ns - reset.at_ns <= slack_ns for off_ns in offs)]


class CountedGuest:
    """Counts the runs of a guest, and answers a history it has already run from memory unless told to run it again."""

    def __init__(self, guest: Guest):
        self._guest, self._known = guest, {}
        self.idle = guest.idle
        self.runs = 0
        self.fresh = True

    def run(self, inputs: tuple[InputEvent, ...]) -> GuestRun:
        if self.fresh or inputs not in self._known:
            self.runs += 1
            self._known[inputs] = self._guest.run(inputs)
        return self._known[inputs]


@dataclass
class Comparison:
    """A verifying loop against the nominal one. It has no closure if one of the two sides failed."""

    variant: Variant
    failure: str | None = None
    closure: Closure | None = None
    circuit: Circuit | None = None
    same_checks: bool = False
    same_resets: bool = False
    input_shifts: list[int] | None = None
    pad_shifts: list[int] | None = None
    new_doubts: list[Doubt] = field(default_factory=list)

    @property
    def finished(self) -> bool:
        return self.closure is not None and self.closure.unfinished is None

    @property
    def same_events(self) -> bool:
        return self.finished and self.input_shifts is not None and self.pad_shifts is not None

    @property
    def problem(self) -> str | None:
        """Why the loop does not confirm the conclusion: the checks, or without any checks the order of the events."""
        if self.closure is None:
            return f"failed: {self.failure}"
        if self.closure.unfinished:
            return f"did not finish: {self.closure.unfinished}"
        if self.new_doubts:
            return f"raises a new doubt: {self.new_doubts[0].text}"
        if not (self.same_checks if checks(self.closure) else self.same_events):
            return "leads to another conclusion"
        return None if self.same_resets else "resets the chip in another way"

    @property
    def largest_shift_s(self) -> float | None:
        if not self.same_events:
            return None
        return max(map(abs, (*self.input_shifts, *self.pad_shifts)), default=0) / NS


class Loops:
    """Closes loops, holds them against the nominal one, and collects the reasons why its result does not hold."""

    def __init__(self, setup: Setup, horizon_s: float):
        self.coupling, self.horizon_s, self._new_circuit = setup.coupling, horizon_s, setup.circuit_for
        self.limits = limits(setup.coupling, horizon_s)
        self.guest = CountedGuest(setup.guest)
        self.count = self.solves = 0
        self.reasons: list[dict] = []
        self.compared: list[Comparison] = []
        self.circuit = self.circuit_for(NOMINAL)
        self.nominal = self.close(self.circuit)

    @property
    def slack_ns(self) -> float:
        """Two event times can each be off by the tolerance."""
        return 2 * self.limits.tolerance_ns

    def add(self, time_s: float, text: str) -> None:
        """A reason against the result, and the time from which it matters. The same reason counts once."""
        reason = {"time_s": time_s, "text": text}
        if reason not in self.reasons:
            self.reasons.append(reason)

    # Runs

    def circuit_for(self, variant: Variant, near: Circuit | None = None) -> Circuit:
        """A circuit that looks for abrupt events where a similar one found them."""
        circuit = self._new_circuit(variant)
        if near:
            circuit.follow(near)
        return circuit

    def close(self, circuit: Circuit, start: Closure | None = None) -> Closure:
        closure = close(self.guest, circuit, self.limits, start)
        self.count += 1
        self.solves += closure.rounds
        return closure

    def solve(self, circuit: Circuit, run: GuestRun) -> Observation:
        self.solves += 1
        return circuit.solve(run, self.nominal.inputs)

    def compare(self, variant: Variant, base: Comparison | None = None) -> Comparison:
        """Close the loop another way, from the start or from a loop that is probably near."""
        self.compared.append(self._comparison(variant, base))
        return self.compared[-1]

    def _comparison(self, variant: Variant, base: Comparison | None) -> Comparison:
        try:
            circuit = self.circuit_for(variant, base.circuit if base else None)
            closure = self.close(circuit, base.closure if base else None)
        except (SolverFailure, GuestFailure, HistoryChanged) as error:
            return Comparison(variant, str(error))
        nominal = self.nominal
        return Comparison(
            variant, None, closure, circuit,
            same_checks=[item["status"] for item in checks(closure)] == [item["status"] for item in checks(nominal)],
            same_resets=lasting_resets(closure.run, self.slack_ns) == lasting_resets(nominal.run, self.slack_ns),
            input_shifts=shifts(nominal.inputs, closure.observation.events),
            pad_shifts=shifts(nominal.run.pads, closure.run.pads),
            new_doubts=self.new_doubts(closure.run, closure.observation))

    # Judgement

    def doubts(self, run: GuestRun, observation: Observation, *, late_ns: float = 0.0) -> list[Doubt]:
        return problems(self.coupling, run, observation, self.horizon_s, late_ns=late_ns)

    def new_doubts(self, run: GuestRun, observation: Observation, *, late_ns: float = 0.0) -> list[Doubt]:
        """The doubts of a run that verifies, without those that already are a reason against the nominal loop."""
        known = {doubt.text for doubt in self.doubts(self.nominal.run, self.nominal.observation)}
        return [doubt for doubt in self.doubts(run, observation, late_ns=late_ns) if doubt.text not in known]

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
            named = who or f"the loop with {items[0].variant.name}"
            others = f" ({len(items)} of {len(compared)} loops with other valid outcomes)" if len(items) > 1 else ""
            self.add(min(self._parting_s(item) for item in items), f"{named} {problem}{others}")

    def _parting_s(self, item: Comparison) -> float:
        if item.closure is None:
            return 0.0
        difference = first_difference(self.nominal.inputs, item.closure.inputs, self.limits.tolerance_ns)
        times = [doubt.start_s for doubt in item.new_doubts] + ([difference.at_ns / NS] if difference else [])
        return min(times, default=0.0)
