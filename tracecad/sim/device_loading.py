"""Advisories for modeled branch currents against sourced continuous ratings."""

import math
from collections.abc import Mapping, Sequence

from . import models, operating_limits

_TAIL_FRACTION = 0.25
_TERMINAL_FRACTION = 0.10
_SUSTAINED_FRACTION = 0.5


def _rating(manifest: dict, observable: str | None, observables: list[str]) -> dict | None:
    facts = (manifest.get("characterization") or {}).get("facts") or {}
    names = []
    if manifest["kind"] == "fuse0466" and observable == "fuse":
        names.append("rated_current")
    if len(observables) == 1:
        names.append("continuous_current")
    if observable == "output":
        names.append("max_output_current")
    for name in names:
        fact = facts.get(name)
        if (isinstance(fact, dict) and fact.get("unit") == "A" and fact.get("source")
                and isinstance(fact.get("max"), (int, float)) and math.isfinite(fact["max"]) and fact["max"] > 0):
            result = dict(fact)
            if name == "rated_current" and manifest["kind"] == "fuse0466":
                result["max_unrerated_temp_c"] = 40.0
                result["conditions"] = ("25 °C nominal continuous; model does not open below 1.17 A at 25 °C; "
                                        "published rerating applies above 40 °C")
            return result
    return None


def plan_loading(compiled: dict, bench: dict, corner: dict) -> list[dict]:
    """Plan only packaged, unfaulted currents for a supported analysis."""
    if bench.get("analysis") not in ("op", "dc", "tran"):
        return []
    plan = []
    for index, (ref, manifest) in enumerate(compiled.get("models", {}).items()):
        if ref in (corner.get("faults") or {}) or manifest.get("kind") not in models.DEVICES:
            continue
        observables = operating_limits.currents(manifest)
        for observable in observables or [None]:
            rating = _rating(manifest, observable, observables)
            plan.append({
                "ref": ref, "index": index, "model": manifest["id"], "kind": manifest["kind"],
                "version": manifest.get("version"), "mpn": manifest.get("mpn"), "observable": observable,
                "vector": operating_limits.device_current_vector(observable, index) if observable and rating else None,
                "rating_fact": rating,
            })
    return plan


def sensed_vectors(plan: list[dict]) -> list[str]:
    """Vectors needed to evaluate the planned currents, in first-use order."""
    return list(dict.fromkeys(item["vector"] for item in plan if item.get("vector")))


def _above(width: float, a: float, b: float, limit: float) -> float:
    if a > limit and b > limit:
        return width
    if (a > limit) != (b > limit):
        return width * ((a - limit) / (a - b) if a > limit else (b - limit) / (b - a))
    return 0.0


def _measure(x: Sequence[float], samples: Sequence[float], transient: bool, limit: float | None) -> tuple | None:
    first = abs(float(samples[0]))
    if not math.isfinite(first):
        return None
    peak = previous = first
    area = terminal_area = duration = tail_duration = terminal_duration = 0.0
    start = float(x[-1]) - _TAIL_FRACTION * (float(x[-1]) - float(x[0])) if transient else 0.0
    terminal_start = float(x[-1]) - _TERMINAL_FRACTION * (float(x[-1]) - float(x[0])) if transient else 0.0
    for index in range(1, len(samples)):
        current = abs(float(samples[index]))
        if not math.isfinite(current):
            return None
        peak = max(peak, current)
        if transient:
            left, right = float(x[index - 1]), float(x[index])
            if limit is not None:
                duration += _above(right - left, previous, current, limit)
            if right > start:
                tail_left = max(left, start)
                tail_value = previous + (current - previous) * (tail_left - left) / (right - left)
                width = right - tail_left
                area += width * (tail_value + current) / 2
                if limit is not None:
                    tail_duration += _above(width, tail_value, current, limit)
            if right > terminal_start:
                terminal_left = max(left, terminal_start)
                terminal_value = previous + (current - previous) * (terminal_left - left) / (right - left)
                width = right - terminal_left
                terminal_area += width * (terminal_value + current) / 2
                if limit is not None:
                    terminal_duration += _above(width, terminal_value, current, limit)
        previous = current
    steady = area / (float(x[-1]) - start) if transient else previous
    terminal_mean = terminal_area / (float(x[-1]) - terminal_start) if transient else previous
    return steady, peak, duration, tail_duration, terminal_mean, terminal_duration, previous


def _entry(item: dict) -> dict:
    fact = item.get("rating_fact") or {}
    maximum = fact.get("max")
    return {
        "ref": item["ref"], "model": item["model"], "version": item.get("version"), "mpn": item.get("mpn"),
        "observable": item.get("observable"), "quantity": "branch_current", "steady_value": None, "peak_value": None,
        "unit": "A", "rating": {"min": None, "max": maximum, "unit": "A"} if maximum is not None else None,
        "conditions": fact.get("conditions"), "source": fact.get("source"), "regime": "insufficient_data",
        "transient_duration_s": None, "message": "No comparable current samples or continuous rating are available.",
    }


def _valid_axis(x: Sequence[float], transient: bool) -> bool:
    if len(x) == 0:
        return False
    previous = float(x[0])
    if not math.isfinite(previous):
        return False
    for index in range(1, len(x)):
        current = float(x[index])
        if not math.isfinite(current) or (transient and current <= previous):
            return False
        previous = current
    return True


def evaluate_loading(plan: list[dict], x: Sequence[float], sensed: Mapping[str, Sequence[float]],
                     bench: dict, corner: dict) -> list[dict]:
    """Evaluate full-resolution samples without changing the reported waveform."""
    columns = {name.lower(): values for name, values in sensed.items()}
    results = []
    transient = bench.get("analysis") == "tran" and len(x) > 1
    valid_axis = _valid_axis(x, transient)
    for item in plan:
        entry = _entry(item)
        results.append(entry)
        vector = item.get("vector")
        samples = columns.get(vector.lower()) if vector else None
        if samples is None or not valid_axis or len(samples) != len(x):
            continue
        fact = item.get("rating_fact") or {}
        limit = fact.get("max")
        measured = _measure(x, samples, transient, limit)
        if measured is None:
            continue
        steady, peak, duration, tail_duration, terminal_mean, terminal_duration, last = measured
        if bench.get("analysis") == "dc" and len(x) > 1:
            steady = peak
        entry.update(steady_value=steady, peak_value=peak)
        if limit is None:
            continue
        ambient = corner.get("temperature_c")
        ambient = operating_limits.REFERENCE_C if ambient is None else ambient
        max_temp = fact.get("max_unrerated_temp_c")
        if max_temp is not None and ambient > max_temp and steady <= limit:
            entry["message"] = f"Temperature rerating above {max_temp:g} °C is required."
            continue
        span = float(x[-1]) - float(x[0])
        sustained = (not transient or (
            tail_duration >= _SUSTAINED_FRACTION * _TAIL_FRACTION * span
            and terminal_mean > limit
            and terminal_duration >= _SUSTAINED_FRACTION * _TERMINAL_FRACTION * span))
        if steady > limit and sustained:
            entry["regime"] = "above_continuous"
            entry["message"] = f"{item['ref']} exceeds its {limit:g} A continuous current rating."
        elif transient and last > limit:
            entry["message"] = "The excursion began near the end of the simulated window before steady state was established."
        elif transient and peak > limit:
            entry["regime"] = "transient_only"
            entry["transient_duration_s"] = duration
            entry["message"] = f"{item['ref']} exceeds its continuous current rating transiently."
        else:
            entry["regime"] = "within_continuous"
            entry["message"] = f"{item['ref']} is within its continuous current rating."
    return results


def loading_diagnostics(advisories: list[dict]) -> list[dict]:
    """Turn sustained overloads into report diagnostics."""
    return [{"code": "DEVICE_LOADING", "ref": item["ref"], "model": item["model"], "message": item["message"]}
            for item in advisories if item["regime"] == "above_continuous"]
