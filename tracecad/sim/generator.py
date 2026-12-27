"""A signal generator that a run setting connects to a copy of the bench. The saved design never changes."""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import pairwise

from pydantic import ValidationError

from .contracts import MAX_SAMPLES, Source

_DEFAULT_OHM = 50.0
# A bench source up to this resistance holds its net against a bench instrument, so both together show neither.
_HOLDS_A_NET_OHM = 1000.0
_DEFAULT_EDGE = 0.01  # Of the period of a square, or of the width of a pulse.
_SAMPLES_PER_PERIOD = 100  # A straight line between two samples then misses a sine by at most 0.05 % of its amplitude.
_MAX_POINTS = 4096
_WAVE_KEYS = {
    "dc": {"level"},
    "sine": {"amplitude", "offset", "frequency_hz", "delay_s"},
    "square": {"low", "high", "frequency_hz", "duty_pct", "delay_s", "rise_s", "fall_s"},
    "pulse": {"low", "high", "delay_s", "width_s", "period_s", "rise_s", "fall_s"},
    "points": {"points"},
}
_COMMON_KEYS = {"wave", "output", "net", "ref", "pad", "return", "resistance_ohm", "replaces"}
KEYS = frozenset(f"gen_{key}" for key in _COMMON_KEYS.union(*_WAVE_KEYS.values()))
_NAMES = ("net", "ref", "pad", "return", "replaces")
_UNITS = {"voltage": "V", "current": "A"}
_PREFIXES = ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1.0, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"), (1e-12, "p"))


class Conflict(ValueError):
    """The generator would fight a source of the bench."""

    def __init__(self, source: str, net: str):
        super().__init__(f"GENERATOR_CONFLICT: source {source} already drives {net}; replace it or choose another net")
        self.source = source


@dataclass(frozen=True)
class Generator:
    """Where the generator of a run sits. `source_id` names it among the sources of the bench it was applied to."""

    source_id: str
    text: str
    net: str
    ref: str | None
    pad: str | None
    excess: str | None = None  # Why only a run with an allowance can show every period.

    @property
    def report(self) -> dict:
        return {"text": self.text, "net": self.net, "ref": self.ref, "pad": self.pad}


@dataclass(frozen=True)
class _Shape:
    source: dict  # Fields of a bench source.
    text: str
    period_s: float | None = None


def is_wanted(settings: Mapping) -> bool:
    return any(key in KEYS for key in settings)


def apply(design: dict, bench: dict, corner: dict, settings: Mapping) -> tuple[dict, dict, Generator]:
    """The bench and corner with the generator among the sources, for settings that ask for one."""
    given = {key.removeprefix("gen_"): value for key, value in settings.items() if key in KEYS}
    wave, output = given.get("wave"), given.get("output", "voltage")
    _check_text(given)
    if wave not in _WAVE_KEYS:
        raise _shape(f"choose a wave from {', '.join(_WAVE_KEYS)}")
    if output not in _UNITS:
        raise _shape("the output is a voltage or a current")
    if foreign := sorted(given.keys() - _COMMON_KEYS - _WAVE_KEYS[wave]):
        raise _shape(f"a {wave} wave has no {foreign[0]}")
    _check_analysis(bench["analysis"], wave)
    net, pin, back = _target(design, given)
    replaced = _replaced(bench, given)
    kept = [source for source in bench["sources"] if source["id"] != replaced]
    if output == "voltage":
        _refuse_conflict(kept, corner, net, back, design["simulation_spec"]["ground"])
    shape = _shaped(given, wave, _UNITS[output], bench)
    source_id = replaced or _free_id(kept)
    ends = {"id": source_id, "net": net, "return_net": back}
    if output == "current":
        if "resistance_ohm" in given:
            raise _shape("a current output has no series resistance")
        drawn = _negated(shape.source)
        # A bench source of this kind draws its value from the net, and holds one value. Its wave goes beside it.
        source, text = {**ends, "kind": "current", "value": drawn["value"], "wave": drawn}, f"{shape.text}, current into "
    else:
        resistance = _number(given, "resistance_ohm", _DEFAULT_OHM, above=0)
        source, text = {**ends, **shape.source, "resistance_ohm": resistance}, f"{shape.text}, {_plain(resistance)} ohm into "
    _validated({**ends, **shape.source})
    if pin:
        source["at"] = {"ref": pin[0], "pad": pin[1]}
    text += ".".join(pin) if pin else net
    applied, excess = {**bench, "sources": [*kept, source]}, None
    if shape.period_s:
        applied["solver"], excess = _resolved(bench, shape.period_s)
    ref, pad = pin or (None, None)
    return applied, _without(corner, source_id), Generator(source_id, text, net, ref, pad, excess)


def _shape(problem: str) -> ValueError:
    return ValueError(f"GENERATOR_SHAPE: {problem}")


def _check_text(given: dict) -> None:
    """Settings come from outside as any JSON, so a name can be a list."""
    if not all(isinstance(given.get(key, ""), str) for key in ("wave", "output")):
        raise _shape("the wave and the output are given as text")
    if wrong := [key for key in _NAMES if not isinstance(given.get(key, ""), str)]:
        raise ValueError(f"GENERATOR_TARGET: {wrong[0]} is given as text")


def _check_analysis(analysis: str, wave: str) -> None:
    if analysis == "digital":
        raise ValueError("GENERATOR_TARGET: a digital bench has no voltages; choose an electrical one")
    if wave != "dc" and analysis != "tran" and not (wave == "sine" and analysis == "ac"):
        raise _shape(f"a {wave} wave changes over time, which this {analysis} bench does not show; choose a transient bench")


def _target(design: dict, given: dict) -> tuple[str, tuple[str, str] | None, str]:
    """The net of the output, its pad if one is named, and the net of the return."""
    pads = {component["ref"]: component["pins"] for component in design["components"]}
    nets = {net for pins in pads.values() for net in pins.values() if net}
    net, pin = given.get("net"), None
    if "ref" in given or "pad" in given:
        pin = (given.get("ref"), given.get("pad"))
        found = pads.get(pin[0], {}).get(pin[1])
        if not found or net not in (None, found):
            raise ValueError(f"GENERATOR_TARGET: {pin[0]}.{pin[1]} is no connected pad{f' of {net}' if net else ''}")
        net = found
    back = given.get("return", design["simulation_spec"]["ground"])
    for name in (net, back):
        if name not in nets:
            raise ValueError(f"GENERATOR_TARGET: {'choose a net or a pad' if name is None else f'there is no net {name}'}")
    if net == back:
        raise ValueError(f"GENERATOR_TARGET: the generator would drive {net} against itself")
    return net, pin, back


def _replaced(bench: dict, given: dict) -> str | None:
    name = given.get("replaces")
    if name is not None and name not in {source["id"] for source in bench["sources"]}:
        raise ValueError(f"GENERATOR_TARGET: this bench has no source {name} to replace")
    if name is not None and bench["analysis"] == "dc" and bench["sweep"]["source"] == name:
        # The sweep sets the value of its source at every point, so the level of the generator would never appear.
        raise ValueError(f"GENERATOR_TARGET: this bench sweeps source {name}, so a generator cannot replace it")
    return name


def _free_id(sources: list[dict]) -> str:
    taken, name = {source["id"] for source in sources}, "generator"
    while name in taken:
        name += "_"
    return name


def _refuse_conflict(sources: list[dict], corner: dict, net: str, back: str, ground: str) -> None:
    for source in sources:
        resistance = corner.get("source_resistance_ohm", {}).get(source["id"], source.get("resistance_ohm") or 0)
        ends = source["net"], source.get("return_net", ground)
        if source["kind"] != "current" and resistance <= _HOLDS_A_NET_OHM and (ends[0] == net or ends == (back, net)):
            raise Conflict(source["id"], net)


def _without(corner: dict, source_id: str) -> dict:
    """The corner without what it says about the source that the generator stands in for."""
    keys = ("sources", "source_resistance_ohm", "source_inductance_h")
    return corner | {key: {name: value for name, value in corner[key].items() if name != source_id} for key in keys if key in corner}


def _shaped(given: dict, wave: str, unit: str, bench: dict) -> _Shape:
    if wave == "dc":
        level = _number(given, "level")
        return _Shape({"kind": "dc", "value": level}, f"{_quantity(level, unit)} DC")
    if wave == "sine":
        return _sine(given, unit, bench)
    if wave == "points":
        return _points(given, unit, bench["duration_s"])
    return _pulses(given, wave, unit, bench["duration_s"])


def _sine(given: dict, unit: str, bench: dict) -> _Shape:
    amplitude, offset = _number(given, "amplitude", above=0), _number(given, "offset", 0.0)
    size = f"{_quantity(amplitude, unit)} amplitude" + (f" around {_quantity(offset, unit)}" if offset else "")
    if bench["analysis"] == "ac":
        return _Shape({"kind": "dc", "value": offset, "ac": amplitude}, f"swept sine, {size}")
    frequency, delay = _number(given, "frequency_hz", above=0), _delay(given, bench["duration_s"])
    source = {"kind": "sine", "value": offset, "amplitude": amplitude, "frequency_hz": frequency}
    return _Shape(source | ({"delay_s": delay} if delay else {}), f"{_quantity(frequency, 'Hz')} sine, {size}", 1 / frequency)


def _pulses(given: dict, wave: str, unit: str, duration: float) -> _Shape:
    low, high, delay = _number(given, "low", 0.0), _number(given, "high"), _delay(given, duration)
    if low == high:
        raise _shape("both levels are the same; choose dc")
    levels = _range(low, high, unit)
    if wave == "square":
        frequency, duty = _number(given, "frequency_hz", above=0), _number(given, "duty_pct", 50.0, above=0)
        if duty >= 100:
            raise _shape("the duty cycle lies between 0 and 100 %")
        period, on = 1 / frequency, duty / 100 / frequency
        rise, fall = (_number(given, key, _DEFAULT_EDGE * min(on, period - on), above=0) for key in ("rise_s", "fall_s"))
        # Duty is the share of time toward the second level, between the edge midpoints.
        width, text = on - (rise + fall) / 2, f"{_quantity(frequency, 'Hz')} square, {levels}"
        text += "" if duty == 50 else f", {_plain(duty)} % duty"
    else:
        width = _number(given, "width_s", above=0)
        rise, fall = (_number(given, key, _DEFAULT_EDGE * width, above=0) for key in ("rise_s", "fall_s"))
        # A pulse without a period comes once: the next one would start after the end of the run.
        period = _number(given, "period_s", duration + width + rise + fall, above=0)
        text = f"{_quantity(width, 's')} pulse{' every ' + _quantity(period, 's') if 'period_s' in given else ''}, {levels}"
    if width <= 0 or width + rise + fall > period * (1 + 1e-9):
        raise _shape("the edges and the width do not fit into the period")
    source = {"kind": "pulse", "value": high, "low": low, "delay_s": delay, "rise_s": rise, "fall_s": fall,
              "width_s": width, "period_s": max(period, width + rise + fall)}
    return _Shape(source, text, period if wave == "square" or "period_s" in given else None)


def _points(given: dict, unit: str, duration: float) -> _Shape:
    text = given.get("points")
    if not isinstance(text, str):
        raise _shape("give the points as time,value;time,value")
    pairs = [pair.split(",") for pair in text.split(";") if pair.strip()]
    if not 2 <= len(pairs) <= _MAX_POINTS:
        raise _shape(f"give 2 to {_MAX_POINTS} points")
    try:
        points = [[float(time), float(value)] for time, value in pairs]
    except ValueError:
        raise _shape("give the points as time,value;time,value") from None
    if not all(math.isfinite(number) for point in points for number in point):
        raise _shape("every point needs a finite time and value")
    if points[0][0] < 0 or any(later[0] <= earlier[0] for earlier, later in pairwise(points)):
        raise _shape("the times of the points must start at zero or later and increase")
    if points[0][0] > duration:
        raise _shape("the first point lies after the end of the run")
    values = [value for _, value in points]
    return _Shape({"kind": "pwl", "value": values[0], "points": points},
                  f"{len(points)} points, {_range(min(values), max(values), unit)}")


def _delay(given: dict, duration: float) -> float:
    delay = _number(given, "delay_s", 0.0)
    if not 0 <= delay < duration:
        raise _shape("the delay must end within the run")
    return delay


def _number(given: dict, key: str, default: float | None = None, *, above: float | None = None) -> float:
    value = given.get(key, default)
    if value is None:
        raise _shape(f"{key} is missing")
    try:
        number = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else math.nan
    except OverflowError:
        number = math.inf
    if not math.isfinite(number) or above is not None and number <= above:
        raise _shape(f"{key} must be a finite number{'' if above is None else f' above {above:g}'}")
    return number


def _resolved(bench: dict, period: float) -> tuple[dict, str | None]:
    """Solver settings whose steps show every period, and what is wrong with them for a run without an allowance."""
    solver = bench.get("solver", {})
    step = min(solver.get("max_step_s", bench["step_s"]), period / _SAMPLES_PER_PERIOD)
    recorded = bench["duration_s"] - solver.get("record_from_s", 0)
    excess = None
    if recorded / step > MAX_SAMPLES:
        highest = MAX_SAMPLES / _SAMPLES_PER_PERIOD / recorded
        excess = str(_shape(f"this bench records {_quantity(recorded, 's')}, enough samples for up to {_quantity(highest, 'Hz')}; "
                            "lower the frequency or choose a shorter bench"))
    return {**solver, "max_step_s": step}, excess


def _negated(source: dict) -> dict:
    signed = {key: -source[key] for key in ("value", "low", "amplitude", "ac") if key in source}
    if "points" in source:
        signed["points"] = [[time, -value] for time, value in source["points"]]
    return {**source, **signed}


def _validated(source: dict) -> None:
    try:
        Source.model_validate(source)
    except ValidationError as error:
        raise _shape(error.errors()[0]["msg"].removeprefix("Value error, ")) from None


def _quantity(value: float, unit: str) -> str:
    factor, prefix = _scale(value)
    return f"{_plain(value / factor)} {prefix}{unit}"


def _range(first: float, last: float, unit: str) -> str:
    """Two values in the unit that suits the larger one."""
    factor, prefix = _scale(max(abs(first), abs(last)))
    return f"{_plain(first / factor)} to {_plain(last / factor)} {prefix}{unit}"


def _scale(value: float) -> tuple[float, str]:
    return next(((factor, prefix) for factor, prefix in _PREFIXES if abs(value) >= factor * (1 - 1e-9)), (1.0, ""))


def _plain(value: float) -> str:
    return f"{value:.4g}" if abs(value) < 1e4 else f"{value:g}"
