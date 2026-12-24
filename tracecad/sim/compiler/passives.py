"""Lower resistors, capacitors and inductors with their series parasitics and bias curves."""

import math
from itertools import pairwise

from ..connectivity import Element

PASSIVES = ("resistor", "capacitor", "inductor")
_PREFIX = {"resistor": "r", "capacitor": "c", "inductor": "l"}
_SERIES = {"esr_ohm": ("ESR", "resistance", ("capacitor", "inductor")),
           "esl_h": ("ESL", "inductance", ("capacitor", "resistor"))}


def _parasitics(part: Element, index: int) -> tuple[list[str], str]:
    """The elements in series before the ideal part, and the node where that part starts."""
    lines, node = [], part.nodes[0]
    for key, element in (("esl_h", "l"), ("esr_ohm", "r")):
        if key in part.manifest:
            inner = f"{key[:3]}{index}"
            lines.append(f"{element}{inner} {node} {inner} {part.manifest[key]:.17g}")
            node = inner
    return lines, node


def _curve_integral(curve: list[list[float]], condition: str) -> str:
    """The integral of a piecewise-linear ratio from zero: odd, and smooth to its first derivative.

    The ratio at zero stays outside the odd remainder, so the derivative is also exact at zero.
    """
    start = curve[0][1]
    terms = []
    for (left, low), (right, high) in pairwise(curve):
        inside = f"min(max(abs({condition})-{left:.17g},0),{right - left:.17g})"
        half_slope = (high - low) / (right - left) / 2
        terms.append(f"{inside}*(({low - start:.17g})+({half_slope:.17g})*{inside})")
    end, last = curve[-1]
    terms.append(f"({last - start:.17g})*max(abs({condition})-{end:.17g},0)")
    return f"{start:.17g}*{condition}+sgn({condition})*({'+'.join(terms)})"


def _biased_capacitor(part: Element, index: int, first: str) -> list[str]:
    """Mirror the current of a linear capacitor whose voltage is Q(V)/C(0), so charge is conserved."""
    second = part.nodes[1]
    state = _curve_integral(part.manifest["bias_curve"], f"v({first},{second})")
    return [f"bcharge{index} charge{index} 0 v={state}",
            f"cx{index} charge{index} displaced{index} {part.parameters['value']:.17g}",
            f"vcharge{index} displaced{index} 0 0",
            f"fcharge{index} {first} {second} vcharge{index} 1"]


def _biased_inductor(part: Element, index: int, first: str) -> list[str]:
    """The dual form: the state is flux(I)/L(0), and its displacement current is the winding voltage."""
    second = part.nodes[1]
    state = _curve_integral(part.manifest["bias_curve"], f"i(vwinding{index})")
    return [f"vwinding{index} {first} winding{index} 0",
            f"bflux{index} flux{index} 0 v={state}",
            f"cflux{index} flux{index} linked{index} {part.parameters['value']:.17g}",
            f"vflux{index} linked{index} 0 0",
            f"hflux{index} winding{index} {second} vflux{index} 1"]


def emit_passive(part: Element, index: int) -> list[str]:
    lines, first = _parasitics(part, index)
    if "bias_curve" in part.manifest:
        emit_biased = {"capacitor": _biased_capacitor, "inductor": _biased_inductor}[part.kind]
        return [*lines, *emit_biased(part, index, first)]
    return [*lines, f"{_PREFIX[part.kind]}x{index} {first} {part.nodes[1]} {part.parameters['value']:.17g}"]


def bias_guard(part: Element, index: int) -> dict | None:
    """The solver vector that shows the part outside its bias data, where the lowering holds the last ratio."""
    curve = part.manifest.get("bias_curve")
    if curve is None:
        return None
    limit = sum((right - left) * (low + high) / 2 for (left, low), (right, high) in pairwise(curve))
    state, condition, unit = {"capacitor": ("charge", "voltage", "V"), "inductor": ("flux", "current", "A")}[part.kind]
    return {"vector": f"v({state}{index})", "limit": limit,
            "message": f"BIAS: {part.ref}: the {condition} leaves its bias curve, which ends at {curve[-1][0]:g} {unit}"}


def check_series(part: Element) -> None:
    """Refuse series parasitics on parts that have no lowering for them."""
    for key, (code, quantity, kinds) in _SERIES.items():
        value = part.manifest.get(key)
        if value is not None and (part.kind not in kinds or not isinstance(value, (int, float))
                                  or not math.isfinite(value) or value <= 0):
            raise ValueError(f"{code}: {part.ref}: unsupported or invalid series {quantity}")
