"""Capacitance of a routed net to its return, lumped at the net's terminals."""

import math
from itertools import pairwise

from shapely.geometry import Point as Location
from shapely.ops import unary_union

from .kicad import Point
from .layout import Pad, Track
from .linear import solve
from .lines import EPS0, CrossSection
from .loops import piece
from .network import Barrel, Edge, Node, potentials
from .partial import Piece, reciprocal_distance
from .returns import Plane
from .stack import Stackup

_MAX_PIECES = 160
_FINEST_MM = 1.0
_SMALL_PAD = 0.5  # Width over height above the plane below which the two ends of a pad share their field.
_SMALL_PAD_EXCESS = 1 / 3


def cross_section(layer: str, width: float, stack: Stackup, plane: Plane) -> CrossSection:
    """The track between its return plane and whatever lies on its other side."""
    downwards = stack.layers[plane.layer][0] > stack.layers[layer][0]
    return CrossSection(width, stack.layers[layer][1], stack.side(layer, downwards, plane.layer),
                        stack.side(layer, not downwards, None))


def to_plane(edges: list[Edge], pads: list[Pad], stack: Stackup, plane: Plane) -> tuple[dict[Node, float], float]:
    """Capacitance in F at every node, and how much of the total is uncertain.

    Tracks count outside pads. The rings of a via see a hole in the plane, so half of their capacitance to an
    unbroken plane stands for a value between none and all of it. Pads much smaller than their height above the
    plane come out up to a third too high.
    """
    nodes: dict[Node, float] = {}
    uncertain = 0.0
    lands = {layer: unary_union([pad.shape for pad in pads if layer in pad.layers]) for layer in stack.layers}
    tracks = [edge for edge in edges if isinstance(edge.piece, Track)]
    per_metre = {(layer, width): cross_section(layer, width, stack, plane).capacitance()
                 for layer, width in {(edge.piece.layer, edge.piece.width) for edge in tracks}}
    for edge in tracks:
        track = edge.piece
        value = per_metre[track.layer, track.width] * track.line.difference(lands[track.layer]).length * 1e-3
        for node in (edge.first, edge.second):
            nodes[node] = nodes.get(node, 0.0) + value / 2
    for pad in pads:
        for layer in pad.layers:
            if layer != plane.layer and (pad.drill is None or layer == pad.layers[0]):
                length, width = pad_sides(pad)
                value = _patch(length, width, layer, stack, plane)
                if width < _SMALL_PAD * abs(stack.middle(layer) - plane.depth):
                    uncertain += value * _SMALL_PAD_EXCESS
                node = (pad.center, pad.layers[0])
                nodes[node] = nodes.get(node, 0.0) + value
    rings: dict[Point, float] = {}
    for edge in edges:
        if isinstance(edge.piece, Barrel):
            rings[edge.piece.at] = edge.piece.size
    for at, size in rings.items():
        side = size * math.sqrt(math.pi) / 2
        value = sum(_patch(side, side, layer, stack, plane) for layer in (stack.names[0], stack.names[-1])
                    if layer != plane.layer and not lands[layer].covers(Location(at))) / 2
        uncertain += value
        node = next(edge.first for edge in edges if isinstance(edge.piece, Barrel) and edge.piece.at == at)
        nodes[node] = nodes.get(node, 0.0) + value
    return nodes, uncertain


def to_copper(forward: list[Edge], pads: list[Pad], back: list[Edge], back_pads: list[Pad],
              stack: Stackup) -> dict[Node, float]:
    """Capacitance in F between two routed nets in vacuum, shared between nodes by their charge."""
    spacing = _FINEST_MM
    while True:
        sides = [_charged(edges, lands, stack, spacing) for edges, lands in ((forward, pads), (back, back_pads))]
        if sum(map(len, sides)) <= _MAX_PIECES:
            break
        spacing *= 1.5
    pieces = [part for side in sides for _, part in side]
    count = len(sides[0])
    potential = [[0.0] * len(pieces) for _ in pieces]
    for i, one in enumerate(pieces):
        for j, other in enumerate(pieces[:i + 1]):
            value = reciprocal_distance(one, other) / (one.length * other.length)
            potential[i][j] = potential[j][i] = value * 1e3 / (4 * math.pi * EPS0)
    # Equal and opposite total charge: superpose the solutions for a unit potential on either net.
    unit = [[float(index < count) for index in range(len(pieces))], [float(index >= count) for index in range(len(pieces))]]
    first, second = solve(potential, unit)
    own, shared, other = sum(first[:count]), sum(first[count:]), sum(second[count:])
    denominator = own + 2 * shared + other
    raised, lowered = (other + shared) / denominator, -(own + shared) / denominator
    nodes: dict[Node, float] = {}
    for (node, _), one, two in zip(sides[0], first, second):
        nodes[node] = nodes.get(node, 0.0) + raised * one + lowered * two
    return nodes


def at_terminals(nodes: dict[Node, float], edges: tuple[Edge, ...], anchor: Node, terminals: list[Node]) -> list[float]:
    """Move every node's capacitance to the terminals so that slow voltage differences store the same charge.

    The result lists the anchor first.
    """
    voltages = potentials(edges, anchor, terminals)
    ports = [[voltages[node][k] for k in range(len(terminals))] for node in terminals]
    shares = solve(ports, [[float(i == j) for i in range(len(terminals))] for j in range(len(terminals))])
    result = [0.0] * (len(terminals) + 1)
    for node, value in nodes.items():
        parts = [sum(voltages[node][m] * share[m] for m in range(len(terminals))) for share in shares]
        result[0] += value * (1 - sum(parts))
        for k, part in enumerate(parts, 1):
            result[k] += value * part
    return result


def pad_sides(pad: Pad) -> tuple[float, float]:
    """Length and width of the rectangle with the pad's area and proportions."""
    corners = list(pad.shape.minimum_rotated_rectangle.exterior.coords)
    first, second = math.dist(corners[0], corners[1]), math.dist(corners[1], corners[2])
    shrink = math.sqrt(pad.shape.area / (first * second))
    return max(first, second) * shrink, min(first, second) * shrink


def _patch(length: float, width: float, layer: str, stack: Stackup, plane: Plane) -> float:
    """A rectangle over a plane as a short line with two open ends."""
    line = cross_section(layer, width, stack, plane)
    return line.capacitance() * (length + 2 * line.end_extension()) * 1e-3


def _charged(edges: list[Edge], pads: list[Pad], stack: Stackup, spacing: float) -> list[tuple[Node, Piece]]:
    """Short straight pieces of a net's copper, each with the node its charge belongs to."""
    result = []
    for edge in edges:
        whole = piece(edge, stack)
        parts = max(1, math.ceil(whole.length / spacing))
        for index in range(parts):
            ends = [tuple(a + (b - a) * fraction for a, b in zip(whole.start, whole.end))
                    for fraction in (index / parts, (index + 1) / parts)]
            node = edge.first if index < parts / 2 else edge.second
            result.append((node, Piece(*ends, whole.width, whole.thickness, whole.radius)))
    for pad in pads:
        length, width = pad_sides(pad)
        depth = stack.middle(pad.layers[0])
        corners = list(pad.shape.minimum_rotated_rectangle.exterior.coords)
        a, b = max(pairwise(corners[:3]), key=lambda ends: math.dist(*ends))
        scale = length / math.dist(a, b) / 2
        dx, dy = (b[0] - a[0]) * scale, (b[1] - a[1]) * scale
        x, y = pad.center
        result.append(((pad.center, pad.layers[0]), Piece((x - dx, y - dy, depth), (x + dx, y + dy, depth), width,
                                                          stack.layers[pad.layers[0]][1])))
    return result
