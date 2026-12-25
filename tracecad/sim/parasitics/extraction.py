"""Extract the resistance, inductance and capacitance between any pads of a routed net and its return.

The result is a port model: for every terminal, the loop from the anchor pad through the net, the terminal and the
return copper back to the anchor. Return drops are part of that loop, so voltages are relative to each terminal's own
return pad. See docs/parasitics.md for the physics, validity and evidence.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from .charge import at_terminals
from .contacts import networks
from .layout import Layout, Pad, Pin, Track
from .loops import Conductors, Matrix, closed_inductance, conductors
from .network import Network, Node
from .partial import Piece
from .ranges import Bounds, CopperLoops, Limits, PlaneLoops
from .returns import (
    End,
    Plane,
    ReturnPath,
    find_plane,
    return_pads,
    through_copper,
    through_plane,
)
from .stack import Stackup, checked, refuse_impossible

_SHOWN_PADS = 12
_SHOWN_WARNINGS = 8
_SAVED = ("The values describe the copper as saved in the board file. After a change of parts, tracks or rules, a refill in KiCad "
          "can shape its zones differently.")


@dataclass(frozen=True)
class Element:
    """One conducting piece of copper: what was extracted from where."""

    role: str
    layers: tuple[str, ...]
    start_mm: tuple[float, float]
    end_mm: tuple[float, float]
    size_mm: float
    resistance_ohm: float
    height_mm: float | None


@dataclass(frozen=True)
class Extraction:
    """Port matrices in the order of `terminals`. `capacitance_f` lists the anchor first.

    `resistance_ohm` covers the whole loop at direct current, `fast_resistance_ohm` at `highest_hz`, and
    `net_resistance_ohm` only the net's own copper.
    `inductance_h` is the copper's share of each loop. `closed_inductance_h` adds a bare strip across every component,
    which is about the least that components contribute. `void_share` tells how much of an inductance the plane's holes
    and edges could add.
    `resistance` is the range at direct current. `fast_resistance` is the highest expected resistance at `highest_hz` against
    `resistance_ohm`. `doubts` are sentences about the saved board that everyone who uses the values should read.
    """

    net: str
    return_net: str
    anchor: Pin
    terminals: tuple[Pin, ...]
    returns: tuple[Pin | None, ...]
    resistance_ohm: tuple[tuple[float, ...], ...]
    fast_resistance_ohm: tuple[tuple[float, ...], ...]
    net_resistance_ohm: tuple[tuple[float, ...], ...]
    inductance_h: tuple[tuple[float, ...], ...]
    closed_inductance_h: tuple[tuple[float, ...], ...]
    capacitance_f: tuple[float, ...]
    resistance: Bounds
    fast_resistance: float
    inductance: Bounds
    capacitance: Bounds
    lowest_hz: float
    highest_hz: float
    elements: tuple[Element, ...]
    assumptions: tuple[str, ...]
    doubts: tuple[str, ...]
    board_sha256: str
    stack: Stackup
    limits: Limits
    void_share: float


def extract(design: dict, board: Path, net: str, pads: list[Pin], stack: Stackup, *, return_net: str,
            returns: Mapping[Pin, Pin] | None = None, limits: Limits | None = None) -> Extraction:
    """Extract the network between `pads[0]`, the anchor, and every other listed pad of a net.

    The values describe the copper as saved in this file, zones included. `returns` names the return pad of a terminal;
    otherwise its component's nearest pad on `return_net` counts. Raises ValueError with the reason for copper, planes or
    neighbours outside the model.
    """
    return extract_from(Layout(design, board, usable(stack)), net, pads, return_net=return_net, returns=returns, limits=limits)


def usable(stack: Stackup) -> Stackup:
    """The stack with plain values, if it has all that an extraction needs and nothing that no board has."""
    stack = checked(stack)
    refuse_impossible(stack)
    if stack.permittivity is None:
        raise ValueError("the stack must declare a permittivity between copper layers")
    return stack


def extract_from(layout: Layout, net: str, pads: list[Pin], *, return_net: str, returns: Mapping[Pin, Pin] | None = None,
                 limits: Limits | None = None) -> Extraction:
    """The same from a board that is already read, which several nets can share."""
    design, stack, limits = layout.design, layout.stack, limits or Limits()
    if limits.highest_hz < 1:
        raise ValueError("the highest frequency must be at least 1 Hz")
    pins = _terminals(design, net, pads, return_net)
    chosen = _chosen_returns(pins, returns or {})
    layout.refuse_unknown_copper()
    layout.refuse_zones(net)
    for own in (net, return_net):
        layout.once(Layout.refuse_shorts, own)
    paths, placed = networks(layout, net), layout.distinct_pads(net)
    network = paths[0]
    nodes: dict[Node, Pin] = {}
    for pin in pins:
        if pin not in placed:
            raise ValueError(f"{'.'.join(pin)} is not on the board")
        if (other := nodes.setdefault(network.pads[pin], pin)) != pin:
            raise ValueError(f"{'.'.join(pin)} shares its copper with {'.'.join(other)}; list one of them")
    back_pads = return_pads(layout, return_net, {pin: placed[pin].center for pin in pins}, chosen)
    ends = [(placed[pin], back) for pin, back in zip(pins, back_pads)]
    current, model = _trace(layout, paths, net, return_net, ends, limits)
    charge, capacitance_bounds = model.capacitance(network.edges, list(placed.values()))
    bridges = _bridges(ends, stack, model.plane)
    anchor, *terminals = (network.pads[pin] for pin in pins)
    own = [resistance if index < current.outward else 0.0 for index, resistance in enumerate(current.resistances)]
    return Extraction(
        net=net, return_net=return_net, anchor=pins[0], terminals=tuple(pins[1:]),
        returns=tuple(pad.pin if pad else None for pad in back_pads),
        resistance_ohm=_frozen(model.direct_resistance()),
        fast_resistance_ohm=_frozen(model.fast_resistance()),
        net_resistance_ohm=_frozen(current.combined(own, current.direct)),
        inductance_h=_frozen(current.inductance(current.fast)),
        closed_inductance_h=_frozen(closed_inductance(current, bridges, model.plane)),
        capacitance_f=tuple(at_terminals(charge, network.edges, anchor, terminals)),
        resistance=model.resistance_bounds(), fast_resistance=model.fast_ratio(), inductance=model.inductance_bounds(),
        capacitance=capacitance_bounds,
        lowest_hz=model.lowest_hz, highest_hz=limits.highest_hz,
        elements=_elements(current, model.heights),
        assumptions=(_SAVED, *_opened(limits), *model.assumptions(), *_pad_notes(design, net, pins, back_pads),
                     *_parity_notes(layout.warnings)),
        doubts=tuple(layout.doubts(return_net, model.plane.layer)) if model.plane else (),
        board_sha256=layout.sha256, stack=stack, limits=limits, void_share=model.void_share)


def _parity_notes(warnings: list[str]) -> list[str]:
    more = len(warnings) - _SHOWN_WARNINGS
    return [*(f"Parity warning: {message}" for message in warnings[:_SHOWN_WARNINGS]),
            *([f"{more} more parity warnings."] if more > 0 else [])]


def _opened(limits: Limits) -> list[str]:
    if not limits.opened:
        return []
    shares = ", ".join(f"{name} {value:g}" for name, value in limits.opened.items())
    return [f"Limits were opened ({shares}): all ranges are estimates, and so is the resistance at high frequency."]


def _terminals(design: dict, net: str, pads: list[Pin], return_net: str) -> list[Pin]:
    pins = [tuple(pad) for pad in pads]
    if len(pins) < 2 or len(set(pins)) != len(pins) or any(len(pin) != 2 for pin in pins):
        raise ValueError("list an anchor and at least one other pad, each once")
    if net == return_net:
        raise ValueError("a net cannot return through itself")
    parts = {part["ref"]: part["pins"] for part in design["components"]}
    for ref, pad in pins:
        if parts.get(ref, {}).get(pad) != net:
            raise ValueError(f"{ref}.{pad} is not on {net}")
    return pins


def _chosen_returns(pins: list[Pin], returns: Mapping[Pin, Pin]) -> dict[Pin, Pin]:
    chosen = {tuple(pin): tuple(pad) for pin, pad in returns.items()}
    for ref, pad in chosen.keys() - set(pins):
        raise ValueError(f"{ref}.{pad} has a return pad but is not a listed terminal")
    return chosen


def _trace(layout: Layout, paths: tuple[Network, Network], net: str, return_net: str, ends: list[End],
           limits: Limits) -> tuple[Conductors, PlaneLoops | CopperLoops]:
    """Follow the current through the net and back, over a plane where the return net has one."""
    fills = layout.fills
    tracks = [edge.piece for edge in paths[0].edges if isinstance(edge.piece, Track)]
    plane = find_plane(layout, fills, return_net, tracks)
    if plane:
        backs = through_plane(layout, return_net, plane, ends)
    else:
        backs = through_copper(layout, return_net, ends)

    def currents(network: Network, back: ReturnPath) -> Conductors:
        anchor, *terminals = (terminal.pin for terminal, _ in ends)
        nodes = {".".join(pin): network.pads[pin] for pin in terminals}
        return conductors(network.edges, network.pads[anchor], nodes, back.edges, back.nodes, layout.stack, plane)

    longest = currents(paths[0], backs[0])
    shortest = longest if (paths[0], backs[0]) == (paths[1], backs[1]) else currents(paths[1], backs[1])
    if plane:
        return longest, PlaneLoops(layout, net, fills, longest, shortest, backs[0], ends, limits)
    distinct = {pad.pin: pad for _, pad in ends}
    return longest, CopperLoops(layout, fills, longest, shortest, backs[0], list(distinct.values()), (net, return_net), limits)


def _bridges(ends: list[End], stack: Stackup, plane: Plane | None) -> list[Piece]:
    """A strip as wide as the pad from each terminal to its return, and the other way at the anchor."""
    result = []
    for index, (pad, back) in enumerate(ends):
        depth, layer = stack.middle(pad.layers[0]), stack.layers[pad.layers[0]]
        _, width = pad.sides
        start = (*pad.center, depth)
        end = (*pad.center, plane.depth) if back is None else (*back.center, stack.middle(back.layers[0]))
        upright = start[:2] == end[:2]
        bridge = Piece(start, end, radius=width / 2) if upright else Piece(start, end, width, layer[1])
        result.append(bridge if index else replace(bridge, start=bridge.end, end=bridge.start))
    return result


def _pad_notes(design: dict, net: str, pins: list[Pin], back_pads: list[Pad | None]) -> list[str]:
    notes = ["Pads are ideal. The component between a pad and its return pad is not part of the loop."]
    direct = [f"{ref}.{pad}" for (ref, pad), back in zip(pins, back_pads) if back is None]
    if direct:
        notes.append(f"Without a return pad of their own, these return into the plane beneath them: {_listed(direct)}.")
    others = [f"{part['ref']}.{pad}" for part in design["components"] for pad, name in part["pins"].items()
              if name == net and (part["ref"], pad) not in pins]
    if others:
        notes.append(f"Pads left on the anchor: {_listed(others)}.")
    return notes


def _listed(names: list[str]) -> str:
    more = f" and {len(names) - _SHOWN_PADS} more" if len(names) > _SHOWN_PADS else ""
    return ", ".join(names[:_SHOWN_PADS]) + more


def _elements(current: Conductors, heights: Mapping[str, float]) -> tuple[Element, ...]:
    result = []
    for index, edge in enumerate(current.edges):
        shape, role = edge.piece, "net" if index < current.outward else "return"
        if isinstance(shape, Track):
            height = abs(heights[shape.layer]) if shape.layer in heights else None
            result.append(Element(role, (shape.layer,), shape.start, shape.end, shape.width, edge.resistance, height))
        else:
            result.append(Element(role, (shape.upper, shape.lower), shape.at, shape.at, shape.drill,
                                  edge.resistance, None))
    return tuple(result)


def _frozen(matrix: Matrix) -> tuple[tuple[float, ...], ...]:
    return tuple(tuple(row) for row in matrix)
