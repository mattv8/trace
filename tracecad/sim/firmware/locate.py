"""Locate abrupt events of a circuit more closely than the solver's largest step.

A switch or a comparator with positive feedback has no dynamics of its own. The solver rejects
the step in which it flips, but the shorter step that follows starts from the flipped state and
may keep it: the flip then comes too early, by up to the length of the rejected step. So the
circuit is solved again with stops all over every rejected step and every jump, and then with
closer stops where that still happens. A smooth waveform needs no stops, because interpolation
locates its crossings far better than any step.

A solution only holds the accepted steps. Which ones follow a rejection comes from the rules by
which ngspice chooses its steps (dctran.c, the same in versions 45 and 47).
"""

import math
from bisect import bisect_left, bisect_right, insort
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from .history import Observation

MOST_STOPS = 3000
# An event needs one solution more than it has passes. Others only show beside its stops, or wait until there is room.
MOST_SOLUTIONS = 10
# Every pass locates an event this many times closer.
_GAPS = 16
_MOST_PASSES = 3
# Wanted resolution per tolerance, because an event can follow a chain of abrupt ones that are each a little early.
_FINENESS = 8
# Stops beyond both ends of a window, because other stops move the solution a little.
_MARGIN = 2
_STOPS_PER_WINDOW = _GAPS + 2 * _MARGIN + 1
# After an accepted step the solver proposes more than 0.9 and at most 2 times as much. At a breakpoint it takes a
# tenth of what it had proposed before it was cut to land there, or a tenth of the way to the next breakpoint.
_LEAST_GROWTH, _MOST_GROWTH, _RESTART = 0.9, 2.0, 0.1
# It halves a step at most, to make the last two before a breakpoint equal. A shorter one follows a rejection.
_HALVED = 0.5
# A step this share of a finer solver's largest one adds 64 times less error than that, so it is not worth dividing.
_WORTH_DIVIDING = 1 / 4
# Share of the largest step within which two breakpoints are one to the solver.
_SAME = 1e-9
_ROUNDING = 1e-6

Solve = Callable[[Sequence[float]], Observation]


class SolverFailure(ValueError):
    """The solver gave up on a valid circuit."""


@dataclass(frozen=True)
class _Window:
    """A step the solver may have tried from start_s on, in which something abrupt happened."""

    start_s: float
    length_s: float


def _near(moments: Sequence[float], time_s: float, within_s: float) -> bool:
    """Whether one of the sorted moments is this close."""
    index = bisect_left(moments, time_s - within_s)
    return index < len(moments) and moments[index] <= time_s + within_s


class Locator:
    """The solver stops of one closed loop.

    Two rounds of a loop differ only after their first changed input. The stops before it stay,
    so what is already certain is solved in exactly the same way again.
    """

    def __init__(self, largest_step_s: float, tolerance_s: float, closest_s: float,
                 written: Callable[[float], float] = float):
        """`closest_s` is how close stops can be. `written` is the time a deck states for one, if not to all digits."""
        self._largest_step_s, self._tolerance_s = largest_step_s, tolerance_s
        self._closest_s, self._written = closest_s, written
        self._same_s = _SAME * largest_step_s
        wanted = math.ceil(math.log(max(_FINENESS * largest_step_s / tolerance_s, 1.0), _GAPS))
        # Stops can be half a spacing apart.
        possible = math.floor(math.log(max(largest_step_s / (2 * closest_s), 1.0), _GAPS))
        self._passes = min(wanted, possible, _MOST_PASSES)
        self._finest_s = largest_step_s / _GAPS**self._passes
        self._stops: list[float] = []
        self._times: Sequence[float] = ()
        self._abrupt = False
        self._coarse_from_s = math.inf
        self._follows = False

    def start_from(self, other: "Locator") -> None:
        """Begin with the stops of a loop that has nearly the same events.

        Without them the first look is a coarse one. It misses an edge that the chip answers before the solver sees it.
        """
        self._stops = sorted({*other._stops, *self._dividing(other)})
        self._abrupt, self._coarse_from_s, self._follows = other._abrupt, other._coarse_from_s, True

    def _dividing(self, other: "Locator") -> Iterator[float]:
        """Stops with which a finer solver divides the steps of the other one, the longest first.

        Its own largest step does that only where the other one took its largest. After every edge both would grow their
        steps from the same tiny one, and repeat the same error.
        """
        parts = math.ceil(other._largest_step_s / self._largest_step_s - _ROUNDING)
        if parts < 2:
            return
        shortest_s = max(_WORTH_DIVIDING * self._largest_step_s, parts * self._closest_s)
        longest_s = (1 - _ROUNDING) * other._largest_step_s
        steps = [(end - start, start) for start, end in pairwise(other._times) if shortest_s < end - start < longest_s]
        room = (MOST_STOPS - len(other._stops)) // 2 // (parts - 1)
        for length, start in sorted(steps, reverse=True)[:room]:
            yield from (self._written(start + length * part / parts) for part in range(1, parts))

    def observe(self, solve: Solve, scheduled_s: Iterable[float] = (), changed_s: float = 0.0,
                later_s: Callable[[float], float] | None = None) -> Observation:
        """Solve the circuit with its abrupt events as close to their true time as the stops allow.

        The solver lands on the scheduled edges by itself. Nothing before changed_s differs from the last round. later_s tells
        how much later than in the loop that this one follows an event probably comes. A wrong guess only costs a solution.
        """
        scheduled = [*scheduled_s]
        if self._follows and later_s:
            self._stops = sorted({self._written(stop + later_s(stop)) for stop in self._stops})
        if not self._follows:
            self._stops = [stop for stop in self._stops if stop < changed_s]
            if self._coarse_from_s >= changed_s:
                self._coarse_from_s = math.inf
        self._follows = False
        observation = solve(self._stops)
        unresolved = self._unresolved(observation, scheduled, changed_s)
        for _ in range(MOST_SOLUTIONS - 1):
            kept = list(self._stops)
            self._add_stops(unresolved, changed_s, observation.times[-1])
            if self._stops == kept:
                break
            try:
                observation = solve(self._stops)
            except SolverFailure:
                # A loop without any capacitance, for one, has no state to follow in small steps. The last solution stays valid.
                self._stops = kept
                break
            unresolved = self._unresolved(observation, scheduled, changed_s)
        if unresolved:
            self._coarse_from_s = unresolved[0].start_s
        self._times = observation.times
        return replace(observation, resolution_s=self._resolution_s(), coarse_from_s=self._too_coarse_from_s())

    def _resolution_s(self) -> float:
        if self._coarse_from_s < math.inf:
            return self._largest_step_s
        return self._finest_s if self._abrupt else 0.0

    def _too_coarse_from_s(self) -> float:
        """From when on an abrupt event may be further off than the tolerance."""
        if self._resolution_s() <= self._tolerance_s:
            return math.inf
        return self._coarse_from_s if self._finest_s <= self._tolerance_s else 0.0

    def _unresolved(self, observation: Observation, scheduled: Sequence[float], changed_s: float) -> list[_Window]:
        """The windows that still need closer stops. Any window at all means that something abrupt happens."""
        windows = self._windows(observation, scheduled, changed_s)
        self._abrupt = self._abrupt or bool(windows)
        return [window for window in windows if self._passes_for(window)]

    def _windows(self, observation: Observation, scheduled: Sequence[float], changed_s: float) -> list[_Window]:
        """The steps from changed_s on that the solver rejected, or in which an observed waveform jumped or bent."""
        times, breaks = observation.times, sorted([*self._stops, *scheduled])
        exchanges = observation.view.exchanges if observation.view else ()
        lengths = {}
        for crossing in (exchange.crossing for exchange in exchanges if exchange.crossing):
            length_s = crossing.after_s - crossing.before_s
            if crossing.error_s >= min(self._finest_s, length_s / 2):
                lengths[crossing.before_s] = length_s
        # The very last step is short because the run ends there.
        for index in range(max(bisect_left(times, changed_s - self._same_s), 2), len(times) - 2):
            last, start, end = times[index - 1:index + 2]
            if end - start >= _HALVED * _LEAST_GROWTH * (start - last):
                continue
            least_s, most_s = self._proposals(times[index - 2:index + 1], breaks)
            if end - start < _HALVED * least_s and not _near(breaks, end, self._same_s):
                lengths[start] = max(most_s, lengths.get(start, 0.0))
        return [_Window(start, length) for start, length in sorted(lengths.items())
                if changed_s - self._same_s <= start < self._coarse_from_s]

    def _proposals(self, times: Sequence[float], breaks: Sequence[float]) -> tuple[float, float]:
        """The shortest and the longest step the solver can have proposed after these three accepted times."""
        start = times[-1]
        before_s, last_s = (later - earlier for earlier, later in pairwise(times))
        least_s, most_s = self._grown(last_s)
        following = bisect_right(breaks, start + self._same_s)
        gap_s = breaks[following] - start if following < len(breaks) else math.inf
        if _near(breaks, start, self._same_s):
            uncut_least_s, uncut_most_s = (max(uncut_s, last_s) for uncut_s in self._grown(before_s))
            least_s = min(least_s, _RESTART * uncut_least_s, _RESTART * gap_s)
            most_s = min(most_s, _RESTART * uncut_most_s, _RESTART * gap_s)
        return least_s, min(most_s, gap_s)

    def _grown(self, accepted_s: float) -> tuple[float, float]:
        return _LEAST_GROWTH * accepted_s, min(_MOST_GROWTH * accepted_s, self._largest_step_s)

    def _passes_for(self, window: _Window) -> int:
        """How many passes bring the stops from this window's length down to the finest spacing."""
        return max(math.ceil(math.log(window.length_s / self._finest_s, _GAPS) - _ROUNDING), 0)

    def _add_stops(self, windows: Sequence[_Window], from_s: float, to_s: float) -> None:
        """Spread stops over the windows, 16 times closer than the step each of them stands for.

        The first events come first, because they are the next to become certain. Each one keeps enough stops in
        reserve for the closer passes it still needs. Windows without room wait for the next solution, in which many
        of the others are gone.
        """
        room = MOST_STOPS - len(self._stops)
        for window in windows:
            passes = self._passes_for(window)
            room -= passes * _STOPS_PER_WINDOW
            if room < 0:
                return
            self._spread(window, self._finest_s * _GAPS ** (passes - 1), from_s, to_s)

    def _spread(self, window: _Window, spacing_s: float, from_s: float, to_s: float) -> None:
        """Evenly spaced stops, never closer than half a spacing to another one or to an end of the open interval."""
        apart_s = spacing_s / 2
        for index in range(-_MARGIN, math.ceil(window.length_s / spacing_s) + _MARGIN + 1):
            stop = self._written(window.start_s + index * spacing_s)
            if from_s + apart_s < stop < to_s - apart_s and not _near(self._stops, stop, apart_s):
                insort(self._stops, stop)
