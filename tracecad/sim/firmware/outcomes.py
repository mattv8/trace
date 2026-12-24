"""Try whatever else could have happened: in another valid chip, or with a solver that orders close events otherwise.

Every combination of extreme outcomes is tried: where an undefined input switches, and what a pad
does while nobody can state it. Events that are too close for the solver to order come in every
other order. If the result still holds, some chips between the extremes follow.
"""

from collections.abc import Iterable
from dataclasses import replace
from itertools import islice

from .chip import matched
from .corner import Comparison, Loops, lasting_resets
from .history import GuestRun, first_difference
from .loop import Closure, GuestFailure
from .orders import OtherOrder, other_orders
from .validity import spells, unknown_states
from .variants import (
    NOMINAL,
    Switching,
    chips_between,
    merged,
    pad_variants,
    switching_variants,
    uncertain_switching,
)


def _listed(names: Iterable[str]) -> str:
    return " and ".join(sorted(names))


class Outcomes:
    """The other valid outcomes of one nominal loop, within the declared budget."""

    def __init__(self, loops: Loops):
        self._loops, self._coupling = loops, loops.coupling
        self._tries = 0
        self.orders = 0

    def judge(self) -> None:
        """Add a reason for everything that would change the conclusion."""
        loops = self._loops
        nominal = Comparison(NOMINAL, None, loops.nominal, loops.circuit)
        start = len(loops.compared)
        facts, bases = self._try_switching(nominal)
        for base in bases:
            self._try_unknown_pads(base)
        loops.judge(loops.compared[start:])
        for base in bases:
            if not self._try_orders(base.closure):
                break
        if not loops.reasons:
            chips = chips_between(facts, self._coupling["budget"]["chips"])
            loops.judge([loops.compare(variant, nominal) for variant in chips])

    @property
    def _too_many(self) -> int:
        """One more loop or run than the budget has left."""
        return self._coupling["budget"]["variants"] - self._tries + 1

    def _affordable(self, count: int, what: str) -> bool:
        """Whether the budget has room for this many more loops or runs. If not, what they would settle stays open."""
        if count < self._too_many:
            self._tries += count
            return True
        self._loops.add(0.0, f"{what} are not certain, and trying their combinations takes more than the budget of "
                             f"{self._coupling['budget']['variants']} variants")
        return False

    # Chips

    def _try_switching(self, nominal: Comparison) -> tuple[list[Switching], list[Comparison]]:
        """What is uncertain about the inputs, also in the loops that try it, and all loops that confirm the nominal one."""
        known: list[Switching] = []
        bases, tried = [nominal], {}
        while len(facts := merged(known, self._switching(bases))) > len(known):
            known = facts
            listed = islice(switching_variants(facts), len(tried) + self._too_many)
            variants = {tuple(variant.switching.items()): variant for variant in listed}
            new = [points for points in variants if points not in tried]
            if not self._affordable(len(new), f"the switching points of {_listed({fact.channel for fact in facts})}"):
                break
            tried |= {points: self._loops.compare(variants[points], nominal) for points in new}
            # A loop that already contradicts the result needs no other outcomes of its own.
            bases = [nominal, *(tried[points] for points in variants if not tried[points].problem)]
        return known, bases

    def _switching(self, bases: Iterable[Comparison]) -> set[Switching]:
        return set().union(*(uncertain_switching(base.closure.observation.view, base.closure.run, self._coupling["tolerance_s"])
                             for base in bases))

    def _try_unknown_pads(self, base: Comparison) -> None:
        """Take every pad nobody can state as low and as high, in all combinations."""
        pins, view = self._coupling["pins"], base.closure.observation.view
        below = spells(self._coupling["supply"], view)
        gpios = {state.gpio for state in unknown_states(pins, base.closure.run, self._loops.horizon_s)}
        gpios |= {pin["gpio"] for pin in pins if "output" in pin and below}
        if not gpios or not self._affordable(2 ** len(gpios), f"the levels of {_listed(f'gpio{gpio}' for gpio in gpios)}"):
            return
        named = f"{base.variant.name}; " if base.variant.switching else ""
        for variant in pad_variants(gpios, below):
            self._loops.compare(replace(variant, name=named + variant.name, switching=base.variant.switching), base)

    # Events in another order

    def _try_orders(self, closure: Closure) -> bool:
        """Run the guest with events that are too close to be ordered in every other order. False when the budget ends."""
        loops, view = self._loops, closure.observation.view
        exchanges = [replace(exchange, event=event) for event, exchange in
                     zip(closure.inputs, matched(closure.inputs, view), strict=True)]
        for group in other_orders(exchanges, view, loops.slack_ns, loops.limits.horizon_ns):
            orders = list(islice(group, self._too_many))
            if not self._affordable(len(orders), "the orders of close events"):
                return False
            self.orders += len(orders)
            for other in orders:
                self._try_order(closure, other)
        return True

    def _try_order(self, closure: Closure, other: OtherOrder) -> None:
        loops, inputs = self._loops, " and ".join(other.channels)
        who = f"the firmware with {inputs} in another order"
        try:
            run = loops.guest.run(other.events)
            usual = loops.guest.run(other.unaware) if other.unaware else closure.run
        except GuestFailure as error:
            loops.add(other.start_s, f"{who} could not run: {error}")
            return
        tolerance_ns = loops.limits.tolerance_ns + other.moved_ns
        if first_difference(usual.pads, run.pads, tolerance_ns) or not self._same_resets(usual, run, other, tolerance_ns):
            loops.add(other.start_s, f"the firmware's answer depends on whether {inputs} changes first, and they are too "
                                     "close for the solver to tell")
        # Each of these chips is valid, also the unaware one. Both can have stayed on for the slack longer.
        for each in (usual, run):
            loops.add_doubts(who, loops.new_doubts(each, closure.observation, late_ns=loops.slack_ns if other.unaware else 0.0))

    def _same_resets(self, usual: GuestRun, run: GuestRun, other: OtherOrder, tolerance_ns: float) -> bool:
        if not other.unaware:
            return first_difference(usual.resets, run.resets, tolerance_ns) is None
        # From the first of these events on to the late switch-off is at most twice the slack. A reset in that time ends with it.
        moment_ns = 2 * self._loops.slack_ns
        return lasting_resets(usual, moment_ns) == lasting_resets(run, moment_ns)
