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


def _condition_at(curve: list[list[float]], state: str) -> str:
    """The voltage or current at which the curve, integrated from zero, reaches the state.

    Between two points the integral is a parabola, and this form of its root also holds where the curve is flat.
    The part that is linear in the state stays outside the odd remainder, so the derivative is exact at zero too.
    """
    start, size = curve[0][1], f"abs({state})"
    segments, area = [], 0.0
    for (left, low), (right, high) in pairwise(curve):
        beyond, slope = f"({size}-{area:.17g})", (high - low) / (right - left)
        root = f"({low:.17g}+sqrt({low * low:.17g}+({2 * slope:.17g})*{beyond}))"
        area += (right - left) * (low + high) / 2
        segments.append((area, f"({left:.17g}+2*{beyond}/{root}-{size}/{start:.17g})"))
    end, last = curve[-1]
    segments.append((math.inf, f"({end:.17g}+({size}-{area:.17g})/{last:.17g}-{size}/{start:.17g})"))
    return f"{state}/{start:.17g}+sgn({state})*{_select(size, segments)}"


def _select(size: str, segments: list[tuple[float, str]]) -> str:
    """Nest the segments, so that the solver evaluates only the one that applies."""
    if len(segments) == 1:
        return segments[0][1]
    middle = len(segments) // 2
    return (f"({size}<{segments[middle - 1][0]:.17g} ? {_select(size, segments[:middle])}"
            f" : {_select(size, segments[middle:])})")


# A biased part keeps its charge or flux on a linear capacitor, which integrates it without loss, and the curve turns
# this state into the voltage or current of the part. Computing the state from the voltage instead can stop ngspice at
# a switching event. In a short step h an error of the voltage becomes a current C/h times as large. And where the
# charge flattens far enough, a tangent from there misses zero volts and lands as far on the other side, so Newton's
# method can circle. A tangent of the inverse curve cannot miss like that as long as the ratio falls outwards.

_AMPERES_PER_VOLT = 1000
_STORAGE_ROW_ESR_RATIO = 1e4
_STORAGE_ROW_MIN_S = 1e6
_STORAGE_ROW_MAX_S = 1e8
# Below this ESR the capped row is less than 1000 times the ESR conductance. Keep the original row there:
# the cap alone regressed low-ESR circuits.
_STORAGE_ROW_MIN_ESR_OHM = 1e-5


def _biased_capacitor(part: Element, index: int, first: str) -> list[str]:
    """`gflow` carries the current of the part. `charge` holds, as a voltage, the charge over the value at ratio 1.

    The node `flow` finds the current at which the part has the voltage of the curve. It holds the current in
    kiloamperes: for large capacitors at short steps, rounding exceeds the solver's tolerance of 1 uV if that means
    1 uA, and even more so the 1 pA of a branch current.
    """
    second = part.nodes[1]
    volts = _condition_at(part.manifest["bias_curve"], f"v(charge{index})")
    scale = 1.0
    esr = part.manifest.get("esr_ohm")
    if esr is not None and esr >= _STORAGE_ROW_MIN_ESR_OHM and "esl_h" in part.manifest:
        # Give the flow constraint more weight relative to the ESR stamp when both series parasitics are present.
        # Bound its scale before division; the series resistor itself still uses the declared ESR.
        divisor = max(esr, _STORAGE_ROW_ESR_RATIO / _STORAGE_ROW_MAX_S)
        scale = max(_STORAGE_ROW_MIN_S, _STORAGE_ROW_ESR_RATIO / divisor)
        volts = f"{scale:.17g}*({volts})"
    return [f"gdrop{index} 0 flow{index} {first} {second} {scale:.17g}",
            f"bvolts{index} flow{index} 0 i={volts}",
            f"gflow{index} {first} {second} flow{index} 0 {_AMPERES_PER_VOLT}",
            f"gcharge{index} 0 charge{index} flow{index} 0 {_AMPERES_PER_VOLT}",
            f"ccharge{index} charge{index} 0 {part.parameters['value']:.17g}"]


def _biased_inductor(part: Element, index: int, first: str) -> list[str]:
    """`vwinding` carries the current of the part. `flux` holds, as a voltage, the flux over the value at ratio 1."""
    amperes = _condition_at(part.manifest["bias_curve"], f"v(flux{index})")
    return [f"vwinding{index} {first} winding{index} 0",
            f"bwinding{index} winding{index} {part.nodes[1]} i={amperes}",
            f"gflux{index} 0 flux{index} winding{index} {part.nodes[1]} 1",
            f"cflux{index} flux{index} 0 {part.parameters['value']:.17g}"]


def emit_passive(part: Element, index: int) -> list[str]:
    lines, first = _parasitics(part, index)
    if "bias_curve" in part.manifest:
        emit_biased = {"capacitor": _biased_capacitor, "inductor": _biased_inductor}[part.kind]
        return [*lines, *emit_biased(part, index, first)]
    return [*lines, f"{_PREFIX[part.kind]}x{index} {first} {part.nodes[1]} {part.parameters['value']:.17g}"]


def inductances(part: Element, index: int) -> dict[str, str]:
    """The elements of `emit_passive` that stand for an inductance, each as `current` or `state`.

    A `current` element carries the current of a coil and is written as `name node node value`. Lifting its second
    node opens the whole coil. A `state` is to be left alone, because a capacitor in series blocks a direct current.
    """
    found = {}
    if "esl_h" in part.manifest:
        found[f"lesl{index}"] = "state" if part.kind == "capacitor" else "current"
    if part.kind == "inductor":
        found[f"vwinding{index}" if "bias_curve" in part.manifest else f"lx{index}"] = "current"
    return found


def bias_guard(part: Element, index: int) -> dict | None:
    """The voltage across a biased dielectric, or the current of a biased winding, up to which the data reach.

    Beyond that the lowering holds the last ratio, so that the solver can pass through on its way to a solution.
    """
    curve = part.manifest.get("bias_curve")
    if curve is None:
        return None
    _, first = _parasitics(part, index)
    quantity, condition, unit = {"capacitor": (f"v({first},{part.nodes[1]})", "voltage", "V"),
                                 "inductor": (f"i(vwinding{index})", "current", "A")}[part.kind]
    return {"quantity": quantity, "limit": curve[-1][0],
            "message": f"BIAS: {part.ref}: the {condition} leaves its bias curve, which ends at {curve[-1][0]:g} {unit}"}


def check_series(part: Element) -> None:
    """Refuse series parasitics on parts that have no lowering for them."""
    for key, (code, quantity, kinds) in _SERIES.items():
        value = part.manifest.get(key)
        if value is not None and (part.kind not in kinds or not isinstance(value, (int, float))
                                  or not math.isfinite(value) or value <= 0):
            raise ValueError(f"{code}: {part.ref}: unsupported or invalid series {quantity}")
