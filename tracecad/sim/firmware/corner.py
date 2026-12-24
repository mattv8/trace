"""The loops of one corner: the nominal one, the others that are held against it, and the reasons against its result."""

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace

from .history import (
    ENABLE,
    NS,
    Doubt,
    GuestRun,
    InputEvent,
    first_difference,
    first_disorder,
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
from .validity import Assumed, problems
from .variants import NOMINAL, Fact, Pair, Variant, listed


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


def verdicts(closure: Closure) -> list[str]:
    return [check["status"] for check in checks(closure)]


def lasting_resets(run: GuestRun, slack_ns: float) -> list[tuple]:
    """The resets without those so shortly before the chip switches off that they may as well not have happened."""
    offs = [reset.at_ns for reset in run.resets if reset.origin == ENABLE]
    return [reset.state for reset in run.resets
            if reset.origin == ENABLE or not any(0 <= off_ns - reset.at_ns <= slack_ns for off_ns in offs)]


class CountedGuest:
    """Counts the runs of a guest, and answers a history it has already run from memory unless told to run it again."""

    def __init__(self, guest: Guest):
        self._guest, self._known = guest, {}
        self.idle, self.doubts = guest.idle, guest.doubts
        self.runs = 0
        self.fresh = True

    def run(self, inputs: tuple[InputEvent, ...]) -> GuestRun:
        if self.fresh or inputs not in self._known:
            self.runs += 1
            self._known[inputs] = self._guest.run(inputs)
        return self._known[inputs]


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
    def open_facts(self) -> list[Fact]:
        """What nothing settles in this loop, always in the same order."""
        uncertain = self.closure.observation.view.uncertain if self.finished else ()
        return sorted((fact for fact in uncertain if fact not in self.variant.settled), key=str)


class Loops:
    """Closes loops, holds them against the nominal one, and collects the reasons why its result does not hold."""

    def __init__(self, setup: Setup, horizon_s: float):
        self.coupling, self.horizon_s, self._new_circuit = setup.coupling, horizon_s, setup.circuit_for
        self.limits = limits(setup.coupling, horizon_s)
        self.guest = CountedGuest(setup.guest)
        self.count = self.solves = 0
        self.compared: list[Comparison] = []
        self.assumed: list[Assumed] = []
        self._reasons: dict[str, float] = {}
        circuit = self.circuit_for(NOMINAL)
        self.nominal = Comparison(NOMINAL, closure=self.close(circuit), circuit=circuit)
        # A verifying loop only has to report the doubts that are not already a reason against the nominal one.
        self._known = {doubt.text for doubt in self.doubts(self.nominal.closure)} if self.nominal.finished else set()

    @property
    def reasons(self) -> list[dict]:
        """Why the result does not hold, the earliest first."""
        return [{"time_s": time_s, "text": text} for text, time_s in sorted(self._reasons.items(), key=lambda item: item[1])]

    def add(self, time_s: float, text: str) -> None:
        """A reason against the result, and the earliest time from which it matters."""
        self._reasons[text] = min(time_s, self._reasons.get(text, math.inf))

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

    def solve(self, circuit: Circuit, closure: Closure) -> Closure:
        """The same histories with another solution of the circuit."""
        self.solves += 1
        return replace(closure, observation=circuit.solve(closure.run, closure.inputs))

    def compare(self, variant: Variant, base: Comparison | None = None) -> Comparison:
        """Close the loop another way, from the start or from a loop that is probably near."""
        return self._compared(variant, base, lambda circuit: self.close(circuit, base.closure if base else None),
                              lambda closure: self._contradicts(variant, closure))

    def disturb(self, variant: Variant, base: Comparison) -> Comparison:
        """Change the circuit under a closed loop. The chip must not see anything of it, so it does the same."""
        return self._compared(variant, base, lambda circuit: self.solve(circuit, base.closure),
                              lambda closure: self._disturbed(closure, base.closure))

    def _compared(self, variant: Variant, base: Comparison | None, run: Callable[[Circuit], Closure],
                  problem: Callable[[Closure], str | None]) -> Comparison:
        nominal = self.nominal.closure
        try:
            circuit = self.circuit_for(variant, base.circuit if base else None)
            closure = run(circuit)
        except (SolverFailure, GuestFailure, HistoryChanged) as error:
            found = Comparison(variant, f"failed: {error}")
        else:
            new = [] if closure.unfinished else self.new_doubts(closure)
            parting = first_difference(nominal.inputs, closure.observation.events, self.limits.tolerance_ns)
            times = [doubt.start_s for doubt in new] + ([parting.at_ns / NS] if parting else [])
            why = f"did not finish: {closure.unfinished}" if closure.unfinished else f"raises a new doubt: {new[0].text}" if new else None
            found = Comparison(
                variant, why or problem(closure), min(times, default=0.0), closure, circuit,
                same_checks=verdicts(closure) == verdicts(nominal), same_resets=self._same_resets(closure),
                input_shifts=shifts(nominal.inputs, closure.observation.events), pad_shifts=shifts(nominal.run.pads, closure.run.pads))
        self.compared.append(found)
        return found

    # Judgement

    def _same_resets(self, closure: Closure) -> bool:
        slack_ns = 2 * self.limits.tolerance_ns
        return lasting_resets(closure.run, slack_ns) == lasting_resets(self.nominal.closure.run, slack_ns)

    def _contradicts(self, variant: Variant, closure: Closure) -> str | None:
        """Why a loop does not confirm the conclusion: the checks, or without any checks the events."""
        nominal = self.nominal.closure
        ordered = any(isinstance(fact, Pair) for fact in variant.settled)
        if ordered and first_disorder(closure.inputs, closure.observation.events, math.inf):
            return "did not take this order"
        if verdicts(closure) != verdicts(nominal) or not (verdicts(nominal) or self._same_events(closure)):
            return "leads to another conclusion"
        return None if self._same_resets(closure) else "resets the chip in another way"

    def _same_events(self, closure: Closure) -> bool:
        nominal = self.nominal.closure
        return None not in (shifts(nominal.inputs, closure.observation.events), shifts(nominal.run.pads, closure.run.pads))

    def _disturbed(self, closure: Closure, base: Closure) -> str | None:
        """Why the chip, or a check, notices another circuit under the same outputs."""
        old, new = base.observation, closure.observation
        if first_difference(old.events, new.events, self.limits.tolerance_ns) or first_disorder(old.events, new.events, math.inf):
            return "changes what the chip sees at its inputs"
        opened = new.view.uncertain - old.view.uncertain
        if opened:
            return f"leaves {listed(opened)} open"
        return None if verdicts(closure) == verdicts(base) else "leads to another conclusion"

    def doubts(self, closure: Closure) -> list[Doubt]:
        """What nobody can vouch for in this run. What the declaration assumes about it is kept for the report."""
        own = self.guest.doubts(closure.inputs, closure.observation)
        found, assumed = problems(self.coupling, closure.run, closure.observation, own, self.horizon_s)
        self.assumed += assumed
        return found

    def new_doubts(self, closure: Closure) -> list[Doubt]:
        return [doubt for doubt in self.doubts(closure) if doubt.text not in self._known]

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
