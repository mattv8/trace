"""Connect the routed copper of one net into resistive edges between pads, junctions and layers.

Pad contacts are ideal, track cross-sections rectangular, and via barrels annular.
"""

import math
from collections.abc import Hashable, Iterable, Iterator
from dataclasses import dataclass
from itertools import chain, combinations, pairwise

import shapely
from shapely.geometry import Point as Location
from shapely.geometry.base import BaseGeometry

from .kicad import Point
from .layout import Layout, Pad, Pin, Track, Via
from .linear import solve
from .stack import Stackup

MAX_EDGES = 300

Node = Hashable


@dataclass(frozen=True)
class Barrel:
    """Plated hole between two neighbouring copper layers, with the diameter of its rings."""

    at: Point
    upper: str
    lower: str
    drill: float
    size: float


@dataclass(frozen=True)
class Edge:
    first: Node
    second: Node
    piece: Track | Barrel
    resistance: float


@dataclass(frozen=True)
class Network:
    """Edges of one net. A pad's node is its centre on its first copper layer."""

    edges: tuple[Edge, ...]
    pads: dict[Pin, Node]


@dataclass(frozen=True)
class Land:
    """A pad's copper on one layer."""

    center: Point
    layer: str
    shape: BaseGeometry


def connect(layout: Layout, net: str, pads: dict[Pin, Pad]) -> Network:
    """Connect a net whose every contact has one unambiguous current path, or refuse it."""
    tracks = layout.tracks(net)
    if len(tracks) > MAX_EDGES:
        raise ValueError("route size unsupported")
    lands = lands_of(pads.values())
    if any(a.layer == b.layer and a.shape.intersects(b.shape) for a, b in combinations(lands, 2)):
        raise ValueError("overlapping pads")
    pieces, grazed = split_at_junctions(tracks, lands)
    if grazed:
        raise ValueError("ambiguous pad contact")
    vias = layout.vias(net)
    nodes = nodes_of(pieces, lands)
    edges = join(pieces, nodes, plated_holes(vias, pads.values()), layout.stack)
    if len(edges) > MAX_EDGES or not edges:
        raise ValueError("route size unsupported")
    for reason, _, _ in chain(unclear_tracks(pieces, nodes), unclear_vias(vias, pieces)):
        raise ValueError(reason)
    used = {node for edge in edges for node in (edge.first, edge.second)}
    for pin, pad in pads.items():
        if (pad.center, pad.layers[0]) not in used:
            raise ValueError(f"unrouted pad {pin}")
        if any(layer in via.layers and pad.shape.distance(Location(via.at)) <= via.size / 2
               for via in vias for layer in pad.layers):
            raise ValueError("pad and via contact is unsupported")
    return Network(tuple(edges), {pin: (pad.center, pad.layers[0]) for pin, pad in pads.items()})


def potentials(edges: Iterable[Edge], reference: Node, injections: list[Node]) -> dict[Node, list[float]]:
    """Node voltages in V for one ampere entering at each injection in turn and leaving at the reference."""
    edges = list(edges)
    adjacency: dict[Node, list[Node]] = {}
    for edge in edges:
        adjacency.setdefault(edge.first, []).append(edge.second)
        adjacency.setdefault(edge.second, []).append(edge.first)
    reached, todo = set(), [reference]
    while todo:
        node = todo.pop()
        if node not in reached:
            reached.add(node)
            todo.extend(adjacency.get(node, ()))
    if reached != set(adjacency) or not reached.issuperset(injections):
        raise ValueError("disconnected route or detached branch")
    nodes = sorted(reached - {reference}, key=_order)
    index = {node: i for i, node in enumerate(nodes)}
    matrix = [[0.] * len(nodes) for _ in nodes]
    columns = [[0.] * len(nodes) for _ in injections]
    for column, node in zip(columns, injections):
        if node != reference:
            column[index[node]] = 1.
    for edge in edges:
        conductance = 1 / edge.resistance
        for x, y in ((edge.first, edge.second), (edge.second, edge.first)):
            if x != reference:
                matrix[index[x]][index[x]] += conductance
                if y != reference:
                    matrix[index[x]][index[y]] -= conductance
    try:
        voltages = solve(matrix, columns)
    except ValueError:
        raise ValueError("singular route") from None
    return {reference: [0.] * len(injections), **{node: [column[i] for column in voltages]
                                                  for node, i in index.items()}}


def _order(node: Node) -> tuple:
    # Copper nodes are (point, layer); a plane is a single named node.
    return (0, node) if isinstance(node, tuple) else (1, node)


def lands_of(pads: Iterable[Pad]) -> list[Land]:
    return [Land(pad.center, layer, pad.shape) for pad in pads for layer in pad.layers]


def nodes_of(tracks: list[Track], lands: list[Land]) -> dict:
    """Track ends inside a pad merge into that pad."""
    return {(point, track.layer): next(((land.center, land.layer) for land in lands if land.layer == track.layer
                                        and land.shape.covers(Location(point))), (point, track.layer))
            for track in tracks for point in (track.start, track.end)}


def plated_holes(vias: Iterable[Via], pads: Iterable[Pad]) -> list[Via]:
    """Vias and the plated holes of pads, which conduct alike."""
    return [*vias, *(Via(pad.center, 2 * pad.shape.exterior.distance(Location(pad.center)), pad.drill, pad.layers)
                     for pad in pads if pad.drill)]


def join(tracks: list[Track], nodes: dict, holes: list[Via], stack: Stackup) -> list[Edge]:
    edges = []
    for track in tracks:
        first, second = nodes[track.start, track.layer], nodes[track.end, track.layer]
        if first != second:
            area = track.width * stack.layers[track.layer][1]
            edges.append(Edge(first, second, track, stack.resistivity_ohm_m * track.length * 1000 / area))
    for hole in holes:
        area = math.pi * ((hole.drill / 2 + stack.via_plating_mm) ** 2 - (hole.drill / 2) ** 2)
        for upper, lower in pairwise(hole.layers):
            depth = stack.layers[lower][0] - stack.layers[upper][0]
            edges.append(Edge((hole.at, upper), (hole.at, lower),
                              Barrel(hole.at, upper, lower, hole.drill, hole.size),
                              stack.resistivity_ohm_m * depth * 1000 / area))
    return edges


class _TrackIndex:
    def __init__(self, tracks: list[Track]):
        layers: dict[str, list[int]] = {}
        for index, track in enumerate(tracks):
            layers.setdefault(track.layer, []).append(index)
        self.layers = {
            layer: (indices, shapely.STRtree([tracks[i].line for i in indices]),
                    max(tracks[i].width for i in indices))
            for layer, indices in layers.items()
        }

    def nearby(self, track: Track, reach: float) -> list[int]:
        indices, tree, _ = self.layers[track.layer]
        x1, y1, x2, y2 = track.line.bounds
        reach = max(0.0, reach) + 1e-9
        bounds = shapely.box(math.nextafter(x1 - reach, -math.inf), math.nextafter(y1 - reach, -math.inf),
                             math.nextafter(x2 + reach, math.inf), math.nextafter(y2 + reach, math.inf))
        return sorted(indices[int(hit)] for hit in tree.query(bounds))


def _track_index(tracks: Iterable[Track], touching: float) -> _TrackIndex | None:
    if not isinstance(tracks, list) or not math.isfinite(touching):
        return None
    if any(track.start == track.end or not all(math.isfinite(value) for value in (*track.start, *track.end, track.width))
           for track in tracks):
        return None
    return _TrackIndex(tracks)


def split_at_junctions(tracks: Iterable[Track], lands: list[Land],
                       touching: float = 0.0) -> tuple[list[Track], list[tuple[Track, Land]]]:
    """Cut tracks where they pass a pad or meet another track's end. Also list pads that a track only grazes, up to a gap of
    `touching` mm."""
    result, grazed = [], []
    index = _track_index(tracks, touching)
    for track in tracks:
        a, b, layer, width = track.start, track.end, track.layer, track.width
        junctions = {a, b}
        line = track.line
        for land in lands:
            if land.layer != layer or land.shape.distance(line) > width / 2 + touching:
                continue
            if land.shape.covers(Location(a)) or land.shape.covers(Location(b)):
                continue
            position = line.interpolate(line.project(Location(land.center)))
            if land.shape.contains(position):
                junctions.add((position.x, position.y))
            elif not _reached_by_branch(track, land, tracks):
                grazed.append((track, land))
        candidates = (tracks[i] for i in index.nearby(track, 1e-9)) if index else tracks
        for other in candidates:
            if other.layer == layer:
                junctions.update(point for point in (other.start, other.end)
                                 if point not in (a, b) and _distance(point, a, b) <= 1e-9)
        ordered = sorted(junctions, key=lambda point: math.dist(a, point))
        result.extend(Track(left, right, layer, width) for left, right in pairwise(ordered))
    return result, grazed


def _reached_by_branch(track: Track, land: Land, tracks: Iterable[Track]) -> bool:
    """A branch to the pad can begin at a bend already touching it. Its full centre line counts."""
    return any(other.layer == track.layer and near in (track.start, track.end)
               and land.shape.distance(Location(near)) <= track.width / 2
               and math.dist(near, far) <= track.width + math.dist(near, land.center)
               and land.shape.contains(Location(far))
               for other in tracks for near, far in ((other.start, other.end), (other.end, other.start)))


def unclear_tracks(tracks: list[Track], nodes: dict, touching: float = 0.0) -> Iterator[tuple[str, Track, Track]]:
    """Pairs of tracks whose copper touches away from a common end, with the reason to refuse them."""
    links = {(track.layer, frozenset((track.start, track.end))) for track in tracks}
    tracks = list(tracks)
    index = _track_index(tracks, touching)
    pairs = (
        ((one, tracks[j]) for i, one in enumerate(tracks)
         for j in index.nearby(one, (one.width + index.layers[one.layer][2]) / 2 + touching) if j > i)
        if index else combinations(tracks, 2)
    )
    for one, two in pairs:
        if one.layer != two.layer:
            continue
        a, b, c, d = one.start, one.end, two.start, two.end
        gap = (one.width + two.width) / 2 + touching
        common = {a, b} & {c, d}
        if common:
            point = next(iter(common))
            x, y = (b if a == point else a), (d if c == point else c)
            if len(common) != 1 or (_cross(point, x, y) == 0 and
                                    (x[0] - point[0]) * (y[0] - point[0]) +
                                    (x[1] - point[1]) * (y[1] - point[1]) > 0):
                yield "overlapping segments", one, two
        elif _overlap(a, b, c, d, gap) and not _local_bend(a, b, c, d, one.layer, gap, nodes, links):
            yield "ambiguous segment intersection", one, two


def unclear_vias(vias: list[Via], tracks: list[Track], touching: float = 0.0) -> Iterator[tuple[str, Via, Track | Via]]:
    """Rings that touch a track or each other away from the ends of tracks."""
    links = {(track.layer, frozenset((track.start, track.end))) for track in tracks}
    for via in vias:
        for track in tracks:
            reach = via.size / 2 + track.width / 2 + touching
            a, b = track.start, track.end
            if track.layer in via.layers and via.at not in (a, b) and _distance(via.at, a, b) <= reach:
                if any((track.layer, frozenset((via.at, endpoint))) in links and math.dist(via.at, endpoint) <= reach
                       and math.dist(via.at, far) > reach for endpoint, far in ((a, b), (b, a))):
                    continue
                yield "ambiguous via contact", via, track
    for one, two in combinations(vias, 2):
        if set(one.layers) & set(two.layers) and math.dist(one.at, two.at) <= (one.size + two.size) / 2 + touching:
            yield "overlapping vias", one, two


def _distance(point: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0., min(1., ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.hypot(point[0] - a[0] - t * dx, point[1] - a[1] - t * dy)


def _cross(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _local_bend(a, b, c, d, layer, gap, nodes, links) -> bool:
    """Adjacent bends can overlap at a short jog, but cannot fold back along a track."""
    for near, far in ((a, b), (b, a)):
        for other, end in ((c, d), (d, c)):
            if math.dist(near, other) > gap:
                continue
            joined = nodes[near, layer] == nodes[other, layer] or (layer, frozenset((near, other))) in links
            if joined and (far[0] - near[0]) * (end[0] - other[0]) + (far[1] - near[1]) * (end[1] - other[1]) <= 0:
                if nodes[near, layer] == nodes[other, layer]:
                    return True
                return _distance(far, c, d) > gap and _distance(end, a, b) > gap
    return False


def _overlap(a: Point, b: Point, c: Point, d: Point, gap: float) -> bool:
    ab = (_cross(a, b, c), _cross(a, b, d))
    cd = (_cross(c, d, a), _cross(c, d, b))
    if (ab[0] * ab[1] <= 0 and cd[0] * cd[1] <= 0
            and min(max(a[0], b[0]), max(c[0], d[0])) >= max(min(a[0], b[0]), min(c[0], d[0]))
            and min(max(a[1], b[1]), max(c[1], d[1])) >= max(min(a[1], b[1]), min(c[1], d[1]))):
        return True
    return min(_distance(a, c, d), _distance(b, c, d),
               _distance(c, a, b), _distance(d, a, b)) <= gap
