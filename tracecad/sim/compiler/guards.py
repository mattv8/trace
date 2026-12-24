"""Lower range checks, which refuse a run in which a part leaves the data that its model was given.

A guard is `{"quantity": ..., "limit": ..., "message": ...}`. The quantity is `v(node)`, `v(node,node)` or
`i(voltage source)`, and its magnitude may not exceed the limit at the operating point or at any time point that the
solver accepts, also before the recording starts. A guard with `"final": True` judges only the end of the run.
"""

import re

_QUANTITY = re.compile(r"v\((?P<first>\w+)(?:,(?P<second>\w+))?\)|i\(\w+\)")
_TOLERANCE = 1e-6
# A switch controlled by a current keeps the state of the last accepted time point while its control is within the
# hysteresis. One controlled by a voltage would keep that of a discarded trial.
_LATCH = ["vfull full 0 1", ".model latch csw(it=0 ih=0.5 ron=1 roff=1g)"]


def lower_guards(guards: list[dict], bench: dict) -> tuple[list[str], list[dict]]:
    """The elements that the guards need, and the checks for the backend.

    A check refuses the run if one recorded vector, or the difference of two, exceeds its limit.
    """
    late = bench["analysis"] == "tran" and bench.get("solver", {}).get("record_from_s", 0) > 0
    lines, checks = [], []
    for index, guard in enumerate(guards):
        vectors, limit = _vectors(guard["quantity"]), guard["limit"] * (1 + _TOLERANCE)
        final = guard.get("final", False)
        if late and not final:
            lines += _memory(index, guard["quantity"], limit)
            vectors, limit, final = [f"v(memory{index})"], 0.5, True
        if vectors:
            checks.append({"vectors": vectors, "limit": limit, "final": final, "message": guard["message"]})
    return [*lines, *(_LATCH if lines else [])], checks


def _vectors(quantity: str) -> list[str]:
    """What to record for a quantity. It needs no element, so a check cannot influence the circuit that it judges."""
    match = _QUANTITY.fullmatch(quantity)
    if match is None:
        raise ValueError(f"unsupported quantity of a range check: {quantity}")
    if match["first"] is None:
        return [quantity]
    return [f"v({node})" for node in match.groups() if node not in (None, "0")]


def _memory(index: int, quantity: str, limit: float) -> list[str]:
    """A node that goes from 0 V to 1 V at the first accepted time point outside the limit, and stays there.

    The control is 1 A outside and 0 A inside, where the switch keeps its state. At the operating point it is -1 A inside,
    which opens the switch. A memory with a charge would limit the steps of the solver, and the trapezoidal rule could
    empty it.
    """
    return [f"boutside{index} 0 outside{index} i=(abs({quantity})>{limit:.17g}) ? 1 : ((time>0) ? 0 : -1)",
            f"voutside{index} outside{index} 0 0",
            f"wmemory{index} full memory{index} voutside{index} latch",
            f"rmemory{index} memory{index} 0 1k"]
