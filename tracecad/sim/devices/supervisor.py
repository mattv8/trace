"""Bounded behavioural approximation of the TLV803EA29 supervisor, and the delayed reset it shares with others."""

import math
from dataclasses import dataclass

from ..characterization.records import Assumption, Limit
from ..connectivity import Element

TERMINALS = ("gnd", "reset", "vdd")
CURRENTS = ("sink",)
FAULTS = ()
DEFAULTS = {
    "threshold": 2.93,
    "hysteresis": 0.012,
    "release_delay": 0.2,
    "glitch_immunity": 10e-6,
    "assertion_delay": 30e-6,
    "valid_voltage": 0.7,
    "sink_resistance": 150.0,
}
LIMITATIONS = [
    ("Behavioural approximation from typical datasheet values; not measured or qualified. Its thresholds, delays and "
     "output are exact, those of a part spread by the limits in its characterization."),
    ("A dip is noticed after the glitch immunity at 5 % overdrive. Deeper dips are noticed sooner, as in the datasheet "
     "curve; the effect of the temperature on it is not modelled."),
    "Below the power-on valid voltage the output is not characterized. Supply current and output leakage are not modelled.",
]
_DATASHEET = "TI TLV803E datasheet SLVSES2J, https://www.ti.com/lit/ds/symlink/tlv803e.pdf"
_FIRST_PARAMETERS = {"threshold": 2.93, "hysteresis": 0.012, "release_delay": 0.2, "valid_voltage": 0.7, "sink_resistance": 150.0}
VERSIONS = {
    "1": {
        "digest": "600c8dd46791c81b7ba93b696a5b2e2885f4e668b9f1bd0469e2ac5c93960265",
        "known_fault": ("Without a capacitor on it, RESET can leave its supply rails by many volts when it is released; "
                        "after a dip of 5 to 100 us it is released long before the declared delay, and a delay "
                        "declared as 3 s or more never ends."),
        "parameters": _FIRST_PARAMETERS,
        "limitations": [
            "Behavioural approximation based on the legacy garage model; not measured or qualified.",
            "Reset below the power-on valid voltage and detailed output dynamics are not characterized.",
        ],
    },
    "2": {
        "characterization": {
            "part": "TLV803EA29",
            "facts": {name: limit._asdict() for name, limit in {
                "threshold": Limit(2.871, 2.93, 2.989, "V", f"{_DATASHEET} section 7.5, 2.93 V within 2 %"),
                "hysteresis": Limit(0.009, 0.012, 0.015, "ratio", f"{_DATASHEET} section 7.5"),
                "release_delay": Limit(0.130, 0.200, 0.270, "s", f"{_DATASHEET} section 7.6, delay variant A"),
                "glitch_immunity": Limit(None, 10e-6, None, "s", f"{_DATASHEET} section 7.6, 5 % overdrive"),
                "assertion_delay": Limit(None, 30e-6, 50e-6, "s", f"{_DATASHEET} section 7.6, to 10 % below the threshold"),
                "power_on_reset_voltage": Limit(None, None, 0.7, "V", f"{_DATASHEET} section 7.5"),
                "output_low_resistance": Limit(None, None, 150.0, "ohm", f"{_DATASHEET} section 7.5, 0.3 V at 2 mA"),
                "output_leakage": Limit(None, 100e-9, 350e-9, "A", f"{_DATASHEET} section 7.5, 6 V"),
            }.items()},
            "assumptions": {name: assumption._asdict() for name, assumption in {
                "overdrive_exponent": Assumption(0.55, 0.6, 0.65, "", (
                    "Within 8 % of the 25 °C curve of figure 7-26 from 5 to 50 % overdrive, relative to its value at 5 %. "
                    "That curve starts at 13 us, the table gives 10 us.")),
                "overdrive_offset": Assumption(0.0, 0.015, 0.015, "ratio", (
                    "Keeps the time finite for a supply just below its threshold, where the figure ends. "
                    "Taken from the TPS3808, whose figure shows it.")),
            }.items()},
        },
    },
}
_BOUNDS = {
    "threshold": (0.1, 10),
    "hysteresis": (0.0001, 0.2),
    "release_delay": (1e-5, 10),
    "glitch_immunity": (1e-7, 0.01),
    "assertion_delay": (1e-7, 0.01),
    "valid_voltage": (0.01, 5),
    "sink_resistance": (1, 1e6),
}
_OVERDRIVE_EXPONENT = 0.6
_OVERDRIVE_OFFSET = 0.015
_NOTICED_AT, _ASSERTED_AT = 0.05, 0.10  # Overdrives at which the datasheet states the two times.
_SWITCH_WIDTH_V = 0.05  # Numerical interpolation, not device hysteresis.

# Internal states run on a 100 V scale. A switch element tolerates a 50 mV change per solver step, 0.05 % of it.
_FULL_V = 100
_REST_V = 110  # A finished state rests beyond the level that counts.
_HALF_V = 50


@dataclass(frozen=True)
class Monitor:
    """What decides on a reset: conditions and a relative speed as solver expressions, times in seconds."""

    bad: str  # The supply is below a falling threshold.
    good: str  # The supply is above every rising threshold.
    speed: str  # How fast a dip is noticed, 1 at the overdrive for which notice_s is stated.
    notice_s: float
    release_s: float


def overdrive_speed(voltage: str, threshold: float, exponent: float) -> str:
    """How much faster than at 5 % overdrive a supply below its threshold is noticed."""
    overdrive = f"max(1-{voltage}/{threshold:.17g},0)"
    return f"(({overdrive}+{_OVERDRIVE_OFFSET})/{_NOTICED_AT + _OVERDRIVE_OFFSET:.17g})^{exponent}"


def delayed_reset(index: int, monitor: Monitor) -> tuple[list[str], str]:
    """The states behind a reset output, and the expression that is true while it is asserted.

    `dip` fills while the supply is bad, holds inside the hysteresis band and empties when it is good. Once full,
    the dip is noticed until it is half empty, which leaves `delay` more than enough time to empty completely.
    The reset ends when `delay` is full again. Each state depends on the ones before it only and none feeds back, so
    every solver step has one solution. What must be remembered lies in charges and in a switch with negative
    hysteresis; both go by the last accepted time point, never by an iterate that the solver discards.
    """
    dip, noticed, delay = (f"{name}z{index}" for name in ("dip", "noticed", "delay"))
    empties_s = min(monitor.notice_s, monitor.release_s) / 100
    is_noticed = f"v({noticed})>0.5"
    return [
        # The error control of the solver allows for the charge of a state. This bias keeps that charge away from
        # zero: without it, at tight tolerances, no step is short enough for a rate that jumps.
        f"vbiasz{index} biasz{index} 0 -{_FULL_V}",
        *_state(index, dip, (f"({monitor.bad}) ? {monitor.speed}*{_fill(dip, monitor.notice_s)}"
                             f" : (({monitor.good}) ? -v({dip})/{empties_s:.17g} : 0)"),
                f"(({monitor.good}) ? 0 : {_REST_V})"),
        *_noticed(index, dip, noticed),
        *_state(index, delay, f"{is_noticed} ? -v({delay})/{empties_s / 20:.17g} : {_fill(delay, monitor.release_s)}",
                f"({is_noticed} ? 0 : {_REST_V})"),
        *_resolve_steps(dip, _FULL_V, _HALF_V, -0.5),
        *_resolve_steps(delay, _FULL_V, -0.5),
    ], f"v({delay})<{_FULL_V}"


def _fill(node: str, seconds: float) -> str:
    """A rate per second that reaches the full level after this time, and slows down only beyond it."""
    return f"{_FULL_V / seconds:.17g}*min(({_REST_V}-v({node}))/{(_REST_V - _FULL_V) / 2:.17g},1)"


def _state(index: int, node: str, rate: str, settled: str) -> list[str]:
    """A charge in volts with its rate per second, and the level at which an operating point finds it."""
    return [f"c{node} {node} biasz{index} 1u",
            f"b{node} 0 {node} i=time>0 ? 1u*({rate}) : 1m*({settled}-v({node}))",
            f"r{node} {node} 0 1e12"]


def _noticed(index: int, dip: str, noticed: str) -> list[str]:
    """1 from a full dip until it is half empty.

    A switch with negative hysteresis changes as soon as its control enters the band, going by the last accepted time
    point. Inside the band it is therefore the opposite of the output.
    """
    return [f".model {noticed}m sw(ron=1 roff=1e12 vt={(_FULL_V + _HALF_V) / 2:.17g} vh=-{(_FULL_V - _HALF_V) / 2:.17g})",
            f"vonez{index} onez{index} 0 1",
            f"s{noticed}m onez{index} {noticed}m {dip} 0 {noticed}m",
            f"r{noticed}m {noticed}m 0 1meg",
            f"b{noticed} {noticed} 0 v=v({dip})>{_FULL_V} ? 1 : (v({dip})<{_HALF_V} ? 0 : (v({noticed}m)>0.5 ? 0 : 1))"]


def _resolve_steps(node: str, *thresholds: float) -> list[str]:
    """Unconnected switches whose step limiter makes the solver step finely where a state crosses a threshold.

    One just outside the range of the state does the same where the state arrives at the end of its range.
    """
    lines = []
    for number, threshold in enumerate(thresholds):
        lines += [f".model {node}g{number} sw(ron=1e12 roff=1e12 vt={threshold:.17g} vh=0)", f"s{node}g{number} 0 0 {node} 0 {node}g{number}"]
    return lines


def validate(parameters: dict) -> None:
    for name, value in parameters.items():
        if name not in _BOUNDS or isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"invalid supervisor parameter: {name}")
        low, high = _BOUNDS[name]
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"invalid supervisor parameter: {name}")
    if _propagation(DEFAULTS | parameters) <= 0:
        raise ValueError("supervisor assertion_delay must exceed the time in which a dip is noticed")


def _propagation(p: dict) -> float:
    """From a noticed dip to the output, so that at 10 % overdrive both together take the assertion delay."""
    noticed = p["glitch_immunity"] * ((_ASSERTED_AT + _OVERDRIVE_OFFSET) / (_NOTICED_AT + _OVERDRIVE_OFFSET))**-_OVERDRIVE_EXPONENT
    return p["assertion_delay"] - noticed


def _schmitt(name: str, ground: str, expression: str, low: float, high: float) -> list[str]:
    centre, half = (low + high) / 2, max((high - low) / 2, 2e-3)
    return [
        f"c{name} {name} {ground} 1n",
        (f"b{name} {ground} {name} i=0.0002*(0.5*(1+tanh({8 / half:.17g}"
         f"*(({expression})-{centre:.17g}+{half:.17g}*(2*v({name},{ground})-1))))-v({name},{ground}))"),
        f"r{name} {name} {ground} 1g",
    ]


def emit(part: Element, index: int, fault: str | None) -> list[str]:
    if fault is not None:
        raise ValueError("unsupported supervisor fault")
    validate(part.parameters)
    if part.manifest.get("version") == "1":
        return _smoothed(part, index)
    p = DEFAULTS | part.parameters
    ground, reset, vdd = part.nodes
    supply = f"v({vdd},{ground})"
    lines, asserted = delayed_reset(index, Monitor(
        bad=f"{supply}<{p['threshold']:.17g}", good=f"{supply}>{p['threshold'] * (1 + p['hysteresis']):.17g}",
        speed=overdrive_speed(supply, p["threshold"], _OVERDRIVE_EXPONENT),
        notice_s=p["glitch_immunity"], release_s=p["release_delay"]))
    low = f"lowz{index}"
    falls_s, rises_s = _propagation(p) / math.log(2), min(p["glitch_immunity"], p["release_delay"]) / 100
    return [
        *lines,
        *_state(index, low, f"{asserted} ? ({_FULL_V}-v({low}))/{falls_s:.17g} : -v({low})/{rises_s:.17g}",
                f"({asserted} ? {_FULL_V} : 0)"),
        *_resolve_steps(low, _HALF_V, -0.5),
        *open_drain(index, reset, ground, f"v({low})>{_HALF_V}", supply, (p["valid_voltage"], p["sink_resistance"])),
    ]


def open_drain(index: int, reset: str, ground: str, asserted: str, supply: str, sink: tuple[float, float]) -> list[str]:
    """A transistor to ground that needs the power-on voltage. Its conductance is never negative."""
    valid_voltage, resistance = sink
    pulled = f"v(sinkz{index},{ground})"
    return [
        f"vsinkz{index} {reset} sinkz{index} 0",
        (f"bsupz{index} sinkz{index} {ground} i={pulled}*(({asserted} ? "
         f"0.5*(1+tanh(({supply}-{valid_voltage:.17g})/{_SWITCH_WIDTH_V}))/{resistance:.17g} : 0)+1n)"),
    ]


def _smoothed(part: Element, index: int) -> list[str]:
    """Version 1: smooth comparators with positive feedback, and a timer that needs 100 us to empty."""
    p = _FIRST_PARAMETERS | part.parameters
    ground, reset, vdd = part.nodes
    state, timer, released, sink = (f"{name}z{index}" for name in ("svq", "svt", "svr", "sink"))
    voltage = f"v({vdd},{ground})"
    return [
        *_schmitt(state, ground, voltage, p["threshold"], p["threshold"] * (1 + p["hysteresis"])),
        f"c{timer} {timer} {ground} 1u",
        (f"b{timer} {ground} {timer} i=1u*(v({state},{ground})*(1-v({timer},{ground}))"
         f"/{p['release_delay'] / math.log(2):.17g}-(1-v({state},{ground}))*v({timer},{ground})/2e-5)"),
        f"r{timer} {timer} {ground} 1g",
        # The timer reaches half-scale at the configured release delay.
        *_schmitt(released, ground, f"v({timer},{ground})*v({state},{ground})", 0.4, 0.5),
        f"v{sink} {reset} {sink} 0",
        (f"bsupz{index} {sink} {ground} i=v({sink},{ground})*((1-v({released},{ground}))"
         f"*0.5*(1+tanh(({voltage}-{p['valid_voltage']:.17g})/0.05))/{p['sink_resistance']:.17g}+1n)"),
    ]
