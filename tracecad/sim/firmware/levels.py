"""Read logic levels from solver samples, keeping the exact context and error of every crossing.

All functions take the margin of a waveform above a level, one value per solver time,
so that a level may itself move with the supply. A margin of zero is not above.
"""

import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .variants import Direction

# A waveform this many times steeper inside a step than on both sides of it jumped somewhere within the step.
_JUMP = 4.0
_ROUNDING_V = 1e-9

Setting = tuple[float, int]  # A time, and the level that an input has from then on, whatever it had before.


@dataclass(frozen=True)
class Crossing:
    """One crossing, between the solver samples before_s and after_s, with its interpolation error."""

    time_s: float
    before_s: float
    after_s: float
    error_s: float
    rising: bool


@dataclass(frozen=True)
class Change:
    """A new level, because the waveform crossed one, or because it was set."""

    value: int
    crossing: Crossing
    was_set: bool = False


@dataclass(frozen=True)
class Visit:
    """A stay between the guaranteed low and high levels, and the levels before and after it.

    A level is missing where the run begins or ends inside. If the net turns around in the stay, an input can switch
    several times.
    """

    start_s: float
    end_s: float
    entered: int | None
    left: int | None
    turns: bool

    @property
    def directions(self) -> tuple[Direction, ...]:
        """Which way the input switches, if the net does not turn around. An unknown first value could be either."""
        rises = self.entered is None or (self.entered == 0 and self.left != 0)
        falls = self.entered != 0 and self.left != 1
        return ("falling",) * falls + ("rising",) * rises


@dataclass(frozen=True)
class Span:
    """A time during which a margin is positive."""

    start_s: float
    end_s: float


def _curvatures(times: Sequence[float], margin: Sequence[float], index: int) -> list[float]:
    """Second divided differences with the sample before and the sample after the step that ends at index."""
    found = []
    for middle in (index - 1, index):
        if 0 < middle < len(times) - 1:
            a, b, c = times[middle - 1:middle + 2]
            left = (margin[middle] - margin[middle - 1]) / (b - a)
            right = (margin[middle + 1] - margin[middle]) / (c - b)
            found.append((right - left) / (c - a))
    return found


def _jumps(times: Sequence[float], margin: Sequence[float], index: int) -> bool:
    steepness = [abs(margin[end] - margin[end - 1]) / (times[end] - times[end - 1])
                 for end in (index - 1, index, index + 1) if 0 < end < len(times)]
    inside = abs(margin[index] - margin[index - 1]) / (times[index] - times[index - 1])
    steepness.remove(inside)
    return all(inside > _JUMP * outside for outside in steepness)


def _crossing(times: Sequence[float], margin: Sequence[float], index: int) -> Crossing:
    """Interpolate with the smaller of two agreeing curvatures, so that a corner beside the step cannot bend it."""
    start, end, before, after = times[index - 1], times[index], margin[index - 1], margin[index]
    width, slope = end - start, (after - before) / (end - start)
    around = _curvatures(times, margin, index)
    smooth = len(around) == 2 and around[0] * around[1] > 0
    curvature = min(around, key=abs) if smooth else 0.0
    # The chord plus curvature * x * (x - width) meets zero once inside the step.
    linear = slope - curvature * width
    root = math.sqrt(max(linear * linear - 4 * curvature * before, 0.0))
    distance = -2 * before / (linear + math.copysign(root, slope))
    distance = min(max(distance, 0.0), width)
    # What the neglected curvature can still bend, and never more than the step itself.
    neglected = max((abs(value - curvature) for value in around), default=0.0) * distance * (width - distance)
    steepness = abs(linear + 2 * curvature * distance)
    reach = max(distance, width - distance)
    error = reach if not steepness or _jumps(times, margin, index) else min(neglected / steepness, reach)
    return Crossing(start + distance, start, end, error, after > before)


def crossings(times: Sequence[float], margin: Sequence[float]) -> list[Crossing]:
    return [_crossing(times, margin, index) for index in range(1, len(margin))
            if (margin[index - 1] > 0) != (margin[index] > 0)]


def _band_crossings(times: Sequence[float], above_low: Sequence[float],
                    above_high: Sequence[float]) -> list[tuple[Crossing, bool]]:
    """Crossings of both levels in time order; the flag marks the upper level."""
    marked = [(crossing, False) for crossing in crossings(times, above_low)]
    marked += [(crossing, True) for crossing in crossings(times, above_high)]
    # Within one step a rise meets the lower level first and a fall the upper one.
    return sorted(marked, key=lambda item: (item[0].time_s, item[1] == item[0].rising))


def _switched(initial: int, found: Iterable[Crossing], levels: Sequence[Setting], begins_s: float) -> tuple[int, list[Change]]:
    """Every crossing sets the level to its direction, and a setting to its own. One at the beginning is the first level."""
    value = initial = next((level for time_s, level in levels if time_s <= begins_s), initial)
    changes = [Change(int(crossing.rising), crossing) for crossing in found]
    changes += [Change(level, Crossing(time_s, time_s, time_s, 0.0, bool(level)), was_set=True) for time_s, level in levels if time_s > begins_s]
    kept = []
    for change in sorted(changes, key=lambda item: item.crossing.time_s):
        if change.value != value:
            value = change.value
            kept.append(change)
    return initial, kept


def settled(times: Sequence[float], above_low: Sequence[float], above_high: Sequence[float],
            levels: Sequence[Setting] = ()) -> tuple[int, list[Change]]:
    """Keep the last guaranteed level until the other one is reached: the latest possible switching."""
    acting = (crossing for crossing, upper in _band_crossings(times, above_low, above_high) if crossing.rising == upper)
    return _switched(int(above_high[0] > 0), acting, levels, times[0])


def eager(times: Sequence[float], above_low: Sequence[float], above_high: Sequence[float],
          levels: Sequence[Setting] = ()) -> tuple[int, list[Change]]:
    """Take the other level as soon as the last guaranteed one is left: the earliest possible switching."""
    return _switched(int(above_low[0] > 0), (crossing for crossing, _ in _band_crossings(times, above_low, above_high)), levels, times[0])


def _turns(shares: Sequence[float], widths: Sequence[float], error_v: float) -> bool:
    """Whether a curve goes both ways by more than the solver's error. It is a share of a range with these widths."""
    lowest = highest = shares[0]
    rises = falls = False
    for share, width in zip(shares, widths, strict=True):
        rises |= (share - lowest) * width > error_v + _ROUNDING_V
        falls |= (highest - share) * width > error_v + _ROUNDING_V
        lowest, highest = min(lowest, share), max(highest, share)
    return rises and falls


def band_visits(times: Sequence[float], above_low: Sequence[float], above_high: Sequence[float], error_v: float) -> list[Visit]:
    """Every stay between the two levels. A turn that the solver's error could make is none."""
    widths = [low - high for low, high in zip(above_low, above_high, strict=True)]
    shares = [min(max(low / width, 0.0), 1.0) if width > 0 else 0.0 for low, width in zip(above_low, widths, strict=True)]
    # Every crossing enters or leaves the range between the levels, from or to the level it crosses.
    ends = [(crossing.time_s, int(upper)) for crossing, upper in _band_crossings(times, above_low, above_high)]
    if above_low[0] > 0 and not above_high[0] > 0:
        ends.insert(0, (times[0], None))
    if len(ends) % 2:
        ends.append((times[-1], None))
    visits = []
    for (start_s, entered), (end_s, left) in zip(ends[::2], ends[1::2], strict=True):
        first, last = bisect_right(times, start_s), bisect_left(times, end_s)
        curve = [shares[0] if entered is None else entered, *shares[first:last], shares[-1] if left is None else left]
        turns = _turns(curve, [widths[max(first - 1, 0)], *widths[first:last], widths[min(last, len(widths) - 1)]], error_v)
        visits.append(Visit(start_s, end_s, entered, left, turns))
    return visits


def spans(times: Sequence[float], margin: Sequence[float]) -> list[Span]:
    """The times during which the margin is positive."""
    edges = [crossing.time_s for crossing in crossings(times, margin)]
    if margin[0] > 0:
        edges.insert(0, times[0])
    if margin[-1] > 0:
        edges.append(times[-1])
    return [Span(start, end) for start, end in zip(edges[::2], edges[1::2], strict=True)]
