"""Exploratory AQY212S PhotoMOS approximation, not a qualification model."""

import math

from ..connectivity import Element

TERMINALS = ("anode", "cathode", "a", "b")
CURRENTS = ("led", "contact")
FAULTS = ("led_open", "contact_short", "contact_open")
DEFAULTS = {
    "on_resistance": 0.83,
    "off_resistance": 60e6,
    "operate_current": 0.9e-3,
    "release_current": 0.85e-3,
    "turn_on_time": 0.65e-3,
    "turn_off_time": 0.08e-3,
}
LIMITATIONS = [
    ("Typical behavioral approximation, not measured validation. The contact closes after the turn-on time above the "
     "operate current and opens after the turn-off time below the release current; between the two it keeps its state. "
     "Pulses shorter than that add up, as charge on the gate of the output transistors."),
    "The switching times are those at 5 mA of LED current. At another current, declare the times of its datasheet curve.",
    ("A contact that takes away the current of its own LED chatters at a pace that is indicative only, or the run is "
     "refused. A real one can stay partly closed and heat up."),
    "No output capacitance, thermal behavior, isolation breakdown or LED reverse breakdown.",
]
VERSIONS = {
    "1": {
        "digest": "c714e161aa5237e7247484d66037fc5a05e2c4a4286bc20f46a6a250b373a32c",
        "known_fault": ("The contact can close, and stay closed, although the LED current never reaches the operate "
                        "current, for example behind a transistor that switches the LED."),
        "limitations": [
            "Typical behavioral approximation; switching times are 50% delays, not measured validation.",
            "No output capacitance, thermal behavior, isolation breakdown or LED reverse breakdown.",
        ],
    },
    "2": {},
}
# The gate charge runs on a 100 V scale. A switch element tolerates a 50 mV change per solver step, 0.05 % of it.
_FULL_V = 100


def validate(parameters: dict) -> None:
    if set(parameters) != set(DEFAULTS):
        raise ValueError("invalid PhotoMOS parameters")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
           or not 1e-12 <= v <= 1e12 for v in parameters.values()):
        raise ValueError("PhotoMOS parameters must be finite, positive and bounded")
    if parameters["release_current"] >= parameters["operate_current"]:
        raise ValueError("release current must be below operate current")


def emit(part: Element, index: int, fault: str | None) -> list[str]:
    p = part.parameters
    validate(p)
    if fault is not None and fault not in FAULTS:
        raise ValueError("unsupported PhotoMOS fault")
    anode, cathode, a, b = part.nodes
    z = f"z{index}"
    led, contact = f"led{z}", f"contact{z}"
    lines = [f"vled{z} {anode} {led} 0", f"vcontact{z} {a} {contact} 0"]
    if fault != "led_open":
        lines += [f".model ledmodel{z} d(is=1e-15 n=1.5)",
                  f"dled{z} {led} {cathode} ledmodel{z}"]
    if fault == "contact_short":
        return [*lines, f"rcontact{z} {contact} {b} 1e-6"]
    if fault == "contact_open":
        return lines
    drive, half = (_switched_drive, 0.5) if part.manifest.get("version") == "1" else (_gate_charge, _FULL_V / 2)
    return [
        *lines,
        *drive(p, z),
        (f".model outputsw{z} sw(ron={p['on_resistance']:.17g} "
         f"roff={p['off_resistance']:.17g} vt={half:.17g} vh=0)"),
        f"scontact{z} {contact} {b} state{z} 0 outputsw{z}",
    ]


def _time_constants(p: dict) -> tuple[float, float]:
    """A charge that starts empty or full is at one half after the declared turn-on or turn-off time."""
    return p["turn_on_time"] / math.log(2), p["turn_off_time"] / math.log(2)


def _gate_charge(p: dict, z: str) -> list[str]:
    """Charge the gate above the operate current, discharge it below the release current and hold it in between.

    The held charge is the hysteresis. It belongs to the last accepted time point, so an iterate that the solver
    discards leaves nothing behind.
    """
    on_tau, off_tau = _time_constants(p)
    led, state = f"i(vled{z})", f"v(state{z})"
    return [
        # The error control of the solver allows for the charge of a state. This bias keeps it away from zero: without
        # it, at tight tolerances, no step is short enough for a charge that starts to move.
        f"vbias{z} bias{z} 0 -{_FULL_V}",
        f"cstate{z} state{z} bias{z} 1u",
        f"rstate{z} state{z} 0 1e12",
        (f"bstate{z} 0 state{z} i=1u*({led}>{p['operate_current']:.17g} ? ({_FULL_V}-{state})/{on_tau:.17g} : "
         f"({led}<{p['release_current']:.17g} ? -{state}/{off_tau:.17g} : 0))"),
    ]


def _switched_drive(p: dict, z: str) -> list[str]:
    """Version 1: a switch whose hysteresis also remembers iterates that the solver discarded."""
    midpoint = (p["operate_current"] + p["release_current"]) * 500
    hysteresis = (p["operate_current"] - p["release_current"]) * 500
    on_tau, off_tau = _time_constants(p)
    return [
        f"hcontrol{z} sense{z} 0 vled{z} 1000",
        f"vhigh{z} high{z} 0 1",
        f".model inputsw{z} sw(ron=1 roff=1e12 vt={midpoint:.17g} vh={hysteresis:.17g})",
        f"sinput{z} high{z} target{z} sense{z} 0 inputsw{z}",
        f"rtarget{z} target{z} 0 1000",
        f"cstate{z} state{z} 0 1",
        (f"bstate{z} 0 state{z} i=(v(target{z})>0.5) ? "
         f"(1-v(state{z}))/{on_tau:.17g} : -v(state{z})/{off_tau:.17g}"),
    ]
