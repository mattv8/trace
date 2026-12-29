"""Derived values from caller-supplied observations, not qualification."""

import itertools
import math
from typing import Literal


def _finite(value: float, name: str) -> None:
    try:
        valid = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f"{name} must be finite")


def crossing(
    time_s: tuple[float, ...],
    values: tuple[float, ...],
    threshold: float,
    direction: Literal["rising", "falling"],
    *,
    signal_uncertainty: float = 0,
    time_uncertainty_s: float = 0,
) -> tuple[float, float]:
    """Bound one unambiguous sampled crossing; no interpolation is assumed."""
    if not isinstance(time_s, tuple) or not isinstance(values, tuple) or len(time_s) < 2 or len(time_s) != len(values):
        raise ValueError("time and signal must be equal-length tuples with at least two samples")
    for value in (*time_s, *values, threshold, signal_uncertainty, time_uncertainty_s):
        _finite(value, "sample or parameter")
    if direction not in ("rising", "falling") or signal_uncertainty < 0 or time_uncertainty_s < 0:
        raise ValueError("invalid direction or uncertainty")
    if any(right <= left for left, right in itertools.pairwise(time_s)):
        raise ValueError("time must be strictly increasing")
    lower, upper = threshold - signal_uncertainty, threshold + signal_uncertainty
    _finite(lower, "lower threshold")
    _finite(upper, "upper threshold")
    sides = []
    for value in values:
        if value < lower:
            sides.append(-1)
        elif value > upper:
            sides.append(1)
        else:
            raise ValueError("sample overlaps threshold uncertainty")
    transitions = [index for index, (left, right) in enumerate(itertools.pairwise(sides)) if left != right]
    if len(transitions) != 1:
        raise ValueError("crossing is missing or ambiguous")
    index = transitions[0]
    if (sides[index], sides[index + 1]) != ((-1, 1) if direction == "rising" else (1, -1)):
        raise ValueError("crossing direction does not match")
    result = time_s[index] - time_uncertainty_s, time_s[index + 1] + time_uncertainty_s
    for value in result:
        _finite(value, "crossing bound")
    return result


def dc_resistance(voltage_v: float, current_a: float) -> float:
    """Return V/I in ohms for a caller-verified steady DC observation."""
    _finite(voltage_v, "voltage")
    _finite(current_a, "current")
    if current_a == 0:
        raise ValueError("current must be nonzero")
    result = voltage_v / current_a
    _finite(result, "resistance")
    return result


def ramp_inductance(
    mean_voltage_v: float,
    start_current_a: float,
    end_current_a: float,
    start_s: float,
    end_s: float,
    resistance_ohm: float,
) -> float:
    """Return henries using mean voltage and a caller-verified linear current ramp."""
    for value in (mean_voltage_v, start_current_a, end_current_a, start_s, end_s, resistance_ohm):
        _finite(value, "ramp parameter")
    if end_s <= start_s or end_current_a == start_current_a or resistance_ohm < 0:
        raise ValueError("ramp needs a positive duration, nonzero current change and nonnegative resistance")
    duration = end_s - start_s
    change = end_current_a - start_current_a
    _finite(duration, "ramp duration")
    _finite(change, "current change")
    slope = change / duration
    if not math.isfinite(slope) or slope == 0:
        raise ValueError("invalid current slope")
    mean_current = start_current_a / 2 + end_current_a / 2
    result = (mean_voltage_v - resistance_ohm * mean_current) / slope
    _finite(result, "inductance")
    return result
