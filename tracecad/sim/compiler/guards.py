"""Lower range checks, which refuse a run in which a part leaves the data that its model was given.

A guard is `{"quantity": ..., "limit": ..., "message": ...}`. The quantity is `v(node)`, `v(node,node)` or
`i(voltage source)`, and its magnitude may not exceed the limit at the operating point or at any time point that the
solver accepts, also before the recording starts. `"range": (low, high)` in place of the limit keeps the quantity between
two values. A guard with `"final": True` judges only the end of the run.
"""

import math
import re

from ..contracts import LOOSEST_RELTOL, LOOSEST_VNTOL_V

_QUANTITY = re.compile(r"v\(\w+(?:,\w+)?\)|i\(\w+\)")
# The solver reads about 11 digits of a constant in an expression, far more than this margin of the limit needs.
_TOLERANCE = 1e-6
# What rests at an end of zero is only as exact as the solver. These are its default tolerances.
_VOLTAGE_FLOOR_V = 1e-6
_CURRENT_FLOOR_A = 1e-12
# The solver accepts a solution once no node changes by more than `reltol` of its voltage plus `vntol`. A changed guard moves
# the sum on its node by at least 1 V. This many guards on a node keep that beyond the loosest settings of a bench, so
# the recorded sum belongs to the recorded time point.
_PER_NODE = int(math.log2(1 + (1 - LOOSEST_VNTOL_V) / LOOSEST_RELTOL))
assert _PER_NODE >= 1 and LOOSEST_RELTOL * (2**_PER_NODE - 1) + LOOSEST_VNTOL_V < 1
# A switch controlled by a current keeps the state of the last accepted time point while its control is within the
# hysteresis. One controlled by a voltage would keep that of a discarded trial.
_LATCH = ["vfull full 0 1", ".model latch csw(it=0 ih=0.5 ron=1 roff=1g)"]


def lower_guards(guards: list[dict], bench: dict) -> tuple[list[str], list[dict]]:
    """The elements that check the guards inside the circuit, and what the backend reads: one check for each guard, in order.

    A violated guard adds its own power of two to the voltage of a node that it shares with a few others. So the output
    hardly grows with the number of guards, and nothing is drawn from the circuit. Guards that judge only the end have
    nodes of their own, because their changes during the run would hide those that count.
    """
    late = bench["analysis"] == "tran" and bench.get("solver", {}).get("record_from_s", 0) > 0
    lines, checks, taken = [], [], {"checks": 0, "endchecks": 0}
    for index, guard in enumerate(guards):
        final = guard.get("final", False)
        group = "endchecks" if final else "checks"
        number, bit = divmod(taken[group], _PER_NODE)
        taken[group] += 1
        outside = _outside(guard)
        if late and not final:
            lines += _memory(index, outside)
            outside = f"v(memory{index})>0.5"
        if bit == 0:
            lines.append(f"r{group}{number} {group}{number} 0 1")
        lines.append(f"bcheck{index} 0 {group}{number} i=({outside}) ? {2**bit} : 0")
        checks.append({"vector": f"v({group}{number})", "bit": bit, "final": final, "message": guard["message"]})
    return [*lines, *(_LATCH if late and taken["checks"] else [])], checks


def _outside(guard: dict) -> str:
    if not _QUANTITY.fullmatch(guard["quantity"]):
        raise ValueError(f"unsupported quantity of a range check: {guard['quantity']}")
    if "range" in guard:
        # Each end has a tolerance of its own. One from the width would let a far end loosen the near one.
        low, high = guard["range"]
        quantity = guard["quantity"]
        floor = _VOLTAGE_FLOOR_V if quantity.startswith("v(") else _CURRENT_FLOOR_A
        lower = low - (_TOLERANCE * abs(low) or floor)
        upper = high + (_TOLERANCE * abs(high) or floor)
        return f"({quantity}<({lower:.17g})) || ({quantity}>({upper:.17g}))"
    return f"abs({guard['quantity']})>{guard['limit'] * (1 + _TOLERANCE):.17g}"


def _memory(index: int, outside: str) -> list[str]:
    """A node that goes from 0 V to 1 V at the first accepted time point outside the limit, and stays there.

    The control is 1 A outside and 0 A inside, where the switch keeps its state. At the operating point it is -1 A inside,
    which opens the switch. A memory with a charge would limit the steps of the solver, and the trapezoidal rule could
    empty it.
    """
    return [f"boutside{index} 0 outside{index} i=({outside}) ? 1 : ((time>0) ? 0 : -1)",
            f"voutside{index} outside{index} 0 0",
            f"wmemory{index} full memory{index} voutside{index} latch",
            f"rmemory{index} memory{index} 0 1k"]
