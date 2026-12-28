"""Typical TPS3808G01 approximation with CT open and MR tied to VDD."""

import math

from ..characterization.records import Assumption, Limit
from ..connectivity import Element
from .decisions import doubt_guard, margin
from .supervisor import (
    RELEASED_RIPPLE,
    SHORTEST_NOTICE_S,
    Monitor,
    _schmitt,
    check_shortest,
    delayed_reset,
    open_drain,
    overdrive_speed,
    relative_notice,
    reset_timing_correction,
)

CATEGORY = "supervisor"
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
_RELEASED_TIMING = (
    "Behavioral approximation from typical datasheet values, not measured or qualified; CT must be open and MR tied to VDD. "
    "At every solver setting RESET does what these rules give for the accepted steps, with thresholds within 0.05 % and "
    "times within 1 %. A run that does not decide it is refused. A real part spreads far more, see the limits in the "
    "characterization.")
LIMITATIONS = [
    _RELEASED_TIMING,
    ("A dip counts from the falling threshold of SENSE on, and RESET falls after the assertion delay at 5 % overdrive. That is "
     "also the shortest dip that is noticed. Deeper ones are noticed sooner, as in the datasheet curve at 25 °C. Between the "
     "two thresholds a dip pauses, and visits below add up. Above the rising one, with a valid supply, it is over; a visit "
     "there of less than 1 % of the shortest time of the part, 20 ns with these values, may be overlooked or count in part. "
     "A supply below its minimum is noticed after the same time, which is an assumption."),
    ("Every further crossing of the falling threshold of SENSE or of the minimum of the supply within one dip can add an "
     "error of 0.1 % of that shortest time, 2 ns with these values. With many short visits, set max_step_s well below the "
     "shortest time that SENSE and the supply stay on either side of these levels."),
    RELEASED_RIPPLE,
    ("RESET is released the release delay after SENSE has passed the rising threshold with a valid supply, counted anew after "
     "every noticed dip."),
    "Below the power-on voltage the output is not characterized. Supply current and output leakage are not modelled.",
]
_DATASHEET = "TI TPS3808 datasheet SBVS050N, https://www.ti.com/lit/ds/symlink/tps3808.pdf"
VERSIONS = {
    "1": {
        "digest": "46a1d20e4d0d266eedf2dac8ec3ae5548a2010dbaad9fc1f2a830b38f9c7a1fd",
        "known_fault": ("On a supply of 1.8 V, which the part allows, RESET can stay low for good, and after a dip of "
                        "10 us it can be released in under 7 ms instead of 20 ms."),
        "cured_by": "2",
        "limitations": [
            "Typical behavioral approximation, not measured or qualified; CT must be open and MR tied to VDD.",
            "Supply validity is smoothed at the specified minimum VDD; reset sink and propagation are approximations.",
            "Below POR the output is not characterized.",
        ],
    },
    "2": {
        "digest": "42500f66c2c39e2be484a8c41d58b94722beca1baccdbdfd714135ba6d366be1",
        "limitation_correction": reset_timing_correction(_RELEASED_TIMING),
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
_SHARPNESS = 500  # Inputs are followed within this fraction of the shortest time of the part.
_SUPPLY_MARGIN_V, _SUPPLY_HYSTERESIS_V = 0.05, 0.05


def validate(parameters: dict) -> None:
    for name, value in parameters.items():
        if name not in _BOUNDS or isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"invalid TPS3808 parameter: {name}")
        low, high = _BOUNDS[name]
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"invalid TPS3808 parameter: {name}")


def guards(part: Element, index: int) -> list[dict]:
    return [] if part.manifest.get("version") == "1" else [doubt_guard(part.ref, f"belowz{index}", "SENSE or VDD")]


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
    check_shortest(part, "assertion_delay", SHORTEST_NOTICE_S)
    supply, sensed = f"v({vdd},{ground})", f"v({sense},{ground})"
    falling, rising, off, on = (f"{name}z{index}" for name in ("falling", "rising", "off", "on"))
    powered_from = p["valid_voltage"] - _SUPPLY_MARGIN_V
    unpowered, dipped = f"v({off})<0", f"v({falling})<0"
    within = min(p["assertion_delay"] * relative_notice(1, _OVERDRIVE_EXPONENT), p["release_delay"]) / _SHARPNESS
    lines, asserted = delayed_reset(index, Monitor(
        below=f"{unpowered} || {dipped}", above=f"v({on})>0 && v({rising})>0",
        speed=f"max({unpowered},{dipped} ? {overdrive_speed(sensed, p['threshold'], _OVERDRIVE_EXPONENT)} : 0)",
        notice_s=p["assertion_delay"], release_s=p["release_delay"], within_s=within))
    return [
        margin(falling, sensed, p["threshold"]),
        margin(rising, sensed, p["threshold"] * (1 + p["hysteresis"])),
        margin(off, supply, powered_from - _SUPPLY_HYSTERESIS_V),
        margin(on, supply, powered_from),
        *lines,
        *open_drain(index, (reset, ground), asserted, within, supply, (p["por_voltage"], p["sink_resistance"])),
    ]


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
