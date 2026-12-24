"""Typical TPS3808G01 approximation with CT open and MR tied to VDD."""

import math

from ..characterization.records import Assumption, Limit
from ..connectivity import Element
from .supervisor import Monitor, _schmitt, delayed_reset, open_drain, overdrive_speed

TERMINALS = ("reset", "gnd", "mr", "sense", "vdd")
CURRENTS = ("sink",)
FAULTS = ()
DEFAULTS = {
    "threshold": 0.405,
    "hysteresis": 0.015,
    "release_delay": 0.020,
    "assertion_delay": 20e-6,
    "valid_voltage": 1.7,
    "por_voltage": 0.8,
    "sink_resistance": 400.0,
}
LIMITATIONS = [
    ("Behavioral approximation from typical datasheet values, not measured or qualified; CT must be open and MR tied to VDD. "
     "Its thresholds, delays and output are exact, those of a part spread by the limits in its characterization."),
    ("The assertion delay is also the shortest dip that is noticed, at 5 % overdrive. Deeper dips are noticed sooner, as in "
     "the datasheet curve. A supply below its minimum is noticed after the same time, which is an assumption."),
    "Below the power-on voltage the output is not characterized. Supply current and output leakage are not modelled.",
]
_DATASHEET = "TI TPS3808 datasheet SBVS050N, https://www.ti.com/lit/ds/symlink/tps3808.pdf"
VERSIONS = {
    "1": {
        "digest": "46a1d20e4d0d266eedf2dac8ec3ae5548a2010dbaad9fc1f2a830b38f9c7a1fd",
        "known_fault": ("On a supply between 1.7 and 1.9 V, which the part allows, RESET is never released, "
                        "and after a dip of 10 to 50 us it is released before the declared delay."),
        "limitations": [
            "Typical behavioral approximation, not measured or qualified; CT must be open and MR tied to VDD.",
            "Supply validity is smoothed at the specified minimum VDD; reset sink and propagation are approximations.",
            "Below POR the output is not characterized.",
        ],
    },
    "2": {
        "characterization": {
            "part": "TPS3808G01",
            "facts": {name: limit._asdict() for name, limit in {
                "threshold": Limit(0.405 * 0.98, 0.405, 0.405 * 1.02, "V", f"{_DATASHEET} section 6.5"),
                "hysteresis": Limit(None, 0.015, 0.03, "ratio", f"{_DATASHEET} section 6.5"),
                "release_delay": Limit(0.012, 0.020, 0.028, "s", f"{_DATASHEET} section 6.6, CT open"),
                "assertion_delay": Limit(None, 20e-6, None, "s", (
                    f"{_DATASHEET} section 6.6, SENSE to RESET and shortest SENSE pulse, both at 5 % overdrive")),
                "supply_voltage": Limit(1.7, None, 6.5, "V", f"{_DATASHEET} section 6.5; from 1.65 V between 0 and 85 °C"),
                "power_on_reset": Limit(None, None, 0.8, "V", f"{_DATASHEET} section 6.5"),
                "output_low_resistance": Limit(None, None, 400.0, "ohm", f"{_DATASHEET} section 6.5, 0.4 V at 1 mA"),
                "output_leakage": Limit(None, None, 300e-9, "A", f"{_DATASHEET} section 6.5, 6.5 V"),
            }.items()},
            "assumptions": {name: assumption._asdict() for name, assumption in {
                "overdrive_exponent": Assumption(0.8, 0.85, 0.9, "", (
                    "With an offset of 1.5 % overdrive within 6 % of figure 6-5 from 0.5 to 45 % overdrive, relative to its "
                    "value at 5 %. That figure gives 10 us there, the table 20 us.")),
                "supply_hysteresis": Assumption(0.0, 0.05, 0.1, "V", (
                    "The supply counts as valid from 0.05 V below valid_voltage, the 1.65 V of the datasheet at 0 to 85 °C, "
                    "and as invalid below that less this hysteresis. No hysteresis is published.")),
            }.items()},
        },
    },
}
_BOUNDS = {
    "threshold": (0.1, 1),
    "hysteresis": (0.0001, 0.2),
    "release_delay": (1e-5, 1),
    "assertion_delay": (1e-7, 0.01),
    "valid_voltage": (1, 3),
    "por_voltage": (0.1, 1),
    "sink_resistance": (1, 1e6),
}
_OVERDRIVE_EXPONENT = 0.85
_SUPPLY_MARGIN_V, _SUPPLY_HYSTERESIS_V = 0.05, 0.05


def validate(parameters: dict) -> None:
    for name, value in parameters.items():
        if name not in _BOUNDS or isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"invalid TPS3808 parameter: {name}")
        low, high = _BOUNDS[name]
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"invalid TPS3808 parameter: {name}")


def emit(part: Element, index: int, fault: str | None) -> list[str]:
    if fault is not None:
        raise ValueError("unsupported TPS3808 fault")
    validate(part.parameters)
    if part.nodes[TERMINALS.index("mr")] != part.nodes[TERMINALS.index("vdd")]:
        raise ValueError("TPS3808 MR must be tied to VDD")
    p = DEFAULTS | part.parameters
    if part.manifest.get("version") == "1":
        return _smoothed(part, index, p)
    reset, ground, _mr, sense, vdd = part.nodes
    supply, sensed = f"v({vdd},{ground})", f"v({sense},{ground})"
    powered_from = p["valid_voltage"] - _SUPPLY_MARGIN_V
    unpowered, dipped = f"{supply}<{powered_from - _SUPPLY_HYSTERESIS_V:.17g}", f"{sensed}<{p['threshold']:.17g}"
    lines, asserted = delayed_reset(index, Monitor(
        bad=f"{unpowered} || {dipped}",
        good=f"{supply}>{powered_from:.17g} && {sensed}>{p['threshold'] * (1 + p['hysteresis']):.17g}",
        speed=f"max({unpowered},{dipped} ? {overdrive_speed(sensed, p['threshold'], _OVERDRIVE_EXPONENT)} : 0)",
        notice_s=p["assertion_delay"], release_s=p["release_delay"]))
    return [*lines, *open_drain(index, reset, ground, asserted, supply, (p["por_voltage"], p["sink_resistance"]))]


def _smoothed(part: Element, index: int, p: dict) -> list[str]:
    """Version 1: smooth comparators with positive feedback, and a timer that also leaks close to the minimum supply."""
    reset, ground, _mr, sense, vdd = part.nodes
    sense_state, supply_state, timer, ready, prop, sink = (
        f"{name}z{index}" for name in ("sensesv", "supplysv", "timersv", "readysv", "propsv", "sink")
    )
    valid = f"v({sense_state},{ground})*v({supply_state},{ground})"
    return [
        *_schmitt(sense_state, ground, f"v({sense},{ground})",
                  p["threshold"], p["threshold"] * (1 + p["hysteresis"])),
        # No specified supply hysteresis: use the minimum operating VDD, not a regenerative comparator.
        (f"b{supply_state} {supply_state} {ground} v=0.5*"
         f"(1+tanh((v({vdd},{ground})-{p['valid_voltage']:.17g})/0.05))"),
        f"c{timer} {timer} {ground} 1u",
        (f"b{timer} {ground} {timer} i=1u*(({valid})*(1-v({timer},{ground}))"
         f"/{p['release_delay'] / math.log(2):.17g}-(1-({valid}))*v({timer},{ground})/1e-5)"),
        f"r{timer} {timer} {ground} 1g",
        *_schmitt(ready, ground, f"v({timer},{ground})", 0.4, 0.5),
        f"c{prop} {prop} {ground} 1u",
        (f"b{prop} {ground} {prop} i=1u*((({valid})*v({ready},{ground})-v({prop},{ground}))"
         f"/{p['assertion_delay'] / math.log(2):.17g})"),
        f"r{prop} {prop} {ground} 1g",
        f"v{sink} {reset} {sink} 0",
        (f"bsupz{index} {sink} {ground} i=v({sink},{ground})*(1n+"
         f"0.5*(1-tanh((v({prop},{ground})-0.5)/0.02))"
         f"*0.5*(1+tanh((v({vdd},{ground})-{p['por_voltage']:.17g})/0.05))"
         f"/{p['sink_resistance']:.17g})"),
    ]
