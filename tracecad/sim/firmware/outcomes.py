"""Settle whatever a valid chip, an unknown pad or the solver's error could have settled otherwise.

The loops form a tree, and each one is judged like the nominal loop: by its circuit, its checks, its doubts and its
resets. What is open in a loop is settled where it was found, by loops for each of its outcomes with everything else as it
is there. A pad that nobody can state must not reach the chip at all, so its levels open nothing new. What the declaration
assumes below the operating range cannot be settled. It only gets a sensitivity test.

In the end the books must balance: nothing that some loop found may be left without the loops that settle it there. What
the budget does not cover makes the result inconclusive. So does the first loop that contradicts it, and then the search
ends.
"""

import math
from collections.abc import Iterable, Sequence
from itertools import batched

from .corner import AT_A_TIME, Comparison, Loops
from .enactment import unmatched_triples
from .history import PadLevel, possible_levels
from .lineage import placed_triple
from .margins import Margins
from .validity import spells_below_range, unknown_states
from .variants import (
    NOMINAL,
    Choice,
    Fact,
    Found,
    Pair,
    Period,
    Switching,
    Triple,
    Variant,
    chips_between,
    listed,
    outputs_below_range,
    pad_levels,
    settlings,
)

_MOST_NAMED = 10**6


def _setting(variant: Variant) -> frozenset:
    return frozenset(variant.settled.items())


def _pads_of(variant: Variant) -> tuple[frozenset, frozenset]:
    return _setting(variant), frozenset(variant.pads.items())


def _switching(variant: Variant) -> dict[Fact, Choice]:
    return {fact: outcome for fact, outcome in variant.settled.items() if isinstance(fact, Switching)}


class Outcomes:
    """The other valid outcomes of one nominal loop, within the declared budget."""

    def __init__(self, loops: Loops, margins: Margins):
        self._loops, self._margins, self._budget = loops, margins, loops.coupling["budget"]
        self._left = self._budget["variants"]
        self._tree = {_setting(NOMINAL): loops.nominal}
        self._disturbed: set[tuple[frozenset, frozenset]] = set()  # The loops whose unknown periods have been tried.

    def judge(self) -> None:
        """Add a reason for everything that would change the conclusion."""
        steps = (lambda: self._margins.judge([self._loops.nominal, *self._loops.repeats]), lambda: self._settle_all([self._loops.nominal]),
                 self._try_outputs_below_range, lambda: self._settle_all(self._sample()), self._balance)
        for step in steps:
            if self._loops.reasons:
                return
            step()

    def _affordable(self, count: int, facts: Iterable[object], known: int = 0) -> bool:
        """Whether the budget has room for so many ways, of which some are known already. If not, these facts stay open."""
        if count - known > self._left:
            ways = str(count) if count <= _MOST_NAMED else f"more than {_MOST_NAMED}"
            advice = ". Hold the enable low until the inputs are settled" if any(isinstance(fact, Found) for fact in facts) else ""
            self._loops.add(0.0, f"{listed(facts)} can be settled in {ways} ways, but only {self._left} of the "
                                 f"{self._budget['variants']} variants in the budget are left{advice}")
            return False
        self._left -= count - known
        return True

    # The tree

    def _settle_all(self, waiting: list[Comparison]) -> None:
        while waiting and not self._loops.reasons:
            base = waiting.pop(0)
            for kind in (Switching, Found | Pair | Triple):
                waiting += self._settle(base, [fact for fact in self._unsettled(base) if isinstance(fact, kind)])
            self._try_unknown_pads(base)

    def _settle(self, base: Comparison, facts: Sequence[Fact]) -> list[Comparison]:
        """One loop for every combination of the outcomes of these facts, unless there is one already."""
        # A net that swings freely can leave dozens of facts open, so their combinations are counted before any is made.
        count = math.prod(len(fact.outcomes) for fact in facts)
        if not facts or count > self._left + len(self._tree) and not self._affordable(count, facts):
            return []
        new = [variant for variant in settlings(base.variant, facts) if _setting(variant) not in self._tree]
        return self._judged(new, base) if new and self._affordable(count, facts, known=count - len(new)) else []

    def _judged(self, variants: Iterable[Variant], base: Comparison) -> list[Comparison]:
        found: list[Comparison] = []
        for batch in batched(variants, AT_A_TIME):
            found += self._put_away_judged(self._loops.compare(batch, base), bases=True)
            if self._loops.reasons:
                break
        self._tree |= {_setting(item.variant): item for item in found}
        return found

    def _put_away_judged(self, compared: list[Comparison], base: Comparison | None = None, *, bases: bool) -> list[Comparison]:
        self._margins.judge(compared, base)
        return self._loops.put_away(compared, bases=bases)

    def _sample(self) -> list[Comparison]:
        """Some chips between the extremes. They prove nothing about the others."""
        switching = {fact for item in self._tree.values() for fact in item.found_facts if isinstance(fact, Switching)}
        periods = {period for item in self._tree.values() for period in self._unknown(item)}
        return self._judged(chips_between(switching, periods, self._budget["chips"]), self._loops.nominal)

    # The books

    def _unsettled(self, base: Comparison) -> list[Fact]:
        """What a loop leaves open and no other loops settle for it."""
        return [fact for fact in base.open_facts if not all(
            any(self._settles(item, base, fact, outcome) for item in self._tree.values()) for outcome in fact.outcomes)]

    def _settles(self, item: Comparison, base: Comparison, fact: Fact, outcome: Choice) -> bool:
        """Whether a loop shows this outcome of the fact with everything else as it is in the base.

        An order, or a level at a start, that was settled for the base does not matter to a loop that does not meet it.
        """
        own = item.variant.settled
        if own.get(fact) != outcome or not isinstance(fact, Switching) and _switching(item.variant) != _switching(base.variant):
            return False
        if isinstance(fact, Triple) and (not item.finished or item.problem or item.variant.pads != base.variant.pads):
            return False
        if isinstance(fact, Triple) and not placed_triple(fact, base, item, tolerance_s=self._loops.coupling["tolerance_s"]):
            return False
        return all(own.get(other) == way or not isinstance(other, Switching) and other not in item.found_facts
                   for other, way in base.variant.settled.items())

    def _balance(self) -> None:
        """Name everything that a loop found and that is not settled there, and every loop that nobody judged.

        The search should have left nothing.
        """
        items = list(self._tree.values())
        for doubt in unmatched_triples(items, self._settles):
            self._loops.add(doubt.start_s, doubt.text)
        for item in items:
            left = [*(fact for fact in self._unsettled(item) if not isinstance(fact, Triple)), *self._untried(item)]
            if left:
                where = f"the loop with {item.variant.name}" if item.variant.settled else "the nominal loop"
                self._loops.add(item.from_s, f"{listed(left)} is open in {where} and is not settled there")
        for item in self._margins.forgotten():
            self._loops.add(item.from_s, f"nobody judged the loop with {item.variant.name}")

    # Pads

    def _unknown(self, item: Comparison) -> dict[Period, tuple[PadLevel, ...]]:
        """The periods of this loop in which nobody can state a pad and in which it has no level, and the levels that it can have."""
        loops = self._loops
        if not item.finished:
            return {}
        states = unknown_states(loops.coupling["pins"], item.closure.run, item.closure.observation.view.until_s)
        found = {state.period: possible_levels(state.records, loops.limits.tolerance_ns) for state in states}
        return {period: levels for period, levels in found.items() if period not in item.variant.pads}

    def _untried(self, item: Comparison) -> list[Period]:
        return [] if _pads_of(item.variant) in self._disturbed else sorted(self._unknown(item))

    def _try_unknown_pads(self, base: Comparison) -> None:
        """Take every pad in every state that it can have whenever nobody can state it, in all combinations."""
        loops, periods = self._loops, self._unknown(base)
        if not periods or loops.reasons or not self._affordable(math.prod(map(len, periods.values())), periods):
            return
        for batch in batched(pad_levels(base.variant, periods), AT_A_TIME):
            self._put_away_judged(loops.disturb(batch, base), base, bases=False)
            if loops.reasons:
                return
        self._disturbed.add(_pads_of(base.variant))

    def _try_outputs_below_range(self) -> None:
        """Whether the conclusion depends on the outputs while the chip is assumed to keep working below its range."""
        loops, view = self._loops, self._loops.nominal.closure.observation.view
        spells = spells_below_range(loops.coupling["supply"], view)
        outputs = any("output" in pin for pin in loops.coupling["pins"])
        if not (spells and outputs and self._affordable(2, ["what the outputs do below the operating range"])):
            return
        compared = loops.compare(outputs_below_range(spells), loops.nominal)
        self._margins.judge(compared)
        for item in compared:
            # These loops are no part of the tree, so they may not find anything that it does not settle.
            if opened := item.found_facts - loops.nominal.found_facts:
                loops.add(item.from_s, f"the loop with {item.variant.name} leaves {listed(opened)} open")
