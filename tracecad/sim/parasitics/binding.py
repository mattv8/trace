"""Turn an extraction into a simulation entry, and extract the entry's values again to compare them with a board."""

import hashlib
import math
import re
from dataclasses import replace
from pathlib import Path

from tracecad.sim.interconnect_contracts import Interconnect

from . import METHOD, is_outdated
from .extraction import Extraction, extract_from, usable
from .layout import Layout
from .ranges import KNOWN_LOSS_SHARE, Bounds, Limits
from .stack import Stackup, checked

_ANCHOR = "anchor"
# Share of a loop's resistance that the reactance of its extracted inductance may reach where an entry leaves that out. At low
# frequency the return spreads in a plane, and the inductance is up to nine times higher. Against a meshed plane, tracks 0.3
# and 2.5 mm wide, 0.1 and 0.5 mm high, had an impedance 0.3 to 6.4 % above their resistance at this limit.
_REACTIVE_SHARE = 0.02
# Far above rounding on any platform, far below any change of copper.
_RELATIVE_TOLERANCE = 1e-6


def interconnect(extraction: Extraction, name: str, *, resistive: bool = False) -> dict:
    """The extraction as an entry for `simulation_spec.interconnect`: one branch from the anchor to every terminal.

    A `resistive` entry leaves out inductance and capacitance, for benches much slower than the network.
    """
    if not resistive and extraction.void_share > KNOWN_LOSS_SHARE:
        raise ValueError(f"holes and edges of the plane could add {extraction.void_share:.0%} to an inductance; the resistance at "
                         f"high frequency is unknown above {KNOWN_LOSS_SHARE:.0%}, so only resistive=True is possible")
    pins = (extraction.anchor, *extraction.terminals)
    nodes = [_ANCHOR, *(re.sub(r"[^A-Za-z0-9_-]", "_", f"{ref}-{pad}") for ref, pad in extraction.terminals)]
    branches, couplings, shunts = [], [], []
    for k, node in enumerate(nodes[1:]):
        dynamic = {"inductance_h": extraction.inductance_h[k][k], "damping_ohm": _damping(extraction, k)}
        branches.append({"id": node, "start": _ANCHOR, "end": node, "resistance_ohm": extraction.resistance_ohm[k][k],
                         **({} if resistive else dynamic)})
        for j in range(k):
            dynamic = {"inductance_h": extraction.inductance_h[k][j]}
            couplings.append({"first": node, "second": nodes[1 + j], "resistance_ohm": extraction.resistance_ohm[k][j],
                              **({} if resistive else dynamic)})
    if resistive:
        validity = {"resistive_to_hz": _resistive_to(extraction)}
    else:
        shunts = [{"node": node, "capacitance_f": value} for node, value in zip(nodes, extraction.capacitance_f)]
        validity = {"fast_resistance": extraction.fast_resistance, "inductance": _range(extraction.inductance),
                    "capacitance": _range(extraction.capacitance)}
    entry = {
        "id": name, "net": extraction.net, "return_net": extraction.return_net, "anchor": _ANCHOR,
        "terminals": [_terminal(node, pin, back) for node, pin, back in zip(nodes, pins, extraction.returns)],
        "branches": branches, "couplings": couplings, "shunts": shunts,
        "provenance": {
            "board_sha256": extraction.board_sha256, "stack_sha256": extraction.stack.digest,
            "stack": _record(extraction.stack), "method": METHOD,
            "opened_limits": extraction.limits.opened or None,
            "temperature_c": extraction.stack.temperature_c, "resistance": _range(extraction.resistance), **validity,
            "lowest_hz": extraction.lowest_hz, "highest_hz": extraction.highest_hz,
            "assumptions": [note[:512] for note in extraction.assumptions], "doubts": list(extraction.doubts)},
    }
    return Interconnect.model_validate(entry).model_dump(exclude_none=True)


def verify(design: dict, entry: dict, board: Path, stack: Stackup | None = None) -> None:
    """Raise ValueError unless this exact board, and this stack if given, still give the entry's values."""
    declared = Interconnect.model_validate(entry)
    own = own_stack(declared)
    if stack is not None and checked(stack).digest != own.digest:
        raise ValueError(f"{declared.id} was extracted for another stack")
    if declared.provenance.board_sha256 != hashlib.sha256(board.read_bytes()).hexdigest():
        raise ValueError(f"{declared.id} was extracted from another board; its layout has changed")
    if path := difference(declared, Layout(design, board, own)):
        raise ValueError(f"{declared.id} differs from its board in {path}")


def own_stack(declared: Interconnect) -> Stackup:
    """The stack for which this extractor made the entry. Raises ValueError with the reason when it did not."""
    provenance = declared.provenance
    if is_outdated(provenance.method):
        raise ValueError(f"{declared.id} was extracted by {provenance.method}, not by the current {METHOD}; extract it again")
    if provenance.method != METHOD:
        raise ValueError(f"made by {provenance.method}")
    if provenance.stack is None:
        raise ValueError(f"{declared.id} does not contain its stack")
    return usable(provenance.stack.stackup())


def difference(declared: Interconnect, layout: Layout) -> str | None:
    """Path of the first value that a board does not give, whatever file the entry came from."""
    provenance = declared.provenance
    pins = [(item.ref, item.pad) for item in declared.terminals]
    returns = {(item.ref, item.pad): (item.returns_at.ref, item.returns_at.pad)
               for item in declared.terminals if item.returns_at}
    limits = Limits(**{"highest_hz": provenance.highest_hz, **(provenance.opened_limits or {})})
    current = extract_from(layout, declared.net, pins, return_net=declared.return_net, returns=returns, limits=limits)
    resistive = all(branch.inductance_h is None for branch in declared.branches)
    expected = interconnect(replace(current, board_sha256=provenance.board_sha256), declared.id, resistive=resistive)
    return _difference(expected, declared.model_dump(exclude_none=True))


def _resistive_to(extraction: Extraction) -> float:
    """Highest frequency at which the resistance alone stands for every loop."""
    return min(_REACTIVE_SHARE * extraction.resistance_ohm[k][k] / (2 * math.pi * extraction.inductance_h[k][k] * extraction.inductance.high)
               for k in range(len(extraction.terminals)))


def _damping(extraction: Extraction, loop: int) -> float:
    """Loss across a branch's inductance that raises the loop to its resistance at the highest frequency.

    Coupled branches each add their share. Without this loss, inductance and pad capacitance would ring undamped far
    above the frequencies for which the values hold.
    """
    omega = 2 * math.pi * extraction.highest_hz
    added = extraction.fast_resistance_ohm[loop][loop] - extraction.resistance_ohm[loop][loop]
    return omega**2 * sum(value**2 for value in extraction.inductance_h[loop]) / added


def _record(stack: Stackup) -> dict:
    """The stack in values that survive JSON."""
    values = {name: list(value) if isinstance(value, tuple) else value for name, value in vars(stack).items()}
    return {**values, "layers": {name: list(place) for name, place in stack.layers.items()}}


def _terminal(node: str, pin: tuple[str, str], back: tuple[str, str] | None) -> dict:
    ref, pad = pin
    returned = {"returns_at": {"ref": back[0], "pad": back[1]}} if back else {}
    return {"node": node, "ref": ref, "pad": pad, **returned}


def _range(bounds: Bounds) -> dict:
    return {"low": bounds.low, "high": bounds.high}


def _difference(expected: object, actual: object, path: str = "") -> str | None:
    """Path of the first value that differs by more than rounding."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        pairs = [(f"{path}.{key}" if path else key, expected.get(key), actual.get(key)) for key in (*expected, *actual)]
    elif isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        pairs = [(f"{path}[{index}]", one, other) for index, (one, other) in enumerate(zip(expected, actual))]
    elif isinstance(expected, float) and isinstance(actual, float):
        return None if math.isclose(expected, actual, rel_tol=_RELATIVE_TOLERANCE) else path
    else:
        return None if expected == actual else path
    return next((found for where, one, other in pairs if (found := _difference(one, other, where))), None)
