"""Averaged two-bridge TPS63802DLAR, TI SLVSEU9D §§7–10."""

import math

from ..characterization.parts import PART_ASSUMPTIONS, PARTS
from ..connectivity import Element
from . import decisions, tps63802_data

CATEGORY = "buck-boost converter"
REQUIRES_MANUFACTURER = True
TERMINALS = ("en", "mode", "agnd", "fb", "pg", "vout", "l2", "gnd", "l1", "vin")
CURRENTS = ("input", "output")
FAULTS = ()
DEFAULTS = tps63802_data.DEFAULTS
_V1_LIMITATIONS = [
    ("Exploratory averaged TPS63802DLAR (TI SLVSEU9D). Starts cold even with VIN and EN already high. "
     "Use 3.0–4.4 V input, 0.47 µH, 3.3–3.45 V output, 22 µF output capacitance, 0.1–1 A loads at room temperature."),
    ("Assumed proportional control and current ramp. The duty ratios interpolate across crossover without TI's three "
     "switching intervals. No ripple, loop stability, thermal or overvoltage protection, UVLO hysteresis or independent "
     "characterization. Current limiting is approximate. "
     "Use max_step_s ≤ 0.2 µs and compare a finer run before interpreting startup or peaks."),
    ("MODE high permits limited reverse current after the ramp. MODE low lets residual reverse current decay through "
     "the bridge resistance. No individual PFM pulses. PG is open drain; timing and leakage are approximate."),
    ("Positive input current enters VIN; positive output current leaves VOUT. Use the example DLA0010A project pattern "
     "and check it independently. A model binding does not verify copper or qualify a board."),
]
LIMITATIONS = tps63802_data.V2_LIMITATIONS
VERSIONS = {
    "1": {"named_in_results": True, "effects": ["tran"], "parameters": {}, "limitations": _V1_LIMITATIONS,
          "digest": "b565f466d9575b25018eefb0a9eb079b2d5e7fa6268fc1b3a4276191a46f1f58"},
    "2": {"named_in_results": True, "effects": ["op", "tran", "ac"],
          "characterization": tps63802_data.CHARACTERIZATION,
          "digest": "0570c9cbc5704c3e4ec6b30890fa806b20be17b77bd64723ee99d2f5ddea2aec"},
}
_FACTS = PARTS["TPS63802DLAR"]
_CURRENT_GAIN = PART_ASSUMPTIONS["tps63802_current_gain"].nominal
_FEEDBACK_GAIN = PART_ASSUMPTIONS["tps63802_feedback_gain"].nominal
_RAMP_S = PART_ASSUMPTIONS["tps63802_current_ramp"].nominal
_BRIDGE_OHM = 0.09  # Sum of the two typical high-side resistances, independent of duty.
_REVERSE_A = 0.9  # Use the magnitude of TI's reverse peak at 5 V as an assumed request ceiling.


def validate(parameters: dict) -> None:
    if parameters:
        tps63802_data.validate_v2(parameters)


def validate_drives(part: Element, driven: set[str]) -> None:
    """An external probe is harmless. A bench source or load can bypass the control loop."""
    terminals = dict(zip(TERMINALS, part.nodes, strict=True))
    internal = {terminals[pin] for pin in ("fb", "l1", "l2")}
    if driven & internal:
        raise ValueError(f"TPS63802: {part.ref}: do not drive or load FB, L1 or L2 from the bench or a gate")


def context(part: Element, parts: list[Element], corner: dict) -> dict:
    en, mode, agnd, fb, pg, out, l2, gnd, l1, vin = part.nodes
    if agnd != gnd or len({fb, out, l2, gnd, l1, vin}) != 6 or {en, mode, pg} & {fb, l1, l2}:
        raise ValueError(f"TPS63802: {part.ref}: tie AGND to GND and check the power and feedback pins")
    switches = {l1, l2}
    attached = [other for other in parts if other.ref != part.ref and switches.intersection(other.nodes)]
    faults = corner.get("faults", {})
    if (len(attached) != 1 or attached[0].kind != "inductor" or set(attached[0].nodes) != switches
            or attached[0].ref in faults):
        raise ValueError(f"TPS63802: {part.ref}: connect a single working inductor between L1 and L2")
    inductance = attached[0].parameters["value"]
    if not _FACTS["inductance"].min <= inductance <= _FACTS["inductance"].max:
        raise ValueError(f"TPS63802: {part.ref}: use 0.37–0.57 µH effective inductance")
    if part.manifest.get("version") != "1":
        _validate_v2_divider(part, parts, corner)
        return {"starts_cold": bool(corner.get("starts_cold"))}
    divider = [other for other in parts if other.ref != part.ref and fb in other.nodes]
    resistors = {node: resistor.parameters["value"] for resistor in divider
                 if resistor.kind == "resistor" and resistor.ref not in faults for node in resistor.nodes if node != fb}
    if len(divider) != 2 or set(resistors) != {out, gnd} or resistors[gnd] >= 100_000:
        raise ValueError(f"TPS63802: {part.ref}: connect VOUT to FB and FB to GND with a divider, lower resistor <100 kΩ")
    target = _FACTS["reference"].typ * (1 + resistors[out] / resistors[gnd])
    if not _FACTS["output_voltage"].min <= target <= _FACTS["output_voltage"].max:
        raise ValueError(f"TPS63802: {part.ref}: feedback setpoint outside 1.8–5.2 V")
    return {}


def _validate_v2_divider(part: Element, parts: list[Element], corner: dict) -> str:
    _, _, _, fb, _, out, l2, gnd, l1, vin = part.nodes
    faults = corner.get("faults", {})
    divider = [other for other in parts if other.ref != part.ref and fb in other.nodes]
    resistors = [other for other in divider if other.kind == "resistor" and other.ref not in faults]
    capacitors = [other for other in divider if other.kind == "capacitor" and other.ref not in faults]
    message = f"TPS63802: {part.ref}: connect VOUT to FB and FB to GND with a divider, lower resistor <100 kΩ"
    if (len(resistors) != 2 or len(capacitors) > 1 or len(divider) != len(resistors) + len(capacitors)
            or any(len(set(resistor.nodes)) != 2 for resistor in resistors)):
        raise ValueError(message)
    endpoints = {next(node for node in resistor.nodes if node != fb): resistor for resistor in resistors}
    if len(endpoints) != 2 or gnd not in endpoints or endpoints[gnd].parameters["value"] >= 100_000:
        raise ValueError(message)
    top = next(node for node in endpoints if node != gnd)
    if top in {gnd, fb, l1, l2, vin}:
        raise ValueError(message)
    if top != out:
        if top in part.nodes:
            raise ValueError(message)
        injection = [other for other in parts if other.ref != part.ref and other.ref not in faults
                     and other.kind == "resistor" and set(other.nodes) == {top, out}
                     and other.parameters["value"] <= 100]
        if len(injection) != 1:
            raise ValueError(message)
        allowed = {endpoints[top].ref, injection[0].ref, *(capacitor.ref for capacitor in capacitors)}
        if any(other.ref not in allowed and top in other.nodes for other in parts):
            raise ValueError(message)
    if capacitors and set(capacitors[0].nodes) != {fb, top}:
        raise ValueError(message)
    target = (DEFAULTS | part.parameters)["reference"] * (
        1 + endpoints[top].parameters["value"] / endpoints[gnd].parameters["value"])
    highest = target if top == out else target + (
        (DEFAULTS | part.parameters)["reference"] * injection[0].parameters["value"]
        / endpoints[gnd].parameters["value"])
    rating = tps63802_data.RATINGS["output_voltage"]
    if target > rating.max or highest < rating.min:
        raise ValueError(f"TPS63802: {part.ref}: feedback setpoint outside 1.8–5.2 V")
    return top


def validate_bench(part: Element, parts: list[Element], bench: dict, nodes: dict, corner: dict, connectivity: dict) -> None:
    if part.manifest.get("version") == "1":
        return
    top = _validate_v2_divider(part, parts, corner)
    out = part.nodes[5]
    if top == out:
        return
    message = f"TPS63802: {part.ref}: do not bypass the feedback injection resistor"
    fb, gnd = part.nodes[3], part.nodes[7]
    upper = next(other for other in parts if other.kind == "resistor" and set(other.nodes) == {fb, top})
    lower = next(other for other in parts if other.kind == "resistor" and set(other.nodes) == {fb, gnd})
    injection = next(other for other in parts if other.kind == "resistor" and set(other.nodes) == {top, out})
    resistance = injection.parameters["value"]
    for kind in ("loads", "pads"):
        if any(nodes.get(item.get(key)) == top for item in bench.get(kind, ())
               for key in ("net", "return_net", "supply_net")):
            raise ValueError(message)
    for source in bench.get("sources", ()):
        ends = {nodes.get(source.get(key)) for key in ("net", "return_net")}
        if top in ends and (ends != {top, out} or source["kind"] not in ("dc", "sine")
                            or source.get("contact") is not None
                            or source.get("value", 0) != 0
                            or corner.get("sources", {}).get(source["id"], source.get("value", 0)) != 0):
            raise ValueError(message)
        if top in ends:
            series = corner.get("source_resistance_ohm", {}).get(source["id"], source.get("resistance_ohm"))
            resistance = 0.0 if series is None or not resistance or not series else resistance * series / (resistance + series)
    for gate in (bench.get("digital") or {}).get("gates", ()):
        if any(nodes.get(net) == top for net in connectivity["pads"].get(gate["ref"], {}).values()):
            raise ValueError(message)
    target = (DEFAULTS | part.parameters)["reference"] * (
        1 + (upper.parameters["value"] + resistance) / lower.parameters["value"])
    rating = tps63802_data.RATINGS["output_voltage"]
    if not rating.min <= target <= rating.max:
        raise ValueError(f"TPS63802: {part.ref}: feedback setpoint outside 1.8–5.2 V")


def guards(part: Element, index: int) -> list[dict]:
    terminals = dict(zip(TERMINALS, part.nodes, strict=True))
    return [
        {"quantity": f"v({terminals[pin]},{terminals['gnd']})", "range": (-0.01, 5.5),
         "message": f"OPERATING_LIMITS: {part.ref}: TPS63802 {pin.upper()} outside the modeled voltage range."}
        for pin in ("vin", "vout")
    ]


def _power_good(prefix: str, pg: str, gnd: str, sense: str) -> list[str]:
    # A current-controlled switch remembers the last accepted state through hysteresis.
    high = _FACTS["reference"].typ * _FACTS["pg_rising"].typ
    low = _FACTS["reference"].typ * _FACTS["pg_falling"].typ
    name = f"{prefix}pg"
    return [
        f"b{name} 0 {name} i=v({prefix}on)>0.5 ? -{sense} : 0",
        f"v{name} {name} 0 0",
        f".model {name} csw(it={-(high + low)/2:.17g} ih={(high - low)/2:.17g} ron=100 roff=1g)",
        f"w{name} {pg} {gnd} v{name} {name}",
    ]


def emit(part: Element, index: int, fault: str | None, *, starts_cold: bool = False) -> list[str]:
    if fault is not None:
        raise ValueError("unsupported TPS63802 fault")
    if part.manifest.get("version") != "1":
        return _emit_v2(part, index, starts_cold)
    if part.parameters:
        raise ValueError("TPS63802 has no adjustable model parameters")
    en, mode, _, fb, pg, out, l2, gnd, l1, vin = part.nodes
    prefix = f"bbz{index}"
    line, rail, sense = (f"v({node},{gnd})" for node in (vin, out, fb))
    amps = f"i(vcoilz{index})"
    active, timer, ramp, request, drive, left, right, pwm, bridge = (
        f"{prefix}{name}" for name in ("on", "time", "ramp", "ref", "drive", "left", "right", "pwm", "bridge"))
    # The timer rises from zero to half scale in Tdelay. A low EN discharges it rapidly.
    tau = _FACTS["enable_delay"].typ / math.log(2)
    span = 0.5 * (1 - math.exp(-_RAMP_S / tau))
    enabled = f"v({en},{gnd})>{_FACTS['enable'].typ} && {line}>1.8"
    boost, buck = _FACTS["boost_peak"].typ, _FACTS["buck_peak"].typ
    # Interpolate the peak-based command ceiling across an assumed 0.2 V crossover band.
    limit = f"({boost}-({boost}-{buck})*min(1,max(0,({line}-{rail}-0.1)/0.2)))"
    return [
        f"b{active} {active} 0 v=time>0 && {enabled} ? 1 : 0",
        f"c{timer} {timer} 0 1u",
        f"b{timer} 0 {timer} i=(v({active})-v({timer}))*(1u/{tau:.17g}+1-v({active}))",
        f"b{ramp} {ramp} 0 v=v({active})*min(1,max(0,(v({timer})-0.5)/{span:.17g}))",
        f"b{pwm} {pwm} 0 v=min(1,max(0,(v({mode},{gnd})-0.4)/0.8))*min(1,max(0,100*v({ramp})-99))",
        (f"b{request} {request} 0 v=min(v({ramp})*{limit},max(-{_REVERSE_A}*v({pwm}),"
         f"{_FEEDBACK_GAIN}*({_FACTS['reference'].typ}-{sense})))"),
        f"b{drive} {drive} 0 v={_CURRENT_GAIN}*(v({request})-{amps})",
        # On leaving forced PWM with negative coil current, freewheel through
        # both low sides until the stored energy has dissipated.
        f"b{bridge} {bridge} 0 v=min(1,100*v({ramp}))*min(1,max(v({pwm}),1+{amps}/10u))",
        # D1·VIN − D2·VOUT is the commanded coil voltage. One bridge stays high
        # outside crossover. Both port currents use the same duty factors.
        f"b{left} {left} 0 v=v({bridge})*min(1,max(0,({rail}+v({drive}))/max(0.1,{line})))",
        f"b{right} {right} 0 v=v({bridge})*min(1,max(0,({line}-v({drive}))/max(0.1,{rail})))",
        f"b{prefix}a {prefix}a {gnd} v=v({left})*{line}",
        f"r{prefix}loss {prefix}a {prefix}coil {_BRIDGE_OHM}",
        f"vcoilz{index} {prefix}coil {l1} 0",
        f"b{prefix}b {l2} {gnd} v=v({right})*{rail}",
        f"vinputz{index} {vin} {prefix}in 0",
        f"b{prefix}in {prefix}in {gnd} i=v({left})*{amps}+v({active})*{_FACTS['quiescent'].typ}",
        f"voutputz{index} {prefix}out {out} 0",
        f"b{prefix}out {gnd} {prefix}out i=v({right})*{amps}",
        *_power_good(prefix, pg, gnd, sense),
        f"r{prefix}en {en} {gnd} 1g",
        f"r{prefix}mode {mode} {gnd} 1g",
    ]


def _emit_v2(part: Element, index: int, starts_cold: bool) -> list[str]:
    validate(part.parameters)
    p = DEFAULTS | part.parameters
    en, mode, _, fb, pg, out, l2, gnd, l1, vin = part.nodes
    prefix = f"bbz{index}"
    line, rail, sense, env, modev = (f"v({node},{gnd})" for node in (vin, out, fb, en, mode))
    amps = f"i(vcoilz{index})"
    ref_node = f"{prefix}ref"
    uvlo, enok, active, dly, ramp, pwm, comp, compz, request, drive, bridge, left, right, pgok = (
        f"{prefix}{name}" for name in (
            "uvlo", "enok", "on", "dly", "ramp", "pwm", "comp", "compz", "request",
            "drive", "bridge", "left", "right", "pgok"))
    within_s = 2e-6
    uvlo_start = f"({line}>={p['uvlo_rising']:.17g} ? 1 : 0)"
    uvlo_expr = (f"({line}>={p['uvlo_rising']:.17g} ? 1 : "
                 f"({line}<={p['uvlo_falling']:.17g} ? 0 : ({decisions.held(uvlo)})))")
    en_start = f"({env}>={p['enable_rising']:.17g} ? 1 : 0)"
    en_expr = (f"({env}>={p['enable_rising']:.17g} ? 1 : "
               f"({env}<={p['enable_falling']:.17g} ? 0 : ({decisions.held(enok)})))")
    active_cond = f"({decisions.yes(uvlo)} && {decisions.yes(enok)})"
    dly_init = "0" if starts_cold else f"1.05*v({active})"
    ramp_init = "0" if starts_cold else f"v({active})"
    dlyok = f"{prefix}dlyok"
    dlyok_expr = f"(v({active})>0.5 && v({dly})>=1 ? 1 : 0)"
    dlyok_start = "0" if starts_cold else f"({active_cond} ? 1 : 0)"
    ramp_level = f"min(1,max(0,v({ramp})))"
    ramp_v = f"(time>0 ? v({active})*{ramp_level} : {ramp_level})"
    mode_span = p["mode_rising"] - p["mode_falling"]
    half_band = p["crossover_band_v"] / 2
    blend = f"min(1,max(0,({line}-{rail}+{half_band:.17g})/{p['crossover_band_v']:.17g}))"
    limit = f"({p['boost_peak']:.17g}-({p['boost_peak'] - p['buck_peak']:.17g})*{blend})"
    v_hi = f"({ramp_v}*{limit})"
    v_lo = f"(-{p['reverse_limit']:.17g}*v({pwm}))"
    raw_left = f"(({rail}+v({drive}))/max(0.1,{line}))"
    raw_right = f"(({line}-v({drive}))/max(0.1,{rail}))"
    r_bhs, r_bls = p["buck_high_resistance"], p["buck_low_resistance"]
    r_ohs, r_ols = p["boost_high_resistance"], p["boost_low_resistance"]
    r_bmin, r_omin = min(r_bhs, r_bls), min(r_ohs, r_ols)
    r_base = r_bmin + r_omin
    r_extra = (f"(v({left})*{r_bhs - r_bmin:.17g}+(1-v({left}))*{r_bls - r_bmin:.17g}"
               f"+v({right})*{r_ohs - r_omin:.17g}+(1-v({right}))*{r_ols - r_omin:.17g})")
    pg_hi, pg_lo = p["reference"] * p["pg_rising"], p["reference"] * p["pg_falling"]
    pg_start = f"({active_cond} && {sense}>={pg_hi:.17g} ? 1 : 0)"
    pg_expr = (f"({active_cond} ? ({sense}>={pg_hi:.17g} ? 1 : "
               f"({sense}<={pg_lo:.17g} ? 0 : ({decisions.held(pgok)}))) : 0)")
    return [
        *decisions.reference(ref_node, within_s),
        *decisions.decision(uvlo, ref_node, uvlo_expr, within_s, at_start=uvlo_start),
        *decisions.decision(enok, ref_node, en_expr, within_s, at_start=en_start),
        f"b{active} {active} 0 v={active_cond} ? 1 : 0",
        f"c{dly} {dly} 0 1u",
        (f"b{dly} 0 {dly} i=time>0 ? (v({active})>0.5 ? "
         f"1u*min(1,max(0,(1.05-v({dly}))*100))/{p['enable_delay']:.17g} : -20*v({dly}))"
         f" : 1m*(({dly_init})-v({dly}))"),
        *decisions.decision(dlyok, ref_node, dlyok_expr, within_s, at_start=dlyok_start),
        f"c{ramp} {ramp} 0 1u",
        (f"b{ramp} 0 {ramp} i=time>0 ? (v({active})>0.5 ? "
         f"({decisions.yes(dlyok)} ? 1u*min(1,max(0,(1-v({ramp}))*1000))/{p['soft_start']:.17g} : 0)"
         f" : -20*v({ramp})) : 1m*(({ramp_init})-v({ramp}))"),
        (f"b{pwm} {pwm} 0 v=min(1,max(0,({modev}-{p['mode_falling']:.17g})/{mode_span:.17g}))"
         f"*min(1,max(0,100*{ramp_v}-99))"),
        (f"b{comp} 0 {comp} i=v({active})*{p['amplifier_gm']:.17g}*({p['reference']:.17g}*{ramp_v}-{sense})"
         f" - (1-v({active}))*1m*v({comp}) - 10m*max(0,v({comp})-{v_hi})^2"
         f" + 10m*max(0,{v_lo}-v({comp}))^2"),
        f"r{comp}ea {comp} 0 {p['amplifier_resistance']:.17g}",
        f"r{comp}c {comp} {compz} {p['compensation_resistance']:.17g}",
        f"c{comp}c {compz} 0 {p['compensation_capacitance']:.17g}",
        f"c{comp}hf {comp} 0 {p['compensation_hf_capacitance']:.17g}",
        (f"b{request} {request} 0 v=min({ramp_v}*{limit},"
         f"max(-{p['reverse_limit']:.17g}*v({pwm}),v({comp})))"),
        f"b{drive} {drive} 0 v={p['current_gain']:.17g}*(v({request})-{amps})",
        f"b{bridge} {bridge} 0 v=min(1,100*{ramp_v})*min(1,max(v({pwm}),1+{amps}/10u))",
        f"b{left} {left} 0 v=v({bridge})*min(1,max(0,{raw_left}))",
        f"b{right} {right} 0 v=v({bridge})*min(1,max(0,{raw_right}))",
        f"b{prefix}a {prefix}a {gnd} v=v({left})*{line}-({r_extra})*{amps}",
        f"r{prefix}loss {prefix}a {prefix}coil {r_base:.17g}",
        f"vcoilz{index} {prefix}coil {l1} 0",
        f"b{prefix}b {l2} {gnd} v=v({right})*{rail}",
        f"vinputz{index} {vin} {prefix}in 0",
        (f"b{prefix}in {prefix}in {gnd} i=v({left})*{amps}+v({active})*"
         f"({p['quiescent']:.17g}+v({pwm})*{p['fpwm_quiescent']:.17g})"
         f"+(1-v({active}))*{p['shutdown']:.17g}"),
        f"voutputz{index} {prefix}out {out} 0",
        f"b{prefix}out {gnd} {prefix}out i=v({right})*{amps}",
        *decisions.decision(pgok, ref_node, pg_expr, within_s, at_start=pg_start),
        # High control releases PG through ron=1g; low control pulls down through roff.
        f".model {prefix}pgsw sw(ron=1g roff={p['pg_resistance']:.17g} vt=5 vh=0.5)",
        f"s{prefix}pg {pg} {gnd} {pgok} 0 {prefix}pgsw",
        f"r{prefix}en {en} {gnd} 1g",
        f"r{prefix}mode {mode} {gnd} 1g",
    ]
