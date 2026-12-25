"""Loop resistance and inductance between a net's terminals and its return, from currents in every copper piece."""

import math
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from shapely.geometry import Point as Location

from .layout import Track
from .linear import Matrix, solve
from .network import Edge, Node, potentials
from .partial import Piece, mutual
from .returns import Plane
from .stack import Stackup

_NO_CURRENT = 1e-9
_SHORTEST_MM = 0.02


class Part(NamedTuple):
    """A straight part of the way along an edge. The inductance counts for the straight piece from node to node, whose length
    is `scale` times that of the whole way."""

    edge: int
    track: Track
    scale: float


@dataclass(frozen=True)
class Conductors:
    """Copper pieces that carry current, and the current in each per ampere drawn at every one of the `terminals`.

    `direct` holds the division at direct current; `fast` the division that stores the least magnetic energy. Every one of
    the `cycles` is a closed path of one ampere. The first `outward` edges belong to the net, the others to its return.
    """

    terminals: tuple[str, ...]
    edges: tuple[Edge, ...]
    pieces: tuple[Piece, ...]
    outward: int
    direct: Matrix
    fast: Matrix
    partial: Matrix
    cycles: Matrix = field(default_factory=list)

    @property
    def resistances(self) -> list[float]:
        return [edge.resistance for edge in self.edges]

    @property
    def tracks(self) -> list[tuple[int, Track]]:
        """Tracks with their edge index."""
        return [(index, edge.piece) for index, edge in enumerate(self.edges) if isinstance(edge.piece, Track)]

    @property
    def parts(self) -> list[Part]:
        """The way along every track from node to node, for which its inductance counts: in a pad up to the centre."""
        return [part for index, track in self.tracks for part in _between_nodes(index, track, self.pieces[index])]

    def inductance(self, currents: Matrix) -> Matrix:
        """Loop inductance between terminals under these currents."""
        flux = [[sum(row[j] * other[j] for j in range(len(other))) for row in self.partial] for other in currents]
        return [[sum(a * b for a, b in zip(one, linked)) for linked in flux] for one in currents]

    def combined(self, values: list[float], currents: Matrix) -> Matrix:
        """What one value per piece, such as its resistance, adds up to between terminals."""
        return [[sum(value * a * b for value, a, b in zip(values, one, other)) for other in currents]
                for one in currents]

    def divided(self, resistances: list[float]) -> Matrix:
        """Direct currents if the pieces had these resistances instead."""
        diagonal = [[value if i == j else 0.0 for j in range(len(resistances))] for i, value in enumerate(resistances)]
        return _least_energy(diagonal, self.direct, self.cycles)


def conductors(forward: tuple[Edge, ...], anchor: Node, terminals: dict[str, Node],
               back: tuple[Edge, ...], back_nodes: tuple[Node, ...], stack: Stackup,
               plane: Plane | None) -> Conductors:
    """Trace one ampere from the anchor through each terminal and back to the anchor's return pad."""
    # `potentials` drives current from a terminal to the reference: along the return, against the forward net.
    there = [[-value for value in row] for row in _currents(forward, anchor, list(terminals.values()))]
    back_again = _currents(back, back_nodes[0], list(back_nodes[1:]))
    edges = (*forward, *back)
    direct = [[*one, *other] for one, other in zip(there, back_again)]
    loops = [*_cycles(forward, 0), *_cycles(back, len(forward))]
    kept = [index for index in range(len(edges))
            if any(abs(row[index]) > _NO_CURRENT for row in direct) or any(index in loop for loop in loops)]
    outward = sum(index < len(forward) for index in kept)
    edges = tuple(edges[index] for index in kept)
    direct = [[row[index] for index in kept] for row in direct]
    pieces = tuple(piece(edge, stack) for edge in edges)
    partial = [[0.0] * len(pieces) for _ in pieces]
    for i, one in enumerate(pieces):
        for j, other in enumerate(pieces[:i + 1]):
            partial[i][j] = partial[j][i] = _with_images(one, other, plane)
    cycles = [[loop.get(index, 0.0) for index in kept] for loop in loops]
    return Conductors(tuple(terminals), edges, pieces, outward, direct, _least_energy(partial, direct, cycles), partial, cycles)


def closed_inductance(loops: Conductors, bridges: list[Piece], plane: Plane | None) -> Matrix:
    """Loop inductance with a straight strip across every component, the anchor's from its return to the net.

    Only a closed loop has an inductance of its own, whatever the split between copper and components.
    """
    linked = [[_with_images(bridge, part, plane) for part in loops.pieces] for bridge in bridges]
    between = [[_with_images(one, other, plane) for other in bridges] for one in bridges]
    result = loops.inductance(loops.fast)
    for k, one in enumerate(loops.fast, 1):
        for j, other in enumerate(loops.fast, 1):
            result[k - 1][j - 1] += sum(
                sum(value * current for value, current in zip(linked[bridge], other)) for bridge in (0, k)) + sum(
                sum(value * current for value, current in zip(linked[bridge], one)) for bridge in (0, j)) + sum(
                between[a][b] for a in (0, k) for b in (0, j))
    return result


def piece(edge: Edge, stack: Stackup) -> Piece:
    """The edge as a straight conductor between the middles of its copper layers and, in a pad, the pad's centre."""
    shape = edge.piece
    if isinstance(shape, Track):
        depth = stack.middle(shape.layer)
        ends = [node[0] if isinstance(node, tuple) else point
                for node, point in ((edge.first, shape.start), (edge.second, shape.end))]
        return Piece((*ends[0], depth), (*ends[1], depth), width=shape.width, thickness=stack.layers[shape.layer][1])
    return Piece((*shape.at, stack.middle(shape.upper)), (*shape.at, stack.middle(shape.lower)),
                 radius=(shape.drill + stack.via_plating_mm) / 2)


def _between_nodes(index: int, track: Track, straight: Piece) -> list[Part]:
    """The track where it was drawn, and what is missing from there to the middles of its pads."""
    line, nodes = track.line, (straight.start[:2], straight.end[:2])
    first, second = (line.project(Location(node)) for node in nodes)
    ends = [(place.x, place.y) for place in map(line.interpolate, (first, second))]
    ways = [(nodes[0], ends[0]), (ends[0], ends[1]), (ends[1], nodes[1])] if first < second else []
    ways = [way for way in ways if math.dist(*way) > _SHORTEST_MM] or [nodes]
    scale = straight.length / sum(math.dist(*way) for way in ways)
    return [Part(index, replace(track, start=start, end=end), scale) for start, end in ways]


def _with_images(one: Piece, other: Piece, plane: Plane | None) -> float:
    if plane is None:
        return mutual(one, other)
    sides = [(item.start[2] + item.end[2]) / 2 > plane.depth for item in (one, other)]
    if sides[0] != sides[1]:
        return 0.0
    return mutual(one, other) + mutual(one, other.mirrored(plane.depth))


def _currents(edges: tuple[Edge, ...], reference: Node, injections: list[Node]) -> Matrix:
    if not edges:
        return [[] for _ in injections]
    voltages = potentials(edges, reference, injections)
    return [[(voltages[edge.first][k] - voltages[edge.second][k]) / edge.resistance for edge in edges]
            for k in range(len(injections))]


def _cycles(edges: tuple[Edge, ...], offset: int) -> list[dict[int, float]]:
    """Independent closed paths as signed edge indices, from a spanning tree."""
    parent: dict[Node, tuple[Node, int, float] | None] = {}
    links: dict[Node, list[tuple[Node, int, float]]] = {}
    for index, edge in enumerate(edges):
        links.setdefault(edge.first, []).append((edge.second, index, 1.0))
        links.setdefault(edge.second, []).append((edge.first, index, -1.0))
    tree = set()
    for root in links:
        if root in parent:
            continue
        parent[root], todo = None, [root]
        while todo:
            node = todo.pop()
            for other, index, sign in links[node]:
                if other not in parent:
                    parent[other] = (node, index, sign)
                    tree.add(index)
                    todo.append(other)
    cycles = []
    for index, edge in enumerate(edges):
        if index not in tree:
            cycle = {index: 1.0}
            for node, direction in ((edge.first, 1.0), (edge.second, -1.0)):
                while parent[node] is not None:
                    node, step, sign = parent[node]
                    cycle[step] = cycle.get(step, 0.0) + direction * sign
            cycles.append({offset + step: sign for step, sign in cycle.items() if sign})
    return cycles


def _least_energy(partial: Matrix, currents: Matrix, cycles: Matrix) -> Matrix:
    """Shift current between parallel paths until the stored magnetic energy is smallest."""
    if not cycles:
        return currents
    linked = [[sum(row[j] * cycle[j] for j in range(len(cycle))) for row in partial] for cycle in cycles]
    system = [[sum(a * b for a, b in zip(one, cycle)) for cycle in cycles] for one in linked]
    drive = [[-sum(a * b for a, b in zip(one, current)) for one in linked] for current in currents]
    shifts = solve(system, drive)
    return [[value + sum(amount * cycle[j] for amount, cycle in zip(shift, cycles))
             for j, value in enumerate(current)] for current, shift in zip(currents, shifts)]


def loop_ratios(numerator: Matrix, denominator: Matrix) -> list[float]:
    """Ratio of every loop between two port matrices."""
    return [numerator[k][k] / denominator[k][k] for k in range(len(numerator))]
