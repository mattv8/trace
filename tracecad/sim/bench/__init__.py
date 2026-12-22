"""Evaluate assertions against complete simulation waveforms."""

import math
from bisect import bisect_left, bisect_right
from itertools import pairwise
from statistics import fmean


def _interpolate(x, y, position):
    if position < x[0] or position > x[-1]:
        raise ValueError("position outside waveform")
    index = bisect_left(x, position)
    if index == 0 or x[index] == position:
        return y[index]
    fraction = (position - x[index - 1]) / (x[index] - x[index - 1])
    return y[index - 1] + fraction * (y[index] - y[index - 1])


def _step_value(x, y, position):
    if position < x[0] or position > x[-1]:
        raise ValueError("position outside waveform")
    return y[bisect_right(x, position) - 1]


def _window(x, y, assertion, *, digital=False):
    start = assertion.get("start", x[0])
    stop = assertion.get("stop", x[-1])
    if start is None:
        start = x[0]
    if stop is None:
        stop = x[-1]
    if start > stop or start < x[0] or stop > x[-1]:
        raise ValueError("window outside waveform")
    sample = _step_value if digital else _interpolate
    if start == stop:
        return [start], [sample(x, y, start)]
    indexes = [i for i, t in enumerate(x) if start < t < stop]
    return ([start, *(x[i] for i in indexes), stop],
            [sample(x, y, start), *(y[i] for i in indexes), sample(x, y, stop)])


def _crossings(x, y, threshold, rising):
    crossings = []
    for i in range(1, len(x)):
        a, b = y[i - 1], y[i]
        if (a < threshold <= b) if rising else (a > threshold >= b):
            crossings.append(x[i - 1] + (threshold - a) * (x[i] - x[i - 1]) / (b - a))
    return crossings


def _integral(x, y):
    return sum((x[i] - x[i - 1]) * (y[i] + y[i - 1]) / 2 for i in range(1, len(x)))


def _minimum_delay(starts, ends, *, strict=False):
    index = 0
    best = None
    for start in starts:
        while index < len(ends) and (ends[index] <= start if strict else ends[index] < start):
            index += 1
        if index == len(ends):
            break
        delay = ends[index] - start
        best = delay if best is None else min(best, delay)
    if best is None:
        raise ValueError("matching crossings not found")
    return best


def _measure(assertion, x, y, reference, axis):
    metric = assertion["metric"]
    if metric == "at":
        return _interpolate(x, y, assertion["at"])
    if metric == "min":
        return min(y)
    if metric == "max":
        return max(y)
    if metric == "last":
        return y[-1]
    if metric == "mean":
        if axis == "s" and len(x) > 1:
            return _integral(x, y) / (x[-1] - x[0])
        return fmean(y)
    if metric == "rms":
        if axis == "s" and len(x) > 1:
            squared_integral = sum(
                (x[i] - x[i - 1]) * (y[i - 1] ** 2 + y[i - 1] * y[i] + y[i] ** 2) / 3
                for i in range(1, len(x))
            )
            return math.sqrt(squared_integral / (x[-1] - x[0]))
        return math.sqrt(fmean(value * value for value in y))
    if metric == "peak_to_peak":
        return max(y) - min(y)
    if metric == "energy":
        if len(x) < 2:
            raise ValueError("energy requires a time interval")
        return _integral(x, y)
    if metric in ("rise_time", "fall_time"):
        low, high = min(y), max(y)
        if low == high:
            raise ValueError("no transition")
        rising = metric == "rise_time"
        first = _crossings(x, y, low + (0.1 if rising else 0.9) * (high - low), rising)
        second = _crossings(x, y, low + (0.9 if rising else 0.1) * (high - low), rising)
        return _minimum_delay(first, second, strict=True)
    if metric in ("frequency", "duration_above", "delay"):
        threshold = assertion["threshold"]
        rising = _crossings(x, y, threshold, True)
        if metric == "frequency":
            if len(rising) < 2:
                raise ValueError("insufficient cycles")
            return (len(rising) - 1) / (rising[-1] - rising[0])
        if metric == "delay":
            ref_crossings = _crossings(x, reference, threshold, True)
            return _minimum_delay(ref_crossings, rising)
        duration = 0.0
        for i in range(1, len(x)):
            a, b = y[i - 1], y[i]
            width = x[i] - x[i - 1]
            if a >= threshold and b >= threshold:
                duration += width
            elif (a < threshold < b) or (b < threshold < a):
                fraction = (threshold - a) / (b - a)
                duration += width * ((1 - fraction) if b > a else fraction)
        return duration
    if metric == "gain":
        denominator = max(reference) - min(reference)
        if denominator == 0:
            raise ValueError("reference has zero amplitude")
        return (max(y) - min(y)) / denominator
    raise ValueError("unsupported metric")


def evaluate(bench: dict, wave: dict, effects: list[str]) -> list[dict]:
    """Evaluate all assertions, marking unavailable measurements unknown."""
    results = []
    for assertion in bench.get("assertions", []):
        metric = assertion["metric"]
        result = {"name": assertion["id"], "requirement": assertion.get("requirement"),
                  "probe": assertion["probe"], "metric": metric, "unit": None,
                  "minimum": assertion.get("minimum"), "maximum": assertion.get("maximum"),
                  "status": "unknown", "detail": "measurement unavailable"}
        results.append(result)
        try:
            x = wave["x"]
            traces = {trace["name"]: trace for trace in wave["traces"]}
            trace = traces[assertion["probe"]]
            y = trace["values"]
            axis = wave.get("axis")
            digital = wave.get("engine") == "digital"
            time_metrics = {"rise_time", "fall_time", "frequency", "energy", "duration_above", "delay"}
            result["unit"] = ({"rise_time": "s", "fall_time": "s", "frequency": "Hz", "energy": "J",
                               "duration_above": "s", "delay": "s", "gain": ""}.get(metric, trace.get("unit", "")))
            if assertion.get("effect") and assertion["effect"] not in effects:
                result["detail"] = "required effect unavailable"
                continue
            if digital and metric not in {"at", "min", "max", "last"}:
                raise ValueError("unsupported digital metric")
            if metric in time_metrics and axis != "s":
                raise ValueError("metric requires time axis")
            if metric == "energy" and trace.get("unit") != "W":
                raise ValueError("energy requires power")
            if not x or len(x) != len(y) or any(not math.isfinite(v) for v in x + y):
                raise ValueError("invalid waveform")
            if any(a >= b for a, b in pairwise(x)):
                raise ValueError("waveform axis not increasing")
            reference_trace = traces.get(assertion.get("reference"))
            reference = reference_trace["values"] if reference_trace is not None else None
            if assertion.get("reference"):
                if reference is None or len(reference) != len(x) or any(not math.isfinite(v) for v in reference):
                    raise ValueError("invalid reference")
                _, reference = _window(x, reference, assertion, digital=digital)
                if digital and any(value not in (0, 1) for value in reference):
                    raise ValueError("unknown digital reference")
            xx, yy = _window(x, y, assertion, digital=digital)
            if digital and any(value not in (0, 1) for value in yy):
                raise ValueError("unknown digital signal")
            if metric == "gain" and bench.get("analysis") == "ac":
                if axis != "Hz" or reference is None or assertion.get("at") is None:
                    raise ValueError("ac gain requires a frequency and reference")
                frequency = assertion["at"]
                output = _interpolate(xx, [abs(v) for v in yy], frequency)
                input_value = _interpolate(xx, [abs(v) for v in reference], frequency)
                if input_value == 0:
                    raise ValueError("zero reference magnitude")
                value = output / input_value
            else:
                value = (_step_value(xx, yy, assertion["at"]) if digital and metric == "at"
                         else _measure(assertion, xx, yy, reference, axis))
            if not math.isfinite(value):
                raise ValueError("nonfinite measurement")
            minimum, maximum = assertion.get("minimum"), assertion.get("maximum")
            passed = (minimum is None or value >= minimum) and (maximum is None or value <= maximum)
            margins = ([value - minimum] if minimum is not None else []) + ([maximum - value] if maximum is not None else [])
            if any(not math.isfinite(margin) for margin in margins):
                raise ValueError("nonfinite margin")
            status = ("pass" if passed else "fail") if margins else "unknown"
            result.update(status=status, detail="measurement evaluated" if margins else "no acceptance bounds", value=value)
            if margins:
                result["margin"] = min(margins)
        except (ValueError, KeyError, TypeError, OverflowError, ZeroDivisionError):
            continue
    return results
