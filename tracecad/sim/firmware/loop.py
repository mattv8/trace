"""Close the loop between two deterministic, causal simulators over complete event histories.

A guest maps its whole input history to its outputs, a circuit maps those outputs to
the input events they cause. Every round runs both from time zero. The first time at
which the observed inputs differ from the ones the guest was given is exact, because
both sides were right up to that time. Everything before it is frozen, the event
observed there is added, and the loop is closed when a round finds no difference,
neither in time nor in order. There is no sampling step and no added latency.
"""

import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from .history import (
    NS,
    Difference,
    Doubt,
    GuestRun,
    InputEvent,
    Observation,
    first_difference,
    first_disorder,
    in_time,
    shifts,
)

# Share of the tolerance that the moves nobody followed should add up to at most.
_SETTLED = 0.1


class GuestFailure(ValueError):
    """The guest could not run an input history to its end."""


class HistoryChanged(ValueError):
    """A replay contradicts what it already showed, so it is not deterministic and causal."""


class Inconsistent(RuntimeError):
    """A solution does not belong to the loop it stands beside. That is an error of this engine and never a verdict."""


class Guest(Protocol):
    idle: GuestRun  # Before anything is applied: every pad in its reset state.

    def run(self, inputs: tuple[InputEvent, ...]) -> GuestRun:
        """What the firmware does until the loop ends, which is after the end of the run."""

    def doubts(self, inputs: tuple[InputEvent, ...], observation: Observation) -> list[Doubt]:
        """What the adapter knows about the chip and its emulator does not see."""


class Circuit(Protocol):
    @property
    def max_step_s(self) -> float:
        """Configured upper limit on integration steps, independent of adaptive sampling."""
        ...

    def solve(self, run: GuestRun, inputs: tuple[InputEvent, ...]) -> Observation: ...

    def follow(self, other: "Circuit") -> None: ...


@dataclass(frozen=True)
class SampleSupport:
    """An adapter can account for an initial interval from its circuit and add known jig edges to the view.

    Neither the clipped solution nor the first voltage sample can establish what happened before sampling.
    """

    initial_until_s: float = 0.0
    jig_s: frozenset[float] = frozenset()


@dataclass(frozen=True)
class Limits:
    """The run ends at horizon_ns, and the loop at ends_ns. Two loops are compared until_ns: later events cannot belong to the run,
    and can be missing where the loop ends."""

    horizon_ns: int
    until_ns: int
    ends_ns: int
    tolerance_ns: float
    rounds: int
    events: int
    emulated_ns: int


@dataclass(frozen=True)
class Closure:
    """The last round. The two histories agree before agreed_ns; unfinished names the exhausted budget.

    Every round solves the circuit once; guest_runs also counts guesses the guest could not run. left_ns are the moves of the
    events, added up, that the guest was not told any more.
    """

    inputs: tuple[InputEvent, ...]
    run: GuestRun
    observation: Observation
    rounds: int
    guest_runs: int
    agreed_ns: int
    horizon_ns: int
    unfinished: str | None = None
    left_ns: int = 0
    _followable: bool = False

    @property
    def shown(self) -> GuestRun:
        """What the firmware does up to the end of the run."""
        pads, resets = ([event for event in events if event.at_ns < self.horizon_ns] for events in (self.run.pads, self.run.resets))
        return replace(self.run, pads=tuple(pads), resets=tuple(resets))

    @property
    def shown_inputs(self) -> tuple[InputEvent, ...]:
        """What the chip sees up to the end of the run."""
        return tuple(event for event in self.inputs if event.at_ns < self.horizon_ns)

    @property
    def solution(self):
        """What the checks judge and the report shows: the circuit with exactly the outputs of this run, up to its end."""
        found = self.observation
        if found.pads != self.run.pads:
            raise Inconsistent("the circuit was solved with other outputs than those of the run")
        if not math.isclose(found.end_s * NS, self.horizon_ns, abs_tol=0.5):
            raise Inconsistent(f"the solution ends at {found.end_s:g} s, not with the run")
        return found.solution


def _exhausted(limits: Limits, rounds: int, events: int) -> str | None:
    if rounds >= limits.rounds:
        return f"the loop did not close within {limits.rounds} rounds"
    if events > limits.events:
        return f"more than {limits.events} input events"
    return None


def _no_time_left(limits: Limits, guest_runs: int) -> str | None:
    if (guest_runs + 1) * limits.ends_ns > limits.emulated_ns:
        return f"the emulated time budget of {limits.emulated_ns / NS:g} s is exhausted"
    return None


def _parting(sent: Sequence[InputEvent], observed: Sequence[InputEvent], tolerance_ns: float,
             ordered_ns: int) -> tuple[Difference, int] | None:
    """Where the circuit first disagrees with what the guest was told, and up to where the order of events is settled.

    Events within the tolerance can change places from round to round. Up to ordered_ns they keep the order they have.
    """
    difference = first_difference(sent, observed, tolerance_ns)
    disorder = first_disorder(sent, observed, difference.at_ns if difference else math.inf)
    if disorder and disorder[0] > ordered_ns:
        return Difference(disorder[0], True), disorder[1]
    return (difference, difference.at_ns) if difference else None


def _checked_run(guest: Guest, inputs: tuple[InputEvent, ...], previous: GuestRun, changed_ns: int,
                 tolerance_ns: float) -> GuestRun:
    """Run the guest and require the outputs it gave before its first changed input."""
    run = guest.run(inputs)
    for old, new, name in ((previous.pads, run.pads, "outputs"), (previous.resets, run.resets, "resets")):
        difference = first_difference(old, new, tolerance_ns)
        if difference is not None and difference.at_ns < changed_ns - tolerance_ns:
            raise HistoryChanged(f"the guest's {name} changed at {difference.at_ns} ns, before its first changed "
                                 f"input at {changed_ns} ns")
    return run


def _split(sent: Sequence[InputEvent], observed: Sequence[InputEvent],
           difference: Difference) -> tuple[tuple[InputEvent, ...], tuple[InputEvent, ...]]:
    """The history that is now certain, and the later events the last round suggests.

    Everything the circuit shows up to the difference is certain. An event the guest already had keeps the time it was
    told, unless that lies after the difference.
    """
    certain = [event for event in sent if event.at_ns < difference.at_ns]
    known = Counter(event.track for event in certain)
    guess = []
    for event in observed:
        if known[event.track] > 0:
            known[event.track] -= 1
        else:
            (certain if event.at_ns <= difference.at_ns else guess).append(event)
    return tuple(in_time(certain)), tuple(guess)


def _unfollowed(told: Sequence[InputEvent], observed: Sequence[InputEvent]) -> tuple[float, int]:
    """When the first event is that moved since the guest was told, and how far all of them moved together.

    Moves add up in a feedback, because each one also moves whatever the firmware answers.
    """
    moves = [(event.at_ns, abs(shift)) for event, shift in zip(told, shifts(told, observed), strict=True) if shift]
    return min((at_ns for at_ns, _ in moves), default=math.inf), sum(shift for _, shift in moves)


def follow_remaining(guest: Guest, circuit: Circuit, limits: Limits, prior: Closure,
                     solve: Callable[[Circuit, Closure], Closure]) -> Closure | None:
    """Try one more round of a small, closed remainder, without exceeding the original budget."""
    if not prior._followable or not prior.left_ns:
        return None
    inputs = prior.observation.events
    if _exhausted(limits, prior.rounds, len(inputs)) or _no_time_left(limits, prior.guest_runs):
        return None
    moved_ns, _ = _unfollowed(prior.inputs, inputs)
    run = _checked_run(guest, inputs, prior.run, moved_ns, limits.tolerance_ns)
    circuit.follow(circuit)
    trial = solve(circuit, replace(prior, inputs=inputs, run=run, rounds=prior.rounds + 1,
                                   guest_runs=prior.guest_runs + 1))
    histories = ((prior.observation.events, trial.observation.events), (prior.run.pads, trial.run.pads),
                 (prior.run.resets, trial.run.resets))
    if _parting(inputs, trial.observation.events, limits.tolerance_ns, -1) or any(
        shifts(old, new, limits.until_ns) is None or first_disorder(old, new, limits.until_ns) for old, new in histories
    ):
        raise HistoryChanged("following the remaining times gives other events")
    _, left_ns = _unfollowed(inputs, trial.observation.events)
    return replace(trial, left_ns=left_ns)


def close(guest: Guest, circuit: Circuit, limits: Limits, start: Closure | None = None) -> Closure:
    """Close the loop from the chip's reset state, or faster from another circuit's solution that is probably near.

    The tolerance is for the solver's error. A guess, or an event of the start, can be off by as much and still agree. So
    the guest is then told the circuit's own times, and the circuit is solved with what it does, until next to nothing
    moves any more. Each such round settles at least one more event, because later ones do not change it. If the solver
    wavers instead, all moves together have to stay within the tolerance. The closure says how much is left either way.
    """
    inputs, run = (start.inputs, start.run) if start else ((), guest.idle)
    rounds = guest_runs = 0
    frozen_ns = ordered_ns = settled_ns = -1

    def ended(agreed_ns: int, unfinished: str | None = None, left_ns: int = 0,
              followable: bool = False) -> Closure:
        return Closure(inputs, run, observation, rounds, guest_runs, agreed_ns, limits.horizon_ns, unfinished, left_ns, followable)

    while True:
        observation = circuit.solve(run, inputs)
        rounds += 1
        parting = _parting(inputs, observation.events, limits.tolerance_ns, ordered_ns)
        if parting is None:
            moved_ns, together_ns = _unfollowed(inputs, observation.events)
            if together_ns <= limits.tolerance_ns * (1 if moved_ns <= settled_ns else _SETTLED):
                return ended(limits.horizon_ns, left_ns=together_ns, followable=bool(together_ns) and moved_ns > settled_ns)
            reason = _exhausted(limits, rounds, len(inputs)) or _no_time_left(limits, guest_runs)
            if reason:
                return ended(moved_ns, reason)
            settled_ns = moved_ns
            guest_runs += 1
            run = _checked_run(guest, observation.events, run, moved_ns, limits.tolerance_ns)
            inputs, frozen_ns, ordered_ns = observation.events, -1, -1
            # The circuit finds its events where it just found them.
            circuit.follow(circuit)
            continue
        difference, ordered_until_ns = parting
        if difference.at_ns <= frozen_ns:
            coarse_ns = observation.coarse_from_s * NS
            if difference.at_ns >= coarse_ns - limits.tolerance_ns:
                return ended(int(min(coarse_ns, difference.at_ns)), (
                    f"from here on the solver places abrupt events only within {observation.resolution_s * 1e6:.3g} µs, "
                    "too coarse for a chip that answers them"))
            raise HistoryChanged(f"the circuit's inputs changed at {difference.at_ns} ns, inside the history that was "
                                 f"certain up to {frozen_ns} ns: the solver is too coarse for the tolerance, the loop "
                                 "depends on times below it, or the replay is not deterministic")
        certain, guess = _split(inputs, observation.events, difference)
        reason = _exhausted(limits, rounds, len(certain)) or _no_time_left(limits, guest_runs)
        if reason:
            return ended(difference.at_ns, reason)
        frozen_ns, ordered_ns = difference.at_ns, max(ordered_ns, ordered_until_ns)
        # A guess that was not observed shows that guessing leads astray here; take one plain step.
        attempt = tuple(in_time((*certain, *guess))) if difference.observed else certain
        if len(attempt) > limits.events:
            attempt = certain
        guest_runs += 1
        try:
            run = _checked_run(guest, attempt, run, difference.at_ns, limits.tolerance_ns)
        except GuestFailure:
            if attempt == certain:
                raise
            reason = _no_time_left(limits, guest_runs)
            if reason:
                return ended(difference.at_ns, reason)
            attempt = certain
            guest_runs += 1
            run = _checked_run(guest, attempt, run, difference.at_ns, limits.tolerance_ns)
        inputs = attempt
