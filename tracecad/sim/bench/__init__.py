"""Evaluate assertions against complete simulation waveforms."""

import math
from array import array
from bisect import bisect_left, bisect_right
from itertools import chain, pairwise
from statistics import fmean

from tracecad.sim.contracts import CHARGE_METRICS, THRESHOLD_CHARGE_METRICS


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
    # The solver's last sample can be a rounding error before the declared end.
    start, stop = (min(edge, x[-1]) if math.isclose(edge, x[-1], rel_tol=1e-9) else edge for edge in (start, stop))
    if start > stop or start < x[0] or stop > x[-1]:
        raise ValueError("window outside waveform")
    sample = _step_value if digital else _interpolate
    if start == stop:
        return [start], [sample(x, y, start)]
    left, right = bisect_right(x, start), bisect_left(x, stop)
    return _within(start, x, left, right, stop), _within(sample(x, y, start), y, left, right, sample(x, y, stop))


def _within(first, values, left, right, last):
    """A part of the values between two others. That of a compact column is made in its final size, without a second copy."""
    if not isinstance(values, array):
        return [first, *values[left:right], last]
    part = array("d", [first]) * (max(0, right - left) + 2)
    memoryview(part)[1:-1] = memoryview(values)[left:max(left, right)]
    part[-1] = last
    return part


def _crossings(x, y, threshold, rising):
    """One by one, because a long run can have more than fit into the memory. The same holds for the intervals below."""
    for i in range(1, len(x)):
        a, b = y[i - 1], y[i]
        if (a < threshold <= b) if rising else (a > threshold >= b):
            yield x[i - 1] + (threshold - a) * (x[i] - x[i - 1]) / (b - a)


def _integral(x, y):
    return sum((x[i] - x[i - 1]) * (y[i] + y[i - 1]) / 2 for i in range(1, len(x)))


def _charge_integral(x, y, sign, threshold, *, excess):
    total = 0.0
    for i in range(1, len(x)):
        a, b = sign * y[i - 1], sign * y[i]
        width = x[i] - x[i - 1]
        if a <= threshold and b <= threshold:
            continue
        if a < threshold:
            width *= (b - threshold) / (b - a)
            a = threshold
        elif b < threshold:
            width *= (a - threshold) / (a - b)
            b = threshold
        total += ((a - threshold) + (b - threshold) if excess else a + b) * width / 2
    return total


def _squared_integral(x, y):
    return sum(
        (x[i] - x[i - 1]) * (y[i - 1] ** 2 + y[i - 1] * y[i] + y[i] ** 2) / 3
        for i in range(1, len(x))
    )


def _threshold_intervals(x, y, threshold, above):
    """Continuous intervals strictly above or below a threshold, in their order."""
    open_interval = None
    for i in range(1, len(x)):
        a, b = y[i - 1], y[i]
        cuts = [x[i - 1], x[i]]
        if min(a, b) < threshold < max(a, b):
            cuts.insert(1, x[i - 1] + (threshold - a) * (x[i] - x[i - 1]) / (b - a))
        for start, stop in pairwise(cuts):
            midpoint = _interpolate(x[i - 1:i + 1], y[i - 1:i + 1], (start + stop) / 2)
            if (midpoint > threshold) if above else (midpoint < threshold):
                if open_interval and open_interval[1] == start and (start != x[i - 1] or a != threshold):
                    open_interval = (open_interval[0], stop)
                else:
                    if open_interval:
                        yield open_interval
                    open_interval = (start, stop)
    if open_interval:
        yield open_interval


def _minimum_delay(starts, ends, *, strict=False):
    best = None
    end = next(ends, None)
    for start in starts:
        while end is not None and (end <= start if strict else end < start):
            end = next(ends, None)
        if end is None:
            break
        delay = end - start
        best = delay if best is None else min(best, delay)
    if best is None:
        raise ValueError("matching crossings not found")
    return best


def _time_in_both(intervals, others):
    """How long two rows of intervals overlap."""
    total = 0.0
    interval, other = next(intervals, None), next(others, None)
    while interval and other:
        total += max(0, min(interval[1], other[1]) - max(interval[0], other[0]))
        if interval[1] <= other[1]:
            interval = next(intervals, None)
        else:
            other = next(others, None)
    return total


def _measure(assertion, x, y, reference, axis):
    metric = assertion["metric"]
    if metric in CHARGE_METRICS:
        if len(x) < 2:
            raise ValueError("charge requires a time interval")
        direction = assertion.get("positive_direction") or "forward"
        if direction not in ("forward", "reverse"):
            raise ValueError("invalid positive direction")
        sign = -1.0 if direction == "reverse" else 1.0
        if metric == "net_charge":
            return sign * _integral(x, y)
        if metric == "reverse_charge":
            sign = -sign
        threshold = assertion["threshold"] if metric in THRESHOLD_CHARGE_METRICS else 0.0
        return _charge_integral(x, y, sign, threshold, excess=metric != "charge_above")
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
            return math.sqrt(_squared_integral(x, y) / (x[-1] - x[0]))
        return math.sqrt(fmean(value * value for value in y))
    if metric == "peak_to_peak":
        return max(y) - min(y)
    if metric == "peak_abs":
        return max(abs(value) for value in y)
    if metric == "i2t":
        if len(x) < 2:
            raise ValueError("i2t requires a time interval")
        return _squared_integral(x, y)
    if metric in {"duration_below", "longest_above", "longest_below", "pulse_count",
                  "below_while_enabled", "settling_time"}:
        if len(x) < 2:
            raise ValueError("metric requires a time interval")
        threshold = assertion["threshold"]
        if metric == "pulse_count":
            return sum(a <= threshold < b for a, b in pairwise(y))
        if metric == "settling_time":
            if threshold < 0:
                raise ValueError("settling tolerance must be nonnegative")
            outside = chain(_threshold_intervals(x, y, y[-1] + threshold, True),
                            _threshold_intervals(x, y, y[-1] - threshold, False))
            return max((end - x[0] for _, end in outside), default=0.0)
        intervals = _threshold_intervals(x, y, threshold, metric == "longest_above")
        if metric == "below_while_enabled":
            if reference is None:
                raise ValueError("reference required")
            return _time_in_both(intervals, _threshold_intervals(x, reference, assertion["reference_threshold"], True))
        durations = (end - start for start, end in intervals)
        return sum(durations) if metric == "duration_below" else max(durations, default=0.0)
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
        if metric == "frequency":
            first, last, cycles = None, None, 0
            for last in _crossings(x, y, threshold, True):
                if first is None:
                    first = last
                else:
                    cycles += 1
            if not cycles:
                raise ValueError("insufficient cycles")
            return cycles / (last - first)
        if metric == "delay":
            direction = assertion.get("direction") or "rising"
            reference_direction = assertion.get("reference_direction") or "rising"
            if direction not in ("rising", "falling") or reference_direction not in ("rising", "falling"):
                raise ValueError("invalid crossing direction")
            reference_threshold = assertion.get("reference_threshold")
            if reference_threshold is None:
                reference_threshold = threshold
            ref_crossings = _crossings(x, reference, reference_threshold, reference_direction == "rising")
            return _minimum_delay(ref_crossings, _crossings(x, y, threshold, direction == "rising"))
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
    return [_evaluated(assertion, bench, wave, effects) for assertion in bench.get("assertions", [])]


def _evaluated(assertion: dict, bench: dict, wave: dict, effects: list[str]) -> dict:
    recorded_from = (bench.get("solver") or {}).get("record_from_s", 0)
    metric = assertion["metric"]
    result = {"name": assertion["id"], "requirement": assertion.get("requirement"),
              "probe": assertion["probe"], "metric": metric, "unit": None,
              "minimum": assertion.get("minimum"), "maximum": assertion.get("maximum"),
              "status": "unknown", "detail": "measurement unavailable"}
    if metric in CHARGE_METRICS:
        direction = assertion.get("positive_direction") or "forward"
        convention = (
            "positive into reference reversal (negated probe current)" if direction == "reverse"
            else "positive in probe reference direction")
        probe = next((item for item in bench.get("probes", []) if item["id"] == assertion["probe"]), {})
        if probe.get("kind") == "device_current" and probe.get("ref") and probe.get("observable"):
            phrase = "out of" if direction == "reverse" else "into"
            convention = f"+I {phrase} {probe['ref']}.{probe['observable']}"
        elif probe.get("kind") == "current" and probe.get("source"):
            convention = (f"+I delivered out of source {probe['source']} (+ terminal)" if direction == "reverse"
                          else f"+I into source {probe['source']} (+ to - branch)")
        result.update(unit="C", positive_direction=direction, sign_convention=convention)
    try:
        if metric in THRESHOLD_CHARGE_METRICS:
            result["threshold"] = float(assertion["threshold"])
            if not math.isfinite(result["threshold"]):
                raise ValueError("invalid threshold")
        x = wave["x"]
        traces = {trace["name"]: trace for trace in wave["traces"]}
        trace = traces[assertion["probe"]]
        y = trace["values"]
        if metric == "delay":
            reference_trace = traces.get(assertion.get("reference"))
            inherited = assertion.get("reference_threshold") is None
            raw_threshold = assertion.get("threshold")
            raw_reference_threshold = raw_threshold if inherited else assertion.get("reference_threshold")
            result.update(reference=assertion.get("reference"),
                          direction=assertion.get("direction") or "rising",
                          reference_direction=assertion.get("reference_direction") or "rising",
                          threshold_unit=trace.get("unit", ""),
                          reference_threshold_unit=(reference_trace or {}).get("unit", trace.get("unit", "")),
                          reference_threshold_inherited=inherited)
            for name, raw in (("threshold", raw_threshold), ("reference_threshold", raw_reference_threshold)):
                try:
                    value = float(raw) if raw is not None else None
                except (TypeError, ValueError, OverflowError):
                    continue
                if value is not None and math.isfinite(value):
                    result[name] = value
        axis = wave.get("axis")
        digital = wave.get("engine") == "digital"
        time_metrics = {"rise_time", "fall_time", "frequency", "energy", "duration_above", "delay",
                        "i2t", "duration_below", "longest_above", "longest_below",
                        "settling_time", "pulse_count", "below_while_enabled", *CHARGE_METRICS}
        result["unit"] = ({"rise_time": "s", "fall_time": "s", "frequency": "Hz", "energy": "J",
                           "duration_above": "s", "duration_below": "s", "delay": "s", "gain": "",
                           "i2t": "A²s", "longest_above": "s", "longest_below": "s",
                           "settling_time": "s", "pulse_count": "", "below_while_enabled": "s",
                           **dict.fromkeys(CHARGE_METRICS, "C")
                           }.get(metric, trace.get("unit", "")))
        if assertion.get("effect") and assertion["effect"] not in effects:
            result["detail"] = "required effect unavailable"
            return result
        if digital and metric not in {"at", "min", "max", "last"}:
            raise ValueError("unsupported digital metric")
        analog_timing_metrics = {"i2t", "duration_below", "longest_above", "longest_below",
                                 "settling_time", "pulse_count", "below_while_enabled", "delay", *CHARGE_METRICS}
        if metric in analog_timing_metrics and bench.get("analysis") not in (None, "tran"):
            raise ValueError("metric requires transient analysis")
        if metric in time_metrics and axis != "s":
            raise ValueError("metric requires time axis")
        if metric == "energy" and trace.get("unit") != "W":
            raise ValueError("energy requires power")
        if (metric == "i2t" or metric in CHARGE_METRICS) and trace.get("unit") != "A":
            raise ValueError("i2t requires current")
        if not x or len(x) != len(y) or any(not math.isfinite(v) for v in chain(x, y)):
            raise ValueError("invalid waveform")
        if any(a >= b for a, b in pairwise(x)):
            raise ValueError("waveform axis not increasing")
        first_needed = assertion.get("at") if metric == "at" else assertion.get("start")
        if recorded_from and (first_needed is None or first_needed < recorded_from):
            raise ValueError("the beginning of the checked window was not recorded")
        reference_trace = traces.get(assertion.get("reference"))
        reference = reference_trace["values"] if reference_trace is not None else None
        if assertion.get("reference"):
            if reference is None or len(reference) != len(x) or any(not math.isfinite(v) for v in reference):
                raise ValueError("invalid reference")
            reference = _window(x, reference, assertion, digital=digital)[1]
            if digital and any(value not in (0, 1) for value in reference):
                raise ValueError("unknown digital reference")
        xx, yy = _window(x, y, assertion, digital=digital)
        if metric in CHARGE_METRICS or metric == "delay":
            result["window_s"] = [float(xx[0]), float(xx[-1])]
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
        pass
    return result
