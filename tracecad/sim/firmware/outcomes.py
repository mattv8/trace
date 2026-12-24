"""Settle whatever a valid chip, an unknown pad or the solver's error could have settled otherwise.

The loops form a tree. Each one settles everything that its parent leaves open, in one of all
combinations, and is judged like the nominal loop: by its circuit, its checks, its doubts and its
resets. What is open in it is settled by further loops, until nothing is. A pad that nobody can
state must not reach the chip at all, so its levels open nothing new. What the declaration assumes
below the operating range cannot be settled. It only gets a sensitivity test.

What the budget does not cover makes the result inconclusive. So does the first loop that
contradicts it, and then the search ends.
"""

import math
from collections.abc import Sequence

from .corner import Comparison, Loops
from .history import NS
from .validity import assumptions, unknown_states
from .variants import (
    Fact,
    Switching,
    chips_between,
    listed,
    outputs_below_range,
    pad_levels,
    settlings,
)


class Outcomes:
    """The other valid outcomes of one nominal loop, within the declared budget."""

    def __init__(self, loops: Loops):
        self._loops, self._budget = loops, loops.coupling["budget"]
        self._left = self._budget["variants"]

    def judge(self) -> None:
        """Add a reason for everything that would change the conclusion."""
        loops, switching = self._loops, set()
        waiting = [loops.nominal]
        while waiting and not loops.reasons:
            base = waiting.pop(0)
            inputs = [fact for fact in base.open_facts if isinstance(fact, Switching)]
            switching |= {*inputs}
            # Which changes come close depends on where the inputs switch, so that is settled first.
            if facts := inputs or base.open_facts:
                waiting += self._settle(base, facts)
            else:
                self._try_unknown_pads(base)
        if not loops.reasons:
            self._try_outputs_below_range()
        if not loops.reasons:
            self._sample(switching)

    def _affordable(self, count: int, facts: Sequence[object]) -> bool:
        """Whether the budget has room for this many more loops. If not, these facts stay open."""
        if count > self._left:
            self._loops.add(0.0, f"{listed(facts)} can be settled in {count} ways, but only {self._left} of the "
                                 f"{self._budget['variants']} variants in the budget are left")
            return False
        self._left -= count
        return True

    def _settle(self, base: Comparison, facts: Sequence[Fact]) -> list[Comparison]:
        """One loop for every combination of the outcomes of these facts."""
        if not self._affordable(math.prod(len(fact.outcomes) for fact in facts), facts):
            return []
        compared = [self._loops.compare(variant, base) for variant in settlings(base.variant, facts)]
        self._loops.judge(compared)
        return compared

    def _try_unknown_pads(self, base: Comparison) -> None:
        """Take every pad nobody can state as low and as high, in all combinations."""
        loops, pins = self._loops, self._loops.coupling["pins"]
        gpios = {state.gpio for state in unknown_states(pins, base.closure.run, loops.horizon_s)}
        if gpios and self._affordable(2 ** len(gpios), [f"the unknown level of gpio{gpio}" for gpio in gpios]):
            loops.judge([loops.disturb(variant, base) for variant in pad_levels(base.variant, gpios)])

    def _try_outputs_below_range(self) -> None:
        """Whether the conclusion depends on the outputs while the chip is assumed to keep working below its range."""
        loops, view = self._loops, self._loops.nominal.closure.observation.view
        spells = tuple((math.floor(item.spell.start_s * NS), math.ceil(item.spell.end_s * NS))
                       for item in assumptions(loops.coupling["supply"], view))
        outputs = [pin["gpio"] for pin in loops.coupling["pins"] if "output" in pin]
        if spells and outputs and self._affordable(2, ["what the outputs do below the operating range"]):
            loops.judge([loops.compare(variant, loops.nominal) for variant in outputs_below_range(outputs, spells)])

    def _sample(self, switching: set[Switching]) -> None:
        """Some chips between the extremes. The extremes stand for both orders of the changes that meet in between."""
        loops = self._loops
        compared = [loops.compare(variant, loops.nominal) for variant in chips_between(switching, self._budget["chips"])]
        loops.judge(compared)
        for item in compared:
            if opened := [fact for fact in item.open_facts if isinstance(fact, Switching)]:
                loops.add(item.from_s, f"the loop with {item.variant.name} leaves {listed(opened)} open")
