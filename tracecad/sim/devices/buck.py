"""Averaged LMR36510A in four released versions.

Versions 3 and 4 are the shared averaged converter with the LMR36510A parameter set and differ only in the
range that their record gives for the slope compensation. Versions 1 and 2 are kept so that saved designs
reproduce: they use assumed loop constants and a fixed efficiency.
"""

import math

from ..connectivity import Element
from . import buck_average, buck_controller, buck_lmr36510

TERMINALS = buck_lmr36510.TERMINALS
CURRENTS = buck_average.CURRENTS
FAULTS = ()
DEFAULTS = buck_controller.DEFAULTS | buck_lmr36510.TYPICAL
LIMITATIONS = buck_lmr36510.AVERAGED_LIMITATIONS
_ASSUMED_LOOP = {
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
_ASSUMED_LOOP_LIMITATIONS = [
    "Averaged behavioural approximation; not measured, qualified, or suitable for ripple or loop stability.",
    ("Output feedforward uses the opposite terminal of a unique inductor at SW when resolved. "
     "Otherwise set feedback_ratio to match the static external divider; that fallback does not track divider dynamics."),
    "EN threshold and auxiliary pin behavior are approximations; PG, VCC and BOOT functionality is not modelled.",
]
_ASSUMED_LOOP_FAULT = ("With an input between 3.3 and 3.8 V it can stop without having fallen to its stop voltage, for example "
                       "after a step from 8 V to 3.4 V, or run without having reached its start voltage, and a run that "
                       "declares `initial_v` skips its soft start.")
VERSIONS = {
    "1": {
        "known_fault": _ASSUMED_LOOP_FAULT,
        "cured_by": "3",
        "digest": "31bc72b13b643a90c9771b97f254275ba59e14afdddee34af8adf55b47b8f841",
        "parameters": _ASSUMED_LOOP,
        "currents": ["input"],
        "limitations": [
            _ASSUMED_LOOP_LIMITATIONS[0],
            ("Set feedback_ratio to match the external divider; feedforward estimates output from FB "
             "and does not dynamically track divider variation."),
            _ASSUMED_LOOP_LIMITATIONS[2],
        ],
    },
    "2": {
        "known_fault": _ASSUMED_LOOP_FAULT,
        "cured_by": "3",
        "digest": "d412cf755438f6ffcadc7e2c03f1558c207eac08426e8911d33ce815ac2d59a0",
        "parameters": _ASSUMED_LOOP,
        "currents": ["input"],
        "limitations": _ASSUMED_LOOP_LIMITATIONS,
    },
    "3": {
        "digest": "2bbcb5b69cff540779bbf223ab410e67180cb5d5ad874ae20709c0d7879aa464",
        "effects": ["op", "tran", "ac"],
        **buck_lmr36510.wide_slope_release(buck_average.LIMITATIONS),
    },
    "4": {
        "digest": "13ef4b0e67cf421eb2d63120d2548e7da7c3d12b8d3a40236cef1f8a2a1a7459",
        "characterization": buck_lmr36510.CHARACTERIZATION,
        "effects": ["op", "tran", "ac"],
        "named_in_results": True,
    },
}
_ASSUMED_LOOP_BOUNDS = {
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
    """Check a parameter set of any released version; only versions 1 and 2 know the assumed loop constants."""
    if set(parameters) & (set(_ASSUMED_LOOP) - set(DEFAULTS)):
        _validate_assumed_loop(parameters)
    else:
        buck_controller.validate(parameters)


def _validate_assumed_loop(parameters: dict) -> None:
    for name, value in parameters.items():
        if name not in _ASSUMED_LOOP_BOUNDS or isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"invalid buck parameter: {name}")
        low, high = _ASSUMED_LOOP_BOUNDS[name]
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"invalid buck parameter: {name}")
    p = _ASSUMED_LOOP | parameters
    if p["uvlo_falling"] >= p["uvlo_rising"]:
        raise ValueError("buck falling UVLO must be below rising UVLO")


def context(part: Element, parts: list[Element], corner: dict) -> dict:
    switch = part.nodes[TERMINALS.index("sw")]
    if part.manifest.get("version") in {"1", "2"}:
        return {"output_node": _output_node(switch, parts, corner)}
    return buck_average.surroundings(part, switch, parts, corner)


def guards(part: Element, index: int) -> list[dict]:
    return [] if part.manifest.get("version") in {"1", "2"} else buck_average.guards(part, index)


def _output_node(switch: str, parts: list[Element], corner: dict) -> str | None:
    """The far end of the only unfaulted inductor at SW, or None when it is ambiguous."""
    outputs = []
    for inductor in parts:
        if inductor.kind != "inductor" or inductor.ref in corner.get("faults", {}):
            continue
        first, second = inductor.nodes
        if first != second and switch in inductor.nodes:
            outputs.append(second if first == switch else first)
    return outputs[0] if len(outputs) == 1 else None


def _smooth(first: str, second: str, sign: str) -> str:
    return f"(0.5*(({first})+({second}){sign}sqrt((({first})-({second}))^2+1e-4)))"


def emit(part: Element, index: int, fault: str | None, *, output_node: str | None = None,
         inductor: Element | None = None, output_held: bool = False) -> list[str]:
    if fault is not None:
        raise ValueError("unsupported buck fault")
    validate(part.parameters)
    if part.manifest.get("version") in {"1", "2"}:
        return _assumed_loop_lines(part, index, output_node)
    buck_average.require_inductor(part, inductor)
    lines = buck_average.average_lines(index, buck_lmr36510.functional_pins(part), DEFAULTS | part.parameters, inductor,
                                       output_held=output_held)
    return [*lines, *buck_lmr36510.passive_pins(part, index)]


def _assumed_loop_lines(part: Element, index: int, output_node: str | None) -> list[str]:
    p = _ASSUMED_LOOP | part.parameters
    pgnd, vin, en, _pg, fb, vcc, boot, sw, ground = part.nodes
    uv, ss, ea, ic, swi, sense, inp = (f"{name}z{index}" for name in
                                        ("buckuv", "buckss", "buckea", "buckic", "buckswi", "bucksense", "buckin"))
    vinv, env, fbv = (f"v({node},{ground})" for node in (inp, en, fb))
    uvv, ssv, eav = (f"v({node},{ground})" for node in (uv, ss, ea))
    centre = (p["uvlo_falling"] + p["uvlo_rising"]) / 2
    half = (p["uvlo_rising"] - p["uvlo_falling"]) / 2
    legacy = part.manifest.get("version") == "1"
    uv_high, uv_target, uv_model = (f"{name}z{index}" for name in ("uvhigh", "uvtarget", "uvmodel"))
    enable = f"({uvv}*0.5*(1+tanh(({env}-1.2)/0.05)))"
    error = f"({p['reference']:.17g}*{ssv}-{fbv})"
    command = _smooth(_smooth(f"{eav}+{p['kp']:.17g}*{error}", "0", "+"), str(p["current_limit"]), "-")
    output_estimate = (f"v({output_node},{ground})" if output_node is not None and not legacy
                       else f"{p['feedback_ratio']:.17g}*{fbv}")
    output = _smooth(_smooth(
        f"{output_estimate}+{p['loop_r']:.17g}*(v({ic},{ground})-i(vsensez{index}))",
        "0", "+"), f"{p['maximum_duty']:.17g}*{vinv}", "-")
    power = _smooth(f"v({swi},{ground})*i(vsensez{index})", "0", "+")
    uv_lines = ([
        (f"b{uv} {ground} {uv} i=0.0002*(0.5*(1+tanh({8 / half:.17g}"
         f"*({vinv}-{centre:.17g}+{half:.17g}*(2*{uvv}-1))))-{uvv})"),
    ] if legacy else [
        f"v{uv_high} {uv_high} {ground} 1",
        f"s{uv} {uv_high} {uv_target} {inp} {ground} {uv_model}",
        f".model {uv_model} sw(ron=1 roff=1e12 vt={centre:.17g} vh={half:.17g})",
        f"r{uv_target} {uv_target} {ground} 1meg",
        f"b{uv} {ground} {uv} i=0.0002*(v({uv_target},{ground})-{uvv})",
    ])
    return [
        f"vinputz{index} {vin} {inp} 0",
        f"c{uv} {uv} {ground} 1n",
        *uv_lines,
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
