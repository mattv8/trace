"""Bounded behavioural approximation of the TLV803EA29 supervisor."""

import math

from ..connectivity import Element

TERMINALS = ("gnd", "reset", "vdd")
CURRENTS = ("sink",)
FAULTS = ()
DEFAULTS = {
    "threshold": 2.93,
    "hysteresis": 0.012,
    "release_delay": 0.2,
    "valid_voltage": 0.7,
    "sink_resistance": 150.0,
}
LIMITATIONS = [
    "Behavioural approximation based on the legacy garage model; not measured or qualified.",
    "Reset below the power-on valid voltage and detailed output dynamics are not characterized.",
]
_BOUNDS = {
    "threshold": (0.1, 10),
    "hysteresis": (0.0001, 0.2),
    "release_delay": (1e-5, 10),
    "valid_voltage": (0.01, 5),
    "sink_resistance": (1, 1e6),
}


def validate(parameters: dict) -> None:
    for name, value in parameters.items():
        if name not in _BOUNDS or isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"invalid supervisor parameter: {name}")
        low, high = _BOUNDS[name]
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"invalid supervisor parameter: {name}")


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
    p = DEFAULTS | part.parameters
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
