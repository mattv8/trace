"""Adjustable TPS389001 with a board-connected timing capacitor (TI SLVSD65A)."""

from ..characterization.parts import PART_ASSUMPTIONS, PARTS
from ..connectivity import Element
from .decisions import decision, doubt, doubt_guard, margin, timer, yes
from .supervisor import (
    _FULL_V,
    _REST_V,
    Monitor,
    delayed_reset,
    empty,
    fill,
    open_drain,
)

CATEGORY = "supervisor"
TERMINALS = ("sense", "gnd", "mr", "vdd", "ct", "reset")
CURRENTS = ("sink",)
FAULTS = ()
VERSIONS = {
    "1": {"named_in_results": True, "digest": "437f45da3be992d0fd6a43b54bfdfc8dc61d7dd67ebbaa6f3568adaf0b57a625"},
}
_FACTS = PARTS["TPS389001DSER"]
_RANGES = {
    **{key: _FACTS[key] for key in ("threshold", "hysteresis", "ct_current", "ct_threshold")},
    "assertion_delay": PART_ASSUMPTIONS["tps3890_assertion_delay"],
    "sink_resistance": PART_ASSUMPTIONS["tps3890_sink_resistance"],
}
DEFAULTS = {key: limits[1] for key, limits in _RANGES.items()}
LIMITATIONS = [
    ("Exploratory TPS389001DSER supervisor, not measured or qualified. VDD 1.5–5.5 V; SENSE and RESET 0–5.5 V. "
     "RESET is undefined below 0.8 V VDD. Provide an external pull-up; the model uses a fixed sink resistance."),
    ("Start from settled inputs, or ramp VDD for cold startup. Allow 325 µs after VDD reaches 1.5 V. "
     "MR low/high use 0.25/0.7 times VDD. A sustained low MR or invalid supply counts in 250 ns."),
    ("A SENSE dip counts below the falling threshold, pauses in the hysteresis band and clears above the rising one. "
     "The assertion delay is fixed, not a prediction of overdrive, glitch immunity or temperature effects."),
    ("Connect CT to a low-leakage capacitor to GND (up to 22 µF). Once reset conditions clear, allow 25 µs plus "
     "C × ct_threshold / ct_current from empty. CT discharges through 200 ohm. Its voltage after release is approximate. "
     "Supply and input currents and output leakage are not characterized by this model."),
]

_WITHIN_S = _FACTS["mr_delay"].typ / 500


def validate(parameters: dict) -> None:
    for name, value in parameters.items():
        if name not in _RANGES or isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"invalid TPS389001 parameter: {name}")
        low, _, high, *_ = _RANGES[name]
        if not low <= value <= high:
            raise ValueError(f"invalid TPS389001 parameter: {name} must be between {low:g} and {high:g}")


def guards(part: Element, index: int) -> list[dict]:
    return [doubt_guard(part.ref, f"belowz{index}", "SENSE, MR or VDD"),
            doubt_guard(part.ref, f"powerz{index}", "VDD")]


def _startup(index: int, supply: str) -> list[str]:
    """Count startup independently: an already powered part need not wait again after a SENSE dip."""
    shared, power, startup = f"refz{index}", f"powerz{index}", f"startupz{index}"
    valid = f"{supply}>={_FACTS['supply_voltage'].min:.17g}"
    return [
        *decision(power, shared, valid, _WITHIN_S),
        *doubt(power, shared, _WITHIN_S),
        *timer(startup, shared, f"{valid} ? {fill(startup, _FACTS['startup_delay'].typ)} : {empty(startup, _WITHIN_S)}",
               f"{valid} ? {_REST_V} : 0"),
    ]


def emit(part: Element, index: int, fault: str | None) -> list[str]:
    if fault is not None:
        raise ValueError("unsupported TPS389001 fault")
    validate(part.parameters)
    p = DEFAULTS | part.parameters
    sense, ground, mr, vdd, ct, reset = part.nodes
    supply, manual, sensed, timing = (f"v({node},{ground})" for node in (vdd, mr, sense, ct))
    falling, rising = f"fallingz{index}", f"risingz{index}"
    forced = f"v(startupz{index})<{_FULL_V} || {manual}<0.25*{supply}"
    lines, asserted = delayed_reset(index, Monitor(
        below=f"({forced}) || v({falling})<0",
        above=f"v(startupz{index})>={_FULL_V} && {manual}>=0.7*{supply} && v({rising})>0",
        speed=f"(({forced}) ? {p['assertion_delay'] / _FACTS['mr_delay'].typ:.17g} : 1)",
        notice_s=p["assertion_delay"], release_s=_FACTS["release_delay"].typ, within_s=_WITHIN_S))

    # RESET stays low when CT starts charging. Give that transition its own decision so the
    # solver cannot count a long step of charge before the 25 µs delay has elapsed.
    discharge = f"dischargez{index}"
    # The external capacitor integrates the charging current. Taper it only beyond the trip level
    # to give the released state a finite operating point, including when no capacitor is fitted.
    charge = f"{p['ct_current']:.17g}*min(1,({p['ct_threshold'] + 0.1:.17g}-{timing})/0.05)"
    return [
        margin(falling, sensed, p["threshold"]),
        margin(rising, sensed, p["threshold"] * (1 + p["hysteresis"])),
        *lines,
        *_startup(index, supply),
        *decision(discharge, f"refz{index}", asserted, _WITHIN_S),
        f"rctz{index} {ct} {ground} 1t",
        f"bctz{index} {ground} {ct} i=({yes(discharge)}) ? -{timing}/{_FACTS['ct_pulldown'].typ:.17g} : {charge}",
        *open_drain(index, (reset, ground), f"({yes(discharge)}) || {timing}<{p['ct_threshold']:.17g}",
                    _WITHIN_S, supply, (_FACTS["power_on_reset"].max, p["sink_resistance"])),
    ]
