"""Averaged LMR36510A approximation with an external output network."""

import math

from ..connectivity import Element

TERMINALS = ("pgnd", "vin", "en", "pg", "fb", "vcc", "boot", "sw", "gnd")
CURRENTS = ("input",)
FAULTS = ()
DEFAULTS = {
    "uvlo_rising": 3.8,
    "uvlo_falling": 3.3,
    "reference": 1.0,
    "soft_start": 0.0045,
    "current_limit": 2.0,
    "maximum_duty": 0.98,
    "quiescent": 26e-6,
    "efficiency": 0.8,
    "loop_r": 2.0,
    "kp": 6.9,
    "ki": 21600.0,
    "feedback_ratio": 1 + 100 / 43.2,
}
LIMITATIONS = [
    "Averaged behavioural approximation; not measured, qualified, or suitable for ripple or loop stability.",
    "Set feedback_ratio to match the external divider; feedforward estimates output from FB and does not dynamically track divider variation.",
    "EN threshold and auxiliary pin behavior are approximations; PG, VCC and BOOT functionality is not modelled.",
]
_BOUNDS = {
    "uvlo_rising": (0.1, 65),
    "uvlo_falling": (0.1, 65),
    "reference": (0.1, 5),
    "soft_start": (1e-5, 1),
    "current_limit": (0.01, 10),
    "maximum_duty": (0.01, 1),
    "quiescent": (1e-9, 0.1),
    "efficiency": (0.01, 1),
    "loop_r": (0.01, 100),
    "kp": (0.01, 1000),
    "ki": (1, 1e7),
    "feedback_ratio": (1, 100),
}


def validate(parameters: dict) -> None:
    for name, value in parameters.items():
        if name not in _BOUNDS or isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"invalid buck parameter: {name}")
        low, high = _BOUNDS[name]
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"invalid buck parameter: {name}")
    p = DEFAULTS | parameters
    if p["uvlo_falling"] >= p["uvlo_rising"]:
        raise ValueError("buck falling UVLO must be below rising UVLO")


def _smooth(first: str, second: str, sign: str) -> str:
    return f"(0.5*(({first})+({second}){sign}sqrt((({first})-({second}))^2+1e-4)))"


def emit(part: Element, index: int, fault: str | None) -> list[str]:
    if fault is not None:
        raise ValueError("unsupported buck fault")
    validate(part.parameters)
    p = DEFAULTS | part.parameters
    pgnd, vin, en, _pg, fb, vcc, boot, sw, ground = part.nodes
    uv, ss, ea, ic, swi, sense, inp = (f"{name}z{index}" for name in
                                        ("buckuv", "buckss", "buckea", "buckic", "buckswi", "bucksense", "buckin"))
    vinv, env, fbv = (f"v({node},{ground})" for node in (inp, en, fb))
    uvv, ssv, eav = (f"v({node},{ground})" for node in (uv, ss, ea))
    centre = (p["uvlo_falling"] + p["uvlo_rising"]) / 2
    half = (p["uvlo_rising"] - p["uvlo_falling"]) / 2
    enable = f"({uvv}*0.5*(1+tanh(({env}-1.2)/0.05)))"
    error = f"({p['reference']:.17g}*{ssv}-{fbv})"
    command = _smooth(_smooth(f"{eav}+{p['kp']:.17g}*{error}", "0", "+"), str(p["current_limit"]), "-")
    output = _smooth(_smooth(
        f"{p['feedback_ratio']:.17g}*{fbv}+{p['loop_r']:.17g}*(v({ic},{ground})-i(vsensez{index}))",
        "0", "+"), f"{p['maximum_duty']:.17g}*{vinv}", "-")
    power = _smooth(f"v({swi},{ground})*i(vsensez{index})", "0", "+")
    return [
        f"vinputz{index} {vin} {inp} 0",
        f"c{uv} {uv} {ground} 1n",
        (f"b{uv} {ground} {uv} i=0.0002*(0.5*(1+tanh({8 / half:.17g}"
         f"*({vinv}-{centre:.17g}+{half:.17g}*(2*{uvv}-1))))-{uvv})"),
        f"r{uv} {uv} {ground} 1g",
        f"c{ss} {ss} {ground} 1u",
        (f"b{ss} {ground} {ss} i=1u*({enable}*min(max((1-{ssv})*100,-1),1)/{p['soft_start']:.17g}"
         f"-(1-{enable})*{ssv}*1k)"),
        f"r{ss} {ss} {ground} 1g",
        f"c{ea} {ea} {ground} 1u",
        (f"b{ea} {ground} {ea} i=1u*({p['ki']:.17g}*{error}*{enable}"
         f"-1e5*({eav}-min(max({eav},0),{p['current_limit']:.17g}))-1e4*(1-{enable})*{eav})"),
        f"r{ea} {ea} {ground} 1g",
        f"b{ic} {ic} {ground} v={command}",
        f"b{swi} {swi} {ground} v={output}",
        f"bswitchz{index} {swi} {sense} i=v({swi},{sense})*(10*{enable}^2+1u)",
        f"vsensez{index} {sense} {sw} 0",
        f"cswz{index} {sw} {pgnd} 1n",
        f"dloz{index} {pgnd} {sw} dbuckz{index}",
        f"dhiz{index} {sw} {inp} dbuckz{index}",
        f".model dbuckz{index} D(Is=1e-9 N=1 Rs=0.05 Cjo=100p)",
        (f"binz{index} {inp} {ground} i={enable}*{power}"
         f"/({p['efficiency']:.17g}*{_smooth(vinv, '1', '+')})+{p['quiescent']:.17g}*{enable}"),
        f"rvccz{index} {vcc} {ground} 1g",
        f"rbootz{index} {boot} {sw} 1g",
    ]
