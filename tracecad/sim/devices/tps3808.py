"""Typical TPS3808G01 approximation with CT open and MR tied to VDD."""

import math

from ..connectivity import Element
from .supervisor import _schmitt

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
    "Typical behavioral approximation, not measured or qualified; CT must be open and MR tied to VDD.",
    "Supply validity is smoothed at the specified minimum VDD; reset sink and propagation are approximations.",
    "Below POR the output is not characterized.",
]
_BOUNDS = {
    "threshold": (0.1, 1),
    "hysteresis": (0.0001, 0.2),
    "release_delay": (1e-5, 1),
    "assertion_delay": (1e-7, 0.01),
    "valid_voltage": (1, 3),
    "por_voltage": (0.1, 1),
    "sink_resistance": (1, 1e6),
}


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
    p = DEFAULTS | part.parameters
    reset, ground, mr, sense, vdd = part.nodes
    if mr != vdd:
        raise ValueError("TPS3808 MR must be tied to VDD")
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
