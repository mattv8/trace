"""Lower a bounded combinational digital model into an analog circuit."""

import math
import re
from copy import deepcopy

from ..digital_contracts import DigitalSpec, Gate

_NODE = re.compile(r"^(?:0|[1-9][0-9]*)$")
_LIMITATION = (
    "Mixed-signal gates use continuous threshold interpolation and an RC delay "
    "approximation, not four-state logic; results are nonqualifying."
)


def _normalized(input_voltage: str, rail_voltage: str, gate: Gate) -> str:
    span = gate.vih - gate.vil
    if not math.isfinite(span) or span <= 0:
        raise ValueError("Invalid digital thresholds")
    low_threshold = f"({gate.vil:.17g})"
    denominator = f"({span:.17g})"
    if gate.threshold_mode == "rail_fraction":
        low_threshold = f"({low_threshold}*{rail_voltage})"
        rail_span = f"({denominator}*{rail_voltage})"
        denominator = f"ternary_fcn({rail_span}==0,1,{rail_span})"
    return f"min(1,max(0,({input_voltage}-{low_threshold})/{denominator}))"


def _gate_lines(gate, roles: dict, number: int) -> list[str]:
    negative = roles["vn"]
    rail_voltage = f"v({roles['vp']},{negative})"
    a = _normalized(f"v({roles['a']},{negative})", rail_voltage, gate)
    if gate.kind == "not":
        expression = f"(1-({a}))"
    else:
        b = _normalized(f"v({roles['b']},{negative})", rail_voltage, gate)
        expression = {
            "and": f"min({a},{b})",
            "or": f"max({a},{b})",
            "xor": f"abs(({a})-({b}))",
        }[gate.kind]
    capacitance = gate.delay_s / gate.resistance_ohm / math.log(2)
    if not math.isfinite(capacitance) or capacitance <= 0:
        raise ValueError("Digital delay cannot be represented")
    return [
        f"B{number} {number} {roles['vn']} V={rail_voltage}*({expression})",
        f"R{number} {number} {roles['out']} {gate.resistance_ohm:.17g}",
        f"C{number} {roles['out']} {roles['vn']} {capacitance:.17g}",
    ]


def lower(design: dict, bench: dict, corner: dict, compiled: dict) -> dict:
    """Append bridge elements without exposing project strings to the solver."""
    try:
        return _lower(design, bench, corner, compiled)
    except (KeyError, TypeError, AttributeError, OverflowError):
        raise ValueError("Invalid mixed-signal request") from None


def _lower(design: dict, bench: dict, corner: dict, compiled: dict) -> dict:
    if bench.get("analysis") != "tran":
        raise ValueError("Mixed-signal bridges require transient analysis")
    digital = bench.get("digital")
    spec = DigitalSpec.model_validate({} if digital is None else digital)
    if spec.events:
        raise ValueError("Digital events are unsupported in mixed-signal analysis")
    bindings = design["simulation_spec"]["bindings"]
    digital_refs = {ref for ref, binding in bindings.items() if binding.get("model") == "digital"}
    if digital_refs != {gate.ref for gate in spec.gates}:
        raise ValueError("Digital gates must cover every digital binding")
    if any(gate.kind not in {"not", "and", "or", "xor"} for gate in spec.gates):
        raise ValueError("Unsupported mixed-signal gate")
    if digital_refs & (set(corner.get("faults", {})) | set(corner.get("parameters", {}))):
        raise ValueError("Digital corner overrides are unsupported")
    components = design["components"]
    by_ref = {component["ref"]: component for component in components}
    if len(by_ref) != len(components):
        raise ValueError("Duplicate component reference")
    nodes = compiled["nodes"]
    deck = compiled["deck"]
    if not isinstance(deck, str):
        raise ValueError("Invalid compiled deck")  # noqa: TRY004 - public API uses ValueError
    used_tokens = set(re.findall(r"(?<![A-Za-z0-9_])[0-9]+(?![A-Za-z0-9_])", deck))
    used_tokens.update(nodes.values())
    used_elements = {match.lower() for match in re.findall(r"(?m)^\s*([A-Za-z][A-Za-z0-9_]*)\s", deck)}
    number = 1_000_000_000
    lines = []
    for gate in sorted(spec.gates, key=lambda item: item.ref):
        pin_map = bindings[gate.ref]["pin_map"]
        pins = by_ref[gate.ref]["pins"]
        roles = {}
        for role in (("a", "out", "vp", "vn") if gate.kind == "not"
                     else ("a", "b", "out", "vp", "vn")):
            node = nodes[pins[pin_map[role]]]
            if not isinstance(node, str) or not _NODE.fullmatch(node):
                raise ValueError("Invalid compiled node")
            roles[role] = node
        if roles["vp"] == roles["vn"]:
            raise ValueError("Digital supply rails must differ")
        if gate.setup_s is not None or gate.hold_s is not None:
            raise ValueError("Digital sequential timing is unsupported")
        while str(number) in used_tokens or any(
            f"{prefix}{number}" in used_elements for prefix in ("b", "r", "c")
        ):
            number += 1
        lines.extend(_gate_lines(gate, roles, number))
        number += 1
    result = deepcopy(compiled)
    if lines:
        result["deck"] = deck.rstrip("\n") + "\n" + "\n".join(lines)
        result.setdefault("limitations", []).append(_LIMITATION)
    return result
