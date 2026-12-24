"""Turn an extraction into a simulation entry and check later that the entry still belongs to its board."""

import hashlib
import math
import re
from dataclasses import replace
from pathlib import Path

from tracecad.sim.interconnect_contracts import Interconnect

from .extraction import METHOD, Extraction, extract
from .ranges import Bounds, Limits
from .stack import Stackup, checked

_ANCHOR = "anchor"
# Far above rounding on any platform, far below any change of copper.
_RELATIVE_TOLERANCE = 1e-6


def interconnect(extraction: Extraction, name: str, *, resistive: bool = False) -> dict:
    """The extraction as an entry for `simulation_spec.interconnect`: one branch from the anchor to every terminal.

    A `resistive` entry leaves out inductance and capacitance, for benches much slower than the network.
    """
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
    if not resistive:
        shunts = [{"node": node, "capacitance_f": value} for node, value in zip(nodes, extraction.capacitance_f)]
    entry = {
        "id": name, "net": extraction.net, "return_net": extraction.return_net, "anchor": _ANCHOR,
        "terminals": [_terminal(node, pin, back) for node, pin, back in zip(nodes, pins, extraction.returns)],
        "branches": branches, "couplings": couplings, "shunts": shunts,
        "provenance": {
            "board_sha256": extraction.board_sha256, "stack_sha256": extraction.stack.digest,
            "stack": _record(extraction.stack), "method": METHOD,
            "temperature_c": extraction.stack.temperature_c, "resistance": _range(extraction.resistance),
            "inductance": _range(extraction.inductance), "capacitance": _range(extraction.capacitance),
            "lowest_hz": extraction.lowest_hz, "highest_hz": extraction.highest_hz,
            "assumptions": [note[:512] for note in extraction.assumptions]},
    }
    return Interconnect.model_validate(entry).model_dump(exclude_none=True)


def verify(design: dict, entry: dict, board: Path, stack: Stackup | None = None) -> None:
    """Raise ValueError unless this exact board, and this stack if given, still give the entry's values."""
    declared = Interconnect.model_validate(entry)
    stack = _known_stack(declared, stack)
    if declared.provenance.board_sha256 != hashlib.sha256(board.read_bytes()).hexdigest():
        raise ValueError(f"{declared.id} was extracted from another board; its layout has changed")
    _refuse_other_values(design, declared, board, stack)


def board_findings(design: dict, board: Path) -> list[dict]:
    """A finding for every extracted network of a design that its filled board does not give.

    KiCad writes new identifiers on every save, so this compares the values and not the file.
    """
    findings = []
    for entry in (design.get("simulation_spec") or {}).get("interconnect") or []:
        declared = Interconnect.model_validate(entry)
        try:
            _refuse_other_values(design, declared, board, _known_stack(declared, None))
        except ValueError as error:
            findings.append({"severity": "warning", "code": "interconnect_stale", "message":
                             f"Simulations use a network of {declared.net} that this board does not confirm: {error}."})
    return findings


def _known_stack(declared: Interconnect, stack: Stackup | None) -> Stackup:
    provenance = declared.provenance
    if provenance.method != METHOD:
        raise ValueError(f"{declared.id} was extracted by {provenance.method}; extract it again")
    if stack is None:
        if provenance.stack is None:
            raise ValueError(f"{declared.id} does not contain its stack")
        return provenance.stack.stackup()
    if provenance.stack_sha256 != checked(stack).digest:
        raise ValueError(f"{declared.id} was extracted for another stack")
    return stack


def _refuse_other_values(design: dict, declared: Interconnect, board: Path, stack: Stackup) -> None:
    pins = [(item.ref, item.pad) for item in declared.terminals]
    returns = {(item.ref, item.pad): (item.returns_at.ref, item.returns_at.pad)
               for item in declared.terminals if item.returns_at}
    # The share limits were applied when the entry was made; its ranges state the outcome.
    limits = Limits.without_shares(declared.provenance.highest_hz)
    current = extract(design, board, declared.net, pins, stack, return_net=declared.return_net, returns=returns,
                      limits=limits)
    resistive = all(branch.inductance_h is None for branch in declared.branches)
    expected = interconnect(replace(current, board_sha256=declared.provenance.board_sha256), declared.id, resistive=resistive)
    if difference := _difference(expected, declared.model_dump(exclude_none=True)):
        raise ValueError(f"{declared.id} differs from its board in {difference}")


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
    if isinstance(expected, dict) and isinstance(actual, dict) and expected.keys() == actual.keys():
        pairs = [(f"{path}.{key}" if path else key, expected[key], actual[key]) for key in expected]
    elif isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        pairs = [(f"{path}[{index}]", one, other) for index, (one, other) in enumerate(zip(expected, actual))]
    elif isinstance(expected, float) and isinstance(actual, float):
        return None if math.isclose(expected, actual, rel_tol=_RELATIVE_TOLERANCE) else path
    else:
        return None if expected == actual else path
    return next((found for where, one, other in pairs if (found := _difference(one, other, where))), None)
