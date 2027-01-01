"""Averaged two-bridge TPS63802DLAR, TI SLVSEU9D §§7–10."""

import math

from ..characterization.parts import PART_ASSUMPTIONS, PARTS
from ..connectivity import Element

CATEGORY = "buck-boost converter"
REQUIRES_MANUFACTURER = True
TERMINALS = ("en", "mode", "agnd", "fb", "pg", "vout", "l2", "gnd", "l1", "vin")
CURRENTS = ("input", "output")
FAULTS = ()
DEFAULTS = {}
VERSIONS = {"1": {"named_in_results": True, "effects": ["tran"],
                  "digest": "b565f466d9575b25018eefb0a9eb079b2d5e7fa6268fc1b3a4276191a46f1f58"}}
LIMITATIONS = [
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
_FACTS = PARTS["TPS63802DLAR"]
_CURRENT_GAIN = PART_ASSUMPTIONS["tps63802_current_gain"].nominal
_FEEDBACK_GAIN = PART_ASSUMPTIONS["tps63802_feedback_gain"].nominal
_RAMP_S = PART_ASSUMPTIONS["tps63802_current_ramp"].nominal
_BRIDGE_OHM = 0.09  # Sum of the two typical high-side resistances, independent of duty.
_REVERSE_A = 0.9  # Use the magnitude of TI's reverse peak at 5 V as an assumed request ceiling.


def validate(parameters: dict) -> None:
    if parameters:
        raise ValueError("TPS63802 has no adjustable model parameters")


def validate_bench(part: Element, bench: dict, nodes: dict) -> None:
    """An external probe is harmless. A bench source or load can bypass the control loop."""
    terminals = dict(zip(TERMINALS, part.nodes, strict=True))
    internal = {terminals[pin] for pin in ("fb", "l1", "l2")}
    for item in (*bench.get("sources", []), *bench.get("loads", []), *bench.get("pads", [])):
        if any(nodes.get(item.get(key)) in internal for key in ("net", "return_net", "supply_net")):
            raise ValueError(f"TPS63802: {part.ref}: do not drive or load FB, L1 or L2 from the bench")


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
    divider = [other for other in parts if other.ref != part.ref and fb in other.nodes]
    resistors = {node: resistor.parameters["value"] for resistor in divider
                 if resistor.kind == "resistor" and resistor.ref not in faults for node in resistor.nodes if node != fb}
    if len(divider) != 2 or set(resistors) != {out, gnd} or resistors[gnd] >= 100_000:
        raise ValueError(f"TPS63802: {part.ref}: connect VOUT to FB and FB to GND with a divider, lower resistor <100 kΩ")
    target = _FACTS["reference"].typ * (1 + resistors[out] / resistors[gnd])
    if not _FACTS["output_voltage"].min <= target <= _FACTS["output_voltage"].max:
        raise ValueError(f"TPS63802: {part.ref}: feedback setpoint outside 1.8–5.2 V")
    return {}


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


def emit(part: Element, index: int, fault: str | None) -> list[str]:
    if fault is not None:
        raise ValueError("unsupported TPS63802 fault")
    validate(part.parameters)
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
