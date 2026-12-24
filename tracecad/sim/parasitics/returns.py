"""Where a net's current returns: a filled plane reached through each pad's ground connection, or a routed net."""

import heapq
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import count

from shapely.geometry import LineString, Polygon
from shapely.geometry import Point as Location
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.prepared import prep

from .contacts import loose_networks, networks
from .kicad import Point
from .layout import Layout, Pad, Pin, Shape, Track
from .lines import MU0
from .network import Barrel, Edge, Node
from .sheet import Landing

PLANE = "plane"

End = tuple[Pad, Pad | None]  # A terminal's pad and its return pad.

_REACH = 3.0  # Plane heights beside a track within which its return current matters.
_SAMPLE_MM = 0.25


@dataclass(frozen=True)
class Plane:
    """Filled return copper on one layer. `depth` is the middle of its thickness."""

    net: str
    layer: str
    depth: float
    copper: BaseGeometry


@dataclass(frozen=True)
class ReturnPath:
    """Return copper as network edges, with the node where each terminal's return enters it.

    Over a plane, `landings` tells where each current reaches it, and `trails` the way there from the terminal's pad.
    """

    edges: tuple[Edge, ...]
    nodes: tuple[Node, ...]
    plane: Plane | None = None
    landings: tuple[Landing, ...] = ()
    trails: tuple[tuple[Point, ...], ...] = ()


def return_pads(layout: Layout, return_net: str, terminals: dict[Pin, Point],
                chosen: dict[Pin, Pin]) -> list[Pad | None]:
    """The declared return pad of each terminal, or the nearest one on the same component."""
    result = []
    for terminal, center in terminals.items():
        reference, number = chosen.get(terminal, (terminal[0], None))
        pad = layout.nearest_pad(return_net, reference, center, number)
        if pad is None and terminal in chosen:
            raise ValueError(f"{reference}.{number} is not a {return_net} pad on the board")
        result.append(pad)
    return result


def find_plane(layout: Layout, fills: list[Shape], return_net: str, tracks: list[Track]) -> Plane | None:
    """The connected piece of return plane under these tracks, or None when the return net has no fill."""
    own = [fill for fill in fills if fill.net == return_net]
    if not own:
        return None
    if len(own) > 1:
        raise ValueError(f"{return_net} fills {len(own)} layers; one return plane is supported")
    fill = own[0]
    depth = layout.stack.middle(fill.layer)
    if any(track.layer == fill.layer for track in tracks):
        raise ValueError(f"the route shares {fill.layer} with its return plane")
    for piece in getattr(fill.area, "geoms", [fill.area]):
        if all(Polygon(piece.exterior).covers(track.line) for track in tracks):
            return Plane(return_net, fill.layer, depth, piece)
    gap = next((track for track in tracks if not _filled(fill.area).covers(track.line)), None)
    where = f"ends under the route on {gap.layer} near ({gap.start[0]:g}, {gap.start[1]:g})" if gap else "is split"
    raise ValueError(f"the {return_net} plane on {fill.layer} {where}")


def through_plane(layout: Layout, return_net: str, plane: Plane, ends: list[End]) -> tuple[ReturnPath, ReturnPath]:
    """The shortest copper from each terminal's return pad to the plane, without and with contacts that merely touch.

    Parallel ground copper would only lower the loop. A terminal without a return pad feeds the plane beneath it.
    """
    longest, shortest = (_to_plane([_settle(edge, plane) for edge in edges], name, plane, ends, layout.stack.via_plating_mm)
                         for edges, name in layout.once(loose_networks, return_net))
    return longest, shortest


def _to_plane(edges: list[Edge], name: Callable[[Node], Node], plane: Plane, ends: list[End], plating: float) -> ReturnPath:
    steps: dict[Node, list[tuple[Node, Edge]]] = {}
    for edge in edges:
        if edge.first != edge.second:
            steps.setdefault(edge.first, []).append((edge.second, edge))
            steps.setdefault(edge.second, []).append((edge.first, edge))
    used: dict[int, Edge] = {}
    nodes, landings, trails = [], [], []
    towards = _shortest_paths(steps)
    for terminal, pad in ends:
        step: Node = PLANE
        if pad is not None:
            step = _settled(name((pad.center, pad.layers[0])), plane, 0.0)
            if step not in towards:
                raise ValueError(f"{'.'.join(pad.pin)} has no routed connection to the {plane.net} plane")
        nodes.append(step)
        landing = _pad_landing(pad, plating) if pad else _landing_beneath(terminal, plane)
        trail = [terminal.center, landing.at]
        while step != PLANE:
            trail.append(step[0])
            step, edge = towards[step]
            used[id(edge)] = edge
            if isinstance(edge.piece, Barrel):
                landing = Landing(edge.piece.at, edge.piece.drill / 2 + plating, edge.piece.size / 2)
            elif edge.piece.layer == plane.layer:
                raise ValueError(f"{'.'.join(pad.pin)} reaches the {plane.net} plane over a track in its own layer")
        landings.append(landing)
        trails.append((*trail, landing.at))
    return ReturnPath(tuple(used.values()), tuple(nodes), plane, tuple(landings), tuple(trails))


def _pad_landing(pad: Pad, plating: float) -> Landing:
    half = pad.sides[1] / 2
    return Landing(pad.center, pad.drill / 2 + plating if pad.drill else half, half)


def _landing_beneath(terminal: Pad, plane: Plane) -> Landing:
    """The plane under a pad, or around the hole that keeps it clear of the pad."""
    half = terminal.sides[1] / 2
    radius = max(half, plane.copper.distance(Location(terminal.center)) + half / 2)
    return Landing(terminal.center, radius, radius)


def through_copper(layout: Layout, return_net: str, ends: list[End]) -> tuple[ReturnPath, ReturnPath]:
    """A return net made of tracks only, with its longest and shortest paths. Every terminal needs its own pad on it."""
    for terminal, pad in ends:
        if pad is None:
            raise ValueError(f"{'.'.join(terminal.pin)} needs a declared {return_net} pad: "
                             "the board has no plane for its return")
    longest, shortest = (ReturnPath(network.edges, tuple(network.pads[pad.pin] for _, pad in ends))
                         for network in networks(layout, return_net))
    return longest, shortest


def neighbour_share(track: Track, height: float, inductance: float, neighbours: BaseGeometry) -> float:
    """Largest relative loss of a track's inductance if every same-layer neighbour were a shorted turn."""
    reach = _REACH * height + track.width / 2
    (ax, ay), (bx, by) = track.start, track.end
    dx, dy = (bx - ax) / track.length, (by - ay) / track.length
    nearby = neighbours.intersection(track.line.buffer(reach, cap_style="flat"))
    if nearby.is_empty:
        return 0.0
    prepared = prep(nearby)
    samples = max(1, math.ceil(track.length / _SAMPLE_MM))
    total = 0.0
    for index in range(samples):
        along = (index + 0.5) / samples * track.length
        origin = Location(ax + dx * along, ay + dy * along)
        for side in (-1, 1):
            ray = LineString([origin, (origin.x - side * dy * reach, origin.y + side * dx * reach)])
            if prepared.intersects(ray):
                gap = max(nearby.intersection(ray).distance(origin), 1e-6)
                mutual = MU0 / (4 * math.pi) * math.log1p((2 * height / gap) ** 2)
                # 1.25 covers the redistribution that uniform-current coupling leaves out.
                total += min(1.0, 1.25 * (mutual / inductance) ** 2)
    return min(1.0, total / samples)


def refuse_other_planes(track: Track, plane: Plane, fills: Iterable[Shape], depths: dict[str, float],
                        height: float) -> None:
    """Another net's plane on the track's side of the return plane would carry part of the return current."""
    corridor = track.line.buffer(_REACH * height + track.width / 2)
    above = depths[track.layer] < plane.depth
    for fill in fills:
        same_side = (depths[fill.layer] < plane.depth) == above
        if fill.layer != plane.layer and same_side and fill.area.intersects(corridor):
            raise ValueError(f"the {fill.net} zone on {fill.layer} shares the return of the route on {track.layer}")


def _filled(area: BaseGeometry) -> BaseGeometry:
    return unary_union([Polygon(piece.exterior) for piece in getattr(area, "geoms", [area])])


def _settle(edge: Edge, plane: Plane) -> Edge:
    radius = getattr(edge.piece, "size", 0.0) / 2
    return Edge(_settled(edge.first, plane, radius), _settled(edge.second, plane, radius), edge.piece, edge.resistance)


def _settled(node: Node, plane: Plane, radius: float) -> Node:
    """Return copper that touches the fill belongs to the plane."""
    point, layer = node
    return PLANE if layer == plane.layer and plane.copper.distance(Location(point)) <= radius + 1e-6 else node


def _shortest_paths(steps: dict[Node, list[tuple[Node, Edge]]]) -> dict[Node, tuple[Node, Edge]]:
    """For every node, the next step and edge on its lowest-resistance way to the plane."""
    towards: dict[Node, tuple[Node, Edge]] = {}
    best = {PLANE: 0.0}
    order = count()
    queue = [(0.0, next(order), PLANE)]
    while queue:
        cost, _, node = heapq.heappop(queue)
        if cost > best[node]:
            continue
        for other, edge in steps.get(node, ()):
            total = cost + edge.resistance
            if total < best.get(other, math.inf):
                best[other] = total
                towards[other] = (node, edge)
                heapq.heappush(queue, (total, next(order), other))
    return {PLANE: (PLANE, None), **towards}
