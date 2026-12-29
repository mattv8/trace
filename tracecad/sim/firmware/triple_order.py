"""Joint placement of three uncertain crossings on the guest's nanosecond clock."""

import math
from dataclasses import replace
from itertools import combinations, pairwise, product
from typing import NamedTuple

from .history import NS
from .variants import TripleOrder

# Floating-point slack so a crossing at a whole nanosecond is not sent one later.
_ROUNDING_NS = 1e-3
_TRIPLE_RANKS = tuple(ranks for ranks in product(range(3), repeat=3) if set(ranks) == set(range(max(ranks) + 1)))


def whole_ns(time_s: float) -> int:
    return max(0, math.ceil(time_s * NS - _ROUNDING_NS))


type Times = tuple[float, float, float]
type Plans = dict[TripleOrder, Times]


class Window(NamedTuple):
    first_s: float
    last_s: float
    near_s: float

    def at(self, tick: int) -> float:
        """A point in this window at the requested tick, assuming the tick is in its range."""
        if whole_ns(self.first_s) == tick:
            return self.first_s
        # A strict same-track successor may need another representable time in this tick.
        # Start just beyond the lower edge rather than at the end of the tick.
        low = (tick - 1 + _ROUNDING_NS) / NS
        for _ in range(4):
            low = math.nextafter(low, math.inf)
            if whole_ns(low) == tick:
                return min(self.last_s, max(self.first_s, low))
        # placements() checks this result; leave a doubt if it cannot be represented.
        return low


class JointWindow(NamedTuple):
    windows: tuple[Window, Window, Window]
    same_channel: tuple[tuple[int, int, bool], ...]
    reset: int | None

    def placements(self) -> Plans | None:
        """All feasible guest orders, including which tied crossings make it through the reset gate.

        None means the tick constraints had a solution that we could not represent physically.
        Do not silently discard that outcome.
        """
        plans = {}
        for ranks in _TRIPLE_RANKS:
            if any(ranks[a] > ranks[b] for a, b, _ in self.same_channel):
                continue
            tied = [i for i, rank in enumerate(ranks) if self.reset is not None and i != self.reset and rank == ranks[self.reset]]
            for count in range(len(tied) + 1):
                for after_reset in combinations(tied, count):
                    order = TripleOrder(ranks, after_reset)
                    windows = self._bounds(order, tied)
                    if windows is None:
                        continue
                    for timing, ticks in self._tick_witnesses(order, windows):
                        times = [window.at(tick) for window, tick in zip(windows, ticks, strict=True)]
                        for a, b, strict in self.same_channel:
                            first_s = math.nextafter(times[a], math.inf) if strict else times[a]
                            times[b] = max(times[b], first_s)
                        if any(whole_ns(time_s) != tick or not window.first_s <= time_s <= window.last_s
                               for time_s, tick, window in zip(times, ticks, windows, strict=True)):
                            return None
                        plans[replace(order, timing=timing)] = tuple(times)
        return plans

    def _bounds(self, order: TripleOrder, tied: list[int]) -> list[Window] | None:
        windows = list(self.windows)
        if tied:
            anchor = windows[self.reset].near_s
            for i in tied:
                lo, hi, near = windows[i]
                windows[i] = (Window(max(lo, math.nextafter(anchor, math.inf)), hi, near) if i in order.after_reset
                              else Window(lo, min(hi, anchor), near))
        # At a shared tick, physical times along one track must still be nondecreasing.
        for a, b, strict in self.same_channel:
            lo, hi, near = windows[b]
            first_s = windows[a].first_s
            windows[b] = Window(max(lo, math.nextafter(first_s, math.inf) if strict else first_s), hi, near)
        for a, b, strict in reversed(self.same_channel):
            lo, hi, near = windows[a]
            last_s = windows[b].last_s
            windows[a] = Window(lo, min(hi, math.nextafter(last_s, -math.inf) if strict else last_s), near)
        return None if any(lo > hi for lo, hi, _ in windows) else windows

    def _tick_witnesses(self, order: TripleOrder, windows: list[Window]):
        """Witness nominal timing and both extremes of every nonzero inter-rank gap."""
        groups = [[windows[i] for i, rank in enumerate(order.ticks) if rank == tick] for tick in range(max(order.ticks) + 1)]
        earliest = [max(whole_ns(window.first_s) for window in group) for group in groups]
        latest = [min(whole_ns(window.last_s) for window in group) for group in groups]
        for i in range(len(groups) - 2, -1, -1):
            latest[i] = min(latest[i], latest[i + 1] - 1)
        placed = []
        for i, group in enumerate(groups):
            first = max(earliest[i], placed[-1] + 1 if placed else 0)
            if first > latest[i]:
                return
            # Before switch-off give firmware the longest available time to answer, as with a pair.
            before_reset = self.reset is not None and i < order.ticks[self.reset]
            preferred = first if before_reset else min(whole_ns(window.near_s) for window in group)
            placed.append(max(first, min(latest[i], preferred)))
        yield "", [placed[rank] for rank in order.ticks]
        if len(groups) < 2:
            return
        # A vertex consists of runs of adjacent ticks; each run touches a window bound.
        # Every linear gap attains an extremum at a vertex, with integer ticks throughout.
        bounds = list(zip(earliest, latest, strict=True))
        vertices = [ticks for ticks in product(*[
            sorted({boundary + i - j for j, limits in enumerate(bounds) for boundary in limits
                    if low <= boundary + i - j <= high}) for i, (low, high) in enumerate(bounds)])
                    if all(a < b for a, b in pairwise(ticks))]
        for name, a, b, direction in order.gap_probes():
            ticks = min(vertices, key=lambda v: (direction * (v[b] - v[a]), v))
            yield name, [ticks[rank] for rank in order.ticks]
