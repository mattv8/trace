"""Read logic levels from solver samples, keeping the exact context and error of every crossing.

All functions take the margin of a waveform above a level, one value per solver time,
so that a level may itself move with the supply. A margin of zero is not above.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

# A waveform this many times steeper inside a step than on both sides of it jumped somewhere within the step.
_JUMP = 4.0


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
    value: int
    crossing: Crossing


@dataclass(frozen=True)
class Visit:
    """A stay between the guaranteed low and high levels."""

    start_s: float
    end_s: float
    kind: Literal["transition", "runt", "open"]


@dataclass(frozen=True)
class Span:
    """A time during which a margin is positive, and its largest value."""

    start_s: float
    end_s: float
    peak: float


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


def settled(times: Sequence[float], above_low: Sequence[float],
            above_high: Sequence[float]) -> tuple[int, list[Change]]:
    """Keep the last guaranteed level until the other one is reached: the latest possible switching."""
    value = initial = int(above_high[0] > 0)
    changes = []
    for crossing, upper in _band_crossings(times, above_low, above_high):
        if crossing.rising == upper and crossing.rising != bool(value):
            value = int(crossing.rising)
            changes.append(Change(value, crossing))
    return initial, changes


def eager(times: Sequence[float], above_low: Sequence[float],
          above_high: Sequence[float]) -> tuple[int, list[Change]]:
    """Take the other level as soon as the last guaranteed one is left: the earliest possible switching."""
    value = initial = int(above_low[0] > 0)
    changes = []
    for crossing, _ in _band_crossings(times, above_low, above_high):
        if crossing.rising != bool(value):
            value = int(crossing.rising)
            changes.append(Change(value, crossing))
    return initial, changes


def band_visits(times: Sequence[float], above_low: Sequence[float], above_high: Sequence[float]) -> list[Visit]:
    """Every stay between the two levels. It is open when the waveform starts or ends inside it."""
    visits = []
    entered: float | None = times[0] if above_low[0] > 0 and not above_high[0] > 0 else None
    entered_below: bool | None = None
    for crossing, upper in _band_crossings(times, above_low, above_high):
        if entered is None:
            entered, entered_below = crossing.time_s, not upper
            continue
        left_above = upper
        kind = "open" if entered_below is None else "transition" if entered_below == left_above else "runt"
        visits.append(Visit(entered, crossing.time_s, kind))
        entered = entered_below = None
    if entered is not None:
        visits.append(Visit(entered, times[-1], "open"))
    return visits


def spans(times: Sequence[float], margin: Sequence[float]) -> list[Span]:
    """The times during which the margin is positive."""
    edges = [crossing.time_s for crossing in crossings(times, margin)]
    if margin[0] > 0:
        edges.insert(0, times[0])
    if margin[-1] > 0:
        edges.append(times[-1])
    found = []
    index = 0
    for start, end in zip(edges[::2], edges[1::2], strict=True):
        while times[index] < start:
            index += 1
        peak = 0.0
        while index < len(times) and times[index] <= end:
            peak = max(peak, margin[index])
            index += 1
        found.append(Span(start, end, peak))
    return found
