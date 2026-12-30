"""Bounded behavioural approximation of the TLV803EA29 supervisor, and the delayed reset it shares with others."""

import math
from dataclasses import dataclass

from ..characterization.records import Assumption, Limit
from ..connectivity import Element
from .decisions import decision, doubt, doubt_guard, held, margin, reference, timer, yes

CATEGORY = "supervisor"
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
_RELEASED_TIMING = (
    "Behavioural approximation from typical datasheet values; not measured or qualified. At every solver setting RESET "
    "does what these rules give for the accepted steps, with thresholds within 0.05 % and times within 1 %. A run that "
    "does not decide it is refused. A real part spreads far more, see the limits in the characterization.")
RELEASED_RIPPLE = (
    "For a ripple on a dip, or a dip in several pieces with slopes, set max_step_s to a tenth of a period or slope. With "
    "coarser steps the count was up to 5 % too low, so a dip that should reset may not. A dip in one piece needs no such "
    "care, whatever its slopes.")
LIMITATIONS = [
    _RELEASED_TIMING,
    ("A dip counts from the falling threshold on. It is noticed after the glitch immunity at 5 % overdrive and sooner when "
     "it is deeper, as in the datasheet curve at 25 °C. Between the two thresholds it pauses, and visits below add up. Above "
     "the rising threshold it is over; a visit there of less than 1 % of the shortest time of the part, 20 ns with these "
     "values, may be overlooked or count in part."),
    ("Every further crossing of the falling threshold within one dip can add an error of 0.1 % of that shortest time, 2 ns "
     "with these values. With many short visits, set max_step_s well below the shortest time that the supply stays on either "
     "side of the threshold."),
    RELEASED_RIPPLE,
    ("RESET falls so long after a dip was noticed that both together take the assertion delay at 10 % overdrive. It is "
     "released the release delay after the supply has passed the rising threshold, counted anew after every noticed dip."),
    "Below the power-on valid voltage the output is not characterized. Supply current and output leakage are not modelled.",
]


def reset_timing_correction(timing: str) -> dict:
    """The released text stays in the manifest, including the two statements corrected here."""
    return {
        "visual_kind": "solver_step",
        "message": ("Correction to “at every solver setting”: coarse steps can make RESET assert early, late or not at all. "
                    "Set max_step_s to at most a tenth of the shortest ripple period or slope, and well below the time "
                    "spent on either side of a threshold. Refine and compare even for a single curved dip. "
                    "The earlier 5 % undercount is not a timing bound. A refused run gives no timing verdict."),
        "replacements": {
            timing: timing.replace("At every solver setting", "With sufficiently resolved inputs,"),
            RELEASED_RIPPLE: ("Refine max_step_s and compare RESET timing, including for a single curved dip. "
                              "The earlier observation of a 5 % undercount is not a bound on timing error."),
        },
    }


_DATASHEET = "TI TLV803E datasheet SLVSES2J, https://www.ti.com/lit/ds/symlink/tlv803e.pdf"
_FIRST_PARAMETERS = {"threshold": 2.93, "hysteresis": 0.012, "release_delay": 0.2, "valid_voltage": 0.7, "sink_resistance": 150.0}
VERSIONS = {
    "1": {
        "digest": "600c8dd46791c81b7ba93b696a5b2e2885f4e668b9f1bd0469e2ac5c93960265",
        "known_fault": ("After a dip of 15 us RESET can be released in under 27 ms instead of 200 ms, and without a capacitor "
                        "on it its voltage can leave the supply rails by more than 5 V at that moment."),
        "cured_by": "2",
        "parameters": _FIRST_PARAMETERS,
        "limitations": [
            "Behavioural approximation based on the legacy garage model; not measured or qualified.",
            "Reset below the power-on valid voltage and detailed output dynamics are not characterized.",
        ],
    },
    "2": {
        "digest": "78b50d42cefd8799484e8836a5321c1e8fab50861823b07313e37e9968164b7e",
        "limitation_correction": reset_timing_correction(_RELEASED_TIMING),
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
_SHARPNESS = 500  # Inputs are followed within this fraction of the shortest time of a part.
SHORTEST_NOTICE_S = 1e-6

_FULL_V = 100
_REST_V = 110  # A finished timer rests beyond the level that counts.
_EMPTY_V = 10


@dataclass(frozen=True)
class Monitor:
    """What decides on a reset: conditions and a relative speed as solver expressions, times in seconds."""

    below: str  # The supply is below a falling threshold.
    above: str  # The supply is above every rising threshold.
    speed: str  # How fast a dip is noticed, 1 at the overdrive for which notice_s is stated.
    notice_s: float
    release_s: float
    within_s: float


def overdrive_speed(voltage: str, threshold: float, exponent: float) -> str:
    """How much faster than at 5 % overdrive a supply below its threshold is noticed."""
    overdrive = f"max(1-{voltage}/{threshold:.17g},0)"
    return f"(({overdrive}+{_OVERDRIVE_OFFSET})/{_NOTICED_AT + _OVERDRIVE_OFFSET:.17g})^{exponent}"


def relative_notice(overdrive: float, exponent: float) -> float:
    """The time in which a dip of this depth is noticed, relative to 5 % overdrive."""
    return ((overdrive + _OVERDRIVE_OFFSET) / (_NOTICED_AT + _OVERDRIVE_OFFSET))**-exponent


def delayed_reset(index: int, monitor: Monitor) -> tuple[list[str], str]:
    """The states behind a reset output, and the expression that is true while it is asserted.

    `dip` fills while the supply is below its threshold, holds inside the hysteresis band and is emptied above it. A
    full one is noticed until it is almost empty, and that lasts long enough to empty `delay` completely. The reset
    ends when `delay` is full again. Each state depends on the ones before it only, so every solver step has one solution.
    """
    shared, below, dip, noticed, delay = (f"{name}z{index}" for name in ("ref", "below", "dip", "noticed", "delay"))
    within = monitor.within_s
    return [
        *reference(shared, within),
        # The decision keeps the steps short where the supply passes its threshold. The dip counts the supply itself, so that
        # visits below add up however short they are.
        *decision(below, shared, monitor.below, within),
        *doubt(below, shared, within),
        # On returning to the band, trap carries half a step of the old emptying rate into a count that should
        # hold. Limit that step too: a tiny residual times a long step can otherwise start the next dip below zero.
        *decision(f"abovez{index}", shared, monitor.above, within),
        *timer(dip, shared, (f"({monitor.below}) ? {monitor.speed}*{fill(dip, monitor.notice_s)}"
                             f" : (({monitor.above}) ? {empty(dip, within)} : 0)"), f"({monitor.above}) ? 0 : {_REST_V}"),
        *_in_small_parts(dip),
        *decision(noticed, shared, f"v({dip})>{_FULL_V} ? 1 : (v({dip})<{_EMPTY_V} ? 0 : {held(noticed)})", within,
                  f"v({dip})>{_FULL_V}"),
        *timer(delay, shared, f"({yes(noticed)}) ? {empty(delay, within / 10)} : {fill(delay, monitor.release_s)}",
               f"({yes(noticed)}) ? 0 : {_REST_V}"),
    ], f"v({delay})<{_FULL_V}"


def _in_small_parts(dip: str) -> list[str]:
    """Resolve a curved valley while the count fills, even without a source corner at its deepest point.

    Space the crossings by one switch step allowance (50 mV in ngspice SWtrunc). A larger scale also
    restricts emptying: at 1.1 counts the smallest allowance is then less than 1/(1.1 * 32) of its lag.
    """
    part = f"{dip}part"
    divisions = 32
    spacing = 0.05
    levels = [f"{n * spacing:g}" for n in range(1, divisions)]
    return [f"b{part} {part} 0 v=v({dip})*{divisions * spacing / _FULL_V:g}",
            *(line for number, level in enumerate(levels) for line in (
                f".model {part}{number} sw(ron=1e12 roff=1e12 vt={level} vh=0)", f"s{part}{number} 0 0 {part} 0 {part}{number}"))]


def fill(node: str, seconds: float) -> str:
    """A rate per second that reaches the full level after this time, and slows down only beyond it."""
    return f"{_FULL_V / seconds:.17g}*min(({_REST_V}-v({node}))/{(_REST_V - _FULL_V) / 2:.17g},1)"


def empty(node: str, lag_s: float) -> str:
    return f"-v({node})/{lag_s:.17g}"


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
    return p["assertion_delay"] - p["glitch_immunity"] * relative_notice(_ASSERTED_AT, _OVERDRIVE_EXPONENT)


def _schmitt(name: str, ground: str, expression: str, low: float, high: float) -> list[str]:
    centre, half = (low + high) / 2, max((high - low) / 2, 2e-3)
    return [
        f"c{name} {name} {ground} 1n",
        (f"b{name} {ground} {name} i=0.0002*(0.5*(1+tanh({8 / half:.17g}"
         f"*(({expression})-{centre:.17g}+{half:.17g}*(2*v({name},{ground})-1))))-v({name},{ground}))"),
        f"r{name} {name} {ground} 1g",
    ]


def guards(part: Element, index: int) -> list[dict]:
    return [] if part.manifest.get("version") == "1" else [doubt_guard(part.ref, f"belowz{index}", "the watched voltage")]


def check_shortest(part: Element, name: str, limit: float) -> None:
    """Shorter times would need steps that the solver cannot take in a long run. No supervisor is that fast."""
    if part.parameters.get(name, limit) < limit:
        raise ValueError(f"{part.ref}: {name} of {part.parameters[name]:g} s is below {limit:g} s, the shortest that this "
                         "version follows")


def emit(part: Element, index: int, fault: str | None) -> list[str]:
    if fault is not None:
        raise ValueError("unsupported supervisor fault")
    validate(part.parameters)
    if part.manifest.get("version") == "1":
        return _smoothed(part, index)
    check_shortest(part, "glitch_immunity", SHORTEST_NOTICE_S)
    p = DEFAULTS | part.parameters
    propagation = _propagation(p)
    if p["release_delay"] <= propagation:
        raise ValueError(f"{part.ref}: a release_delay of {p['release_delay']:g} s would end before RESET has fallen, which "
                         f"takes {propagation:g} s with this assertion_delay and glitch_immunity")
    ground, reset, vdd = part.nodes
    supply = f"v({vdd},{ground})"
    falling, rising, low = (f"{name}z{index}" for name in ("falling", "rising", "low"))
    within = min(p["glitch_immunity"] * relative_notice(1, _OVERDRIVE_EXPONENT), propagation, p["release_delay"]) / _SHARPNESS
    lines, asserted = delayed_reset(index, Monitor(
        below=f"v({falling})<0", above=f"v({rising})>0", speed=overdrive_speed(supply, p["threshold"], _OVERDRIVE_EXPONENT),
        notice_s=p["glitch_immunity"], release_s=p["release_delay"], within_s=within))
    return [
        margin(falling, supply, p["threshold"]),
        margin(rising, supply, p["threshold"] * (1 + p["hysteresis"])),
        *lines,
        *timer(low, f"refz{index}", f"({asserted}) ? {fill(low, propagation)} : {empty(low, within / 10)}",
               f"({asserted}) ? {_REST_V} : 0"),
        *open_drain(index, (reset, ground), f"{asserted} && v({low})>{_FULL_V}", within, supply,
                    (p["valid_voltage"], p["sink_resistance"])),
    ]


def open_drain(index: int, terminals: tuple[str, str], asserted: str, within: float, supply: str,
               sink: tuple[float, float]) -> list[str]:
    """A transistor from RESET to ground that needs the power-on voltage. Its conductance is never negative."""
    (reset, ground), (valid_voltage, resistance), driven = terminals, sink, f"drivenz{index}"
    pulled = f"v(sinkz{index},{ground})"
    return [
        *decision(driven, f"refz{index}", asserted, within),
        f"vsinkz{index} {reset} sinkz{index} 0",
        (f"bsupz{index} sinkz{index} {ground} i={pulled}*(({yes(driven)} ? "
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
