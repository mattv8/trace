"""Exploratory AQY212S PhotoMOS approximation, not a qualification model."""

import math

from ..connectivity import Element
from .decisions import decision, doubt, doubt_guard, margin, reference, state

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
    ("Typical behavioral approximation, not measured validation. The turn-on time counts from the LED current passing the "
     "operate current to the contact closing, the turn-off time from it passing the release current to the contact "
     "opening. Between the two currents the contact keeps its state. Panasonic measures from the edge of the LED current "
     "to 90 % and 10 % of the load."),
    ("Shorter pulses add up: the charge that moves the contact rises and falls evenly, and an open contact that has rested "
     "closes at half of it. After less than twice the turn-on time the contact therefore opens sooner."),
    ("At every solver setting the contact does what these rules give for the accepted steps, with thresholds within "
     "0.05 % and times within 1 %. Every further crossing of a threshold while a time is being counted can add an error of "
     "0.1 % of the shorter switching time, 80 ns with the typical values. With many short pulses, set max_step_s well below "
     "the shortest time that the current stays on either side of a threshold. A run that does not decide it is refused. A "
     "real part spreads far more."),
    "The switching times are those at 5 mA of LED current. At another current, declare the times of its datasheet curve.",
    ("The contact conducts fully only 0.2 % of the turn-on time after it closes, and begins to open 0.2 % of the turn-off "
     "time early. This is an assumption, no datasheet value. It lowers the current peak into a capacitor, unless that time "
     "is short against the resistance of the loop times the capacitance. If the LED current enters the band between release "
     "and operate within that time, the contact stays partly closed until the current leaves the band. The accuracy of the "
     "switching times does not cover the shape of this edge."),
    ("A contact that takes away the current of its own LED can rest partly closed, as a real one can, or chatter at a pace "
     "that is indicative only, or the run is refused, not always with the relay's name. Which of them happens depends on "
     "the capacitance at the LED and on the solver settings."),
    "No output capacitance, thermal behavior, isolation breakdown or LED reverse breakdown.",
]
VERSIONS = {
    "1": {
        "digest": "c714e161aa5237e7247484d66037fc5a05e2c4a4286bc20f46a6a250b373a32c",
        "known_fault": ("The contact can close and stay closed without its operate current, for example at 2.2 mA where "
                        "3 mA are declared, when a transistor switches the LED."),
        "cured_by": "2",
        "limitations": [
            "Typical behavioral approximation; switching times are 50% delays, not measured validation.",
            "No output capacitance, thermal behavior, isolation breakdown or LED reverse breakdown.",
        ],
    },
    "2": {},
}
# The gate charge runs on a 100 V scale. A switch element tolerates a 50 mV change per solver step, 0.05 % of it.
_FULL_V, _HALF_V = 100, 50
_CLOSING_V = 0.1  # The contact closes evenly while the charge rises this far above the middle, 0.2 % of the turn-on time.
_SHARPNESS = 500  # The LED current is followed within this fraction of the shorter switching time.
_SHORTEST_S, _LONGEST_S = 1e-6, 1.0  # Relays with a photovoltaic driver need 10 us to 10 ms.


def validate(parameters: dict) -> None:
    if set(parameters) != set(DEFAULTS):
        raise ValueError("invalid PhotoMOS parameters")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
           or not 1e-12 <= v <= 1e12 for v in parameters.values()):
        raise ValueError("PhotoMOS parameters must be finite, positive and bounded")
    if parameters["release_current"] >= parameters["operate_current"]:
        raise ValueError("release current must be below operate current")


def guards(part: Element, index: int) -> list[dict]:
    if part.manifest.get("version") == "1":
        return []
    return [doubt_guard(part.ref, f"{name}z{index}", "the LED current") for name in ("lit", "dark")]


def emit(part: Element, index: int, fault: str | None) -> list[str]:
    p = part.parameters
    validate(p)
    if fault is not None and fault not in FAULTS:
        raise ValueError("unsupported PhotoMOS fault")
    anode, cathode, a, b = part.nodes
    z = f"z{index}"
    led, contact = f"led{z}", f"contact{z}"
    drive_side = [f"vled{z} {anode} {led} 0"]
    in_series = [f"vcontact{z} {a} {contact} 0"]
    diode = [] if fault == "led_open" else [f".model ledmodel{z} d(is=1e-15 n=1.5)", f"dled{z} {led} {cathode} ledmodel{z}"]
    if fault == "contact_short":
        return [*drive_side, *in_series, *diode, f"rcontact{z} {contact} {b} 1e-6"]
    if fault == "contact_open":
        return [*drive_side, *in_series, *diode]
    if part.manifest.get("version") == "1":
        return [
            *drive_side, *in_series, *diode,
            *_switched_drive(p, z),
            (f".model outputsw{z} sw(ron={p['on_resistance']:.17g} "
             f"roff={p['off_resistance']:.17g} vt=0.5 vh=0)"),
            f"scontact{z} {contact} {b} state{z} 0 outputsw{z}",
        ]
    _check_times(part)
    return [*drive_side, *diode, *_gate_charge(p, z), *_contact(p, z, a, b)]


def _check_times(part: Element) -> None:
    for name in ("turn_on_time", "turn_off_time"):
        if not _SHORTEST_S <= part.parameters[name] <= _LONGEST_S:
            raise ValueError(f"{part.ref}: {name} of {part.parameters[name]:g} s is outside 1 us to 1 s, "
                             "the range of relays with a photovoltaic driver")


def _gate_charge(p: dict, z: str) -> list[str]:
    """Charge the gate above the operate current, discharge it below the release current and hold it in between.

    The held charge is the hysteresis. It belongs to the last accepted time point, so an iterate that the solver
    discards leaves nothing behind. An even rate takes it from one end to the middle in the declared time.
    """
    shared, charge = f"ref{z}", f"state{z}"
    lit, dark = f"lit{z}", f"dark{z}"
    above, below = f"v(operate{z})>0", f"v(release{z})<0"
    within = min(p["turn_on_time"], p["turn_off_time"]) / _SHARPNESS
    # Even up to the last 0.1 V. A softer end would let the trapezoidal rule swing around it in long steps.
    up = f"{_HALF_V / p['turn_on_time']:.17g}*min(10*({_FULL_V}-v({charge})),1)"
    down = f"-{_HALF_V / p['turn_off_time']:.17g}*min(10*v({charge}),1)"
    return [
        *reference(shared, within),
        margin(f"operate{z}", f"i(vled{z})", p["operate_current"]),
        margin(f"release{z}", f"i(vled{z})", p["release_current"]),
        # The decisions keep the steps short where the current passes a limit. The charge counts the current itself, so that
        # visits above and below add up however short they are.
        *decision(lit, shared, above, within),
        *decision(dark, shared, below, within),
        *doubt(lit, shared, within),
        *doubt(dark, shared, within),
        *state(charge, shared, f"({above}) ? {up} : (({below}) ? {down} : 0)", f"({above}) ? {_FULL_V} : 0"),
    ]


def _contact(p: dict, z: str, a: str, b: str) -> list[str]:
    """The path through the contact, and a copy of its current for the measuring source.

    A source within the path would also collect the rounding errors of all capacitor currents at its ends. Beside a large
    capacitor the solver would then repeat ever shorter steps. The contact does not close at once either: at a tight
    tolerance no step is short enough for a current that jumps into an empty capacitor.
    """
    when_open, when_closed = 1 / p["off_resistance"], 1 / p["on_resistance"]
    closed = f"min(max((v(state{z})-{_HALF_V})/{_CLOSING_V},0),1)"
    current = f"v({a},{b})*({when_open:.17g}+{when_closed - when_open:.17g}*{closed})"
    return [
        f"bcontact{z} {a} {b} i={current}",
        f"bamperes{z} 0 amperes{z} i={current}",
        f"vcontact{z} amperes{z} 0 0",
        # This switch connects nothing. It keeps the steps short where the charge passes the middle.
        f".model middle{z} sw(ron=1e12 roff=1e12 vt={_HALF_V} vh=0)",
        f"smiddle{z} 0 0 state{z} 0 middle{z}",
    ]


def _switched_drive(p: dict, z: str) -> list[str]:
    """Version 1: a switch whose hysteresis also remembers iterates that the solver discarded."""
    midpoint = (p["operate_current"] + p["release_current"]) * 500
    hysteresis = (p["operate_current"] - p["release_current"]) * 500
    on_tau, off_tau = p["turn_on_time"] / math.log(2), p["turn_off_time"] / math.log(2)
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
