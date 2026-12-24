"""Close the loop between two deterministic, causal simulators over complete event histories.

A guest maps its whole input history to its outputs, a circuit maps those outputs to
the input events they cause. Every round runs both from time zero. The first time at
which the observed inputs differ from the ones the guest was given is exact, because
both sides were right up to that time. Everything before it is frozen, the event
observed there is added, and the loop is closed when a round finds no difference.
There is no sampling step and no added latency.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from .history import (
    NS,
    Difference,
    GuestRun,
    InputEvent,
    Observation,
    first_difference,
    in_time,
)


class GuestFailure(ValueError):
    """The guest could not run an input history to its end."""


class HistoryChanged(ValueError):
    """A replay contradicts what it already showed, so it is not deterministic and causal."""


class Guest(Protocol):
    idle: GuestRun  # Before anything is applied: every pad in its reset state.

    def run(self, inputs: tuple[InputEvent, ...]) -> GuestRun: ...


class Circuit(Protocol):
    def solve(self, run: GuestRun, inputs: tuple[InputEvent, ...]) -> Observation: ...

    def follow(self, other: "Circuit") -> None: ...


@dataclass(frozen=True)
class Limits:
    horizon_ns: int
    tolerance_ns: float
    rounds: int
    events: int
    emulated_ns: int


@dataclass(frozen=True)
class Closure:
    """The last round. The two histories agree before agreed_ns; unfinished names the exhausted budget.

    Every round solves the circuit once; guest_runs also counts guesses the guest could not run.
    """

    inputs: tuple[InputEvent, ...]
    run: GuestRun
    observation: Observation
    rounds: int
    guest_runs: int
    agreed_ns: int
    unfinished: str | None = None


def _exhausted(limits: Limits, rounds: int, guest_runs: int, events: int) -> str | None:
    if rounds >= limits.rounds:
        return f"the loop did not close within {limits.rounds} rounds"
    if events > limits.events:
        return f"more than {limits.events} input events"
    if (guest_runs + 1) * limits.horizon_ns > limits.emulated_ns:
        return f"the emulated time budget of {limits.emulated_ns / NS:g} s is exhausted"
    return None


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
    """The history that is now certain, and the later events the last round suggests."""
    certain = [event for event in sent if event.at_ns < difference.at_ns]
    certain += [event for event in observed if difference.observed and event.at_ns == difference.at_ns]
    counts = {track: sum(event.track == track for event in certain) for track in {event.track for event in observed}}
    guess = []
    for event in observed:
        if counts[event.track] > 0:
            counts[event.track] -= 1
        else:
            guess.append(event)
    return tuple(in_time(certain)), tuple(guess)


def close(guest: Guest, circuit: Circuit, limits: Limits, start: Closure | None = None) -> Closure:
    """Close the loop from the chip's reset state, or faster from a solution that is probably near.

    A start whose histories agree within the tolerance is a solution as it stands: small differences do not add up.
    """
    inputs, run = (start.inputs, start.run) if start else ((), guest.idle)
    rounds = guest_runs = 0
    frozen_ns = -1
    while True:
        observation = circuit.solve(run, inputs)
        rounds += 1
        difference = first_difference(inputs, observation.events, limits.tolerance_ns)
        if difference is None:
            return Closure(inputs, run, observation, rounds, guest_runs, limits.horizon_ns)
        if difference.at_ns <= frozen_ns:
            coarse_ns = observation.coarse_from_s * NS
            if difference.at_ns >= coarse_ns - limits.tolerance_ns:
                return Closure(inputs, run, observation, rounds, guest_runs, int(min(coarse_ns, difference.at_ns)), (
                    f"from here on the solver places abrupt events only within {observation.resolution_s * 1e6:.3g} µs, "
                    "too coarse for a chip that answers them"))
            raise HistoryChanged(f"the circuit's inputs changed at {difference.at_ns} ns, inside the history that was "
                                 f"certain up to {frozen_ns} ns: the solver is too coarse for the tolerance, or the "
                                 "replay is not deterministic")
        certain, guess = _split(inputs, observation.events, difference)
        reason = _exhausted(limits, rounds, guest_runs, len(certain))
        if reason:
            return Closure(inputs, run, observation, rounds, guest_runs, difference.at_ns, reason)
        frozen_ns = difference.at_ns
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
            attempt = certain
            guest_runs += 1
            run = _checked_run(guest, attempt, run, difference.at_ns, limits.tolerance_ns)
        inputs = attempt
