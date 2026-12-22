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
    "Typical behavioral approximation; switching times are 50% delays, not measured validation.",
    "No output capacitance, thermal behavior, isolation breakdown or LED reverse breakdown.",
]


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
    midpoint = (p["operate_current"] + p["release_current"]) * 500
    hysteresis = (p["operate_current"] - p["release_current"]) * 500
    on_tau = p["turn_on_time"] / math.log(2)
    off_tau = p["turn_off_time"] / math.log(2)
    lines += [
        f"hcontrol{z} sense{z} 0 vled{z} 1000",
        f"vhigh{z} high{z} 0 1",
        f".model inputsw{z} sw(ron=1 roff=1e12 vt={midpoint:.17g} vh={hysteresis:.17g})",
        f"sinput{z} high{z} target{z} sense{z} 0 inputsw{z}",
        f"rtarget{z} target{z} 0 1000",
        f"cstate{z} state{z} 0 1",
        (f"bstate{z} 0 state{z} i=(v(target{z})>0.5) ? "
         f"(1-v(state{z}))/{on_tau:.17g} : -v(state{z})/{off_tau:.17g}"),
        (f".model outputsw{z} sw(ron={p['on_resistance']:.17g} "
         f"roff={p['off_resistance']:.17g} vt=0.5 vh=0)"),
        f"scontact{z} {contact} {b} state{z} 0 outputsw{z}",
    ]
    return lines
