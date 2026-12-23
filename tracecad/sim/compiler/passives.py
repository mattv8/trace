"""Lower resistors, capacitors and inductors with their series parasitics."""

import math

from ..connectivity import Element

PASSIVES = ("resistor", "capacitor", "inductor")
_PREFIX = {"resistor": "r", "capacitor": "c", "inductor": "l"}
_UNSUPPORTED = ("esl_h", "bias_curve", "temperature_curve")


def emit_passive(part: Element, index: int) -> list[str]:
    if any(key in part.manifest for key in _UNSUPPORTED):
        raise ValueError(f"UNSUPPORTED: {part.ref}: no lowering for this variation")
    nodes = " ".join(part.nodes)
    value = f"{part.parameters['value']:.17g}"
    esr = part.manifest.get("esr_ohm")
    if esr is None:
        return [f"{_PREFIX[part.kind]}x{index} {nodes} {value}"]
    first, second = part.nodes
    return [f"resr{index} {first} esr{index} {esr:.17g}",
            f"{_PREFIX[part.kind]}x{index} esr{index} {second} {value}"]


def check_series(part: Element) -> None:
    """Refuse series resistance on parts that have no lowering for it."""
    esr = part.manifest.get("esr_ohm")
    if esr is not None and (part.kind not in ("capacitor", "inductor") or
                            not isinstance(esr, (int, float)) or not math.isfinite(esr) or esr <= 0):
        raise ValueError(f"ESR: {part.ref}: unsupported or invalid series resistance")
