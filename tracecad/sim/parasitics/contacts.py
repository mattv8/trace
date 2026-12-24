"""Networks of a net whose copper touches in more places than its track ends.

A bend that grazes a pad, a ring over a passing track or two tracks that run into each other may carry current or not,
depending on how much copper they share. A further contact can only lower resistance and inductance (Rayleigh), so two
networks enclose the truth: the longest uses contacts that are certain or without which the net would fall apart, the
shortest makes all of them ideal. Centre lines count up to half a square of copper too much at every turn or contact.
"""

import math
from collections.abc import Callable, Hashable, Iterable, Iterator
from dataclasses import dataclass, replace
from itertools import combinations, pairwise

from shapely.geometry import Point as Location
from shapely.ops import nearest_points

from .kicad import Point
from .layout import Layout, Pad, Track, Via
from .network import (
    MAX_EDGES,
    Edge,
    Land,
    Network,
    Node,
    join,
    lands_of,
    nodes_of,
    plated_holes,
    split_at_junctions,
    unclear_tracks,
    unclear_vias,
)

Spot = tuple[Point, str]  # A position on a copper layer.
Named = tuple[list[Edge], Callable[[Node], Node]]

_GRID_DIGITS = 6  # KiCad stores whole nanometres.
_SAME_PLACE = 2e-6


@dataclass(frozen=True)
class Contact:
    """Copper that overlaps around two spots. It is certain where the middle of one shape lies within the other.

    Between two tracks, `width` is that of the narrower one, whose copper bridges the gap.
    """

    gap: float
    first: Spot
    second: Spot
    certain: bool = False
    width: float | None = None


def networks(layout: Layout, net: str) -> tuple[Network, Network]:
    """The net with the longest and with the shortest paths that its touching copper allows."""
    pads = layout.distinct_pads(net)
    result = []
    for edges, name in _bounds(layout, net, list(pads.values())):
        if len(edges) > MAX_EDGES or not edges:
            raise ValueError("route size unsupported")
        nodes = {pin: name((pad.center, pad.layers[0])) for pin, pad in pads.items()}
        used = {node for edge in edges for node in (edge.first, edge.second)}
        for pin, node in nodes.items():
            if node not in used and len(set(nodes.values())) > 1:
                raise ValueError(f"unrouted pad {pin}")
        result.append(Network(tuple(edges), nodes))
    longest, shortest = result
    return longest, shortest


def loose_networks(layout: Layout, net: str) -> list[Named]:
    """The same for whatever simple copper a net has, for finding one path where more copper only helps."""
    return _bounds(layout, net, layout.simple_pads(net))


def _bounds(layout: Layout, net: str, pads: list[Pad]) -> list[Named]:
    """Edges of the longest and of the shortest network, each with the names that joined nodes have taken."""
    vias, tracks, lands = layout.vias(net), layout.tracks(net), lands_of(pads)
    pieces, grazed = split_at_junctions(tracks, lands)
    pieces = _widest(pieces)
    contacts = [*_beside_pads(grazed), *_between_tracks(pieces, nodes_of(pieces, lands)), *_beside_rings(vias, pieces),
                *_stacked(pads, vias)]
    pieces = _widest(_cut(pieces, {spot for contact in contacts for spot in (contact.first, contact.second)}))
    nodes, rings = nodes_of(pieces, lands), plated_holes(vias, pads)
    edges, places = join(pieces, nodes, rings, layout.stack), {(land.center, land.layer) for land in lands}

    def joint(contact: Contact) -> tuple[Node, Node]:
        return nodes.get(contact.first, contact.first), nodes.get(contact.second, contact.second)

    # Two tracks find the same contact from either side.
    distinct = {frozenset(joint(contact)): contact for contact in contacts}
    contacts = [contact for ends, contact in distinct.items() if len(ends) == 2]
    needed = _needed(edges, contacts, joint)
    bridges = [Track(contact.first[0], contact.second[0], contact.first[1], contact.width)
               for contact in needed if contact.width]
    ideal = [joint(contact) for contact in needed if not contact.width]
    # Copper that bridges a gap between tracks is part of the longest path.
    return [_merge(join([*pieces, *bridges], nodes, rings, layout.stack), ideal, places),
            _merge(edges, [joint(contact) for contact in contacts], places)]


def _beside_pads(grazed: Iterable[tuple[Track, Land]]) -> Iterator[Contact]:
    for track, land in grazed:
        point, _ = nearest_points(track.line, land.shape)
        gap = land.shape.distance(track.line)
        yield Contact(gap, _spot(track, _on_grid(point)), (land.center, land.layer), certain=gap == 0)


def _between_tracks(pieces: list[Track], nodes: dict) -> Iterator[Contact]:
    """Tracks that cross, or that run into each other."""
    for _, one, two in unclear_tracks(pieces, nodes):
        if one.line.crosses(two.line):
            crossing = _on_grid(one.line.intersection(two.line)), one.layer
            yield Contact(0.0, crossing, crossing, certain=True)
            continue
        for track, other in ((one, two), (two, one)):
            for end in (track.start, track.end):
                beside = _projection(other, end)
                gap = math.dist(end, beside)
                if end not in (other.start, other.end) and gap <= (one.width + two.width) / 2:
                    yield Contact(gap, (end, track.layer), _spot(other, beside), certain=gap <= other.width / 2,
                                  width=min(one.width, two.width))


def _beside_rings(vias: list[Via], pieces: list[Track]) -> Iterator[Contact]:
    for _, via, other in unclear_vias(vias, pieces):
        if isinstance(other, Via):
            gap, shared = math.dist(via.at, other.at), set(via.layers) & set(other.layers)
            yield from (Contact(gap, (via.at, layer), (other.at, layer), certain=gap <= max(via.size, other.size) / 2)
                        for layer in sorted(shared))
            continue
        beside = _projection(other, via.at)
        gap, ring = math.dist(via.at, beside), (via.at, other.layer)
        yield Contact(gap, ring if gap < _SAME_PLACE else _spot(other, beside), ring,
                      certain=gap <= max(via.size, other.width) / 2)


def _stacked(pads: list[Pad], vias: list[Via]) -> Iterator[Contact]:
    """Rings and pads that lie on a pad."""
    for pad in pads:
        for via in vias:
            gap = pad.shape.distance(Location(via.at))
            if gap <= via.size / 2:
                yield from (Contact(gap, (via.at, layer), (pad.center, layer), certain=gap == 0)
                            for layer in pad.layers if layer in via.layers)
    for one, two in combinations(pads, 2):
        if one.shape.intersects(two.shape):
            within = one.shape.covers(Location(two.center)) or two.shape.covers(Location(one.center))
            yield from (Contact(0.0, (one.center, layer), (two.center, layer), certain=within)
                        for layer in one.layers if layer in two.layers)


def _projection(track: Track, point: Point) -> Point:
    return _on_grid(track.line.interpolate(track.line.project(Location(point))))


def _on_grid(place: Location) -> Point:
    return round(place.x, _GRID_DIGITS), round(place.y, _GRID_DIGITS)


def _spot(track: Track, point: Point) -> Spot:
    """A position on a track, moved to the track's end when that lies within half its width."""
    end = min((track.start, track.end), key=lambda place: math.dist(place, point))
    return (end if math.dist(end, point) <= track.width / 2 else point), track.layer


def _cut(pieces: list[Track], spots: set[Node]) -> list[Track]:
    result = []
    for piece in pieces:
        inner = [point for point, layer in spots if layer == piece.layer and point not in (piece.start, piece.end)
                 and piece.line.distance(Location(point)) < _SAME_PLACE]
        ordered = sorted({piece.start, piece.end, *inner}, key=lambda point: math.dist(piece.start, point))
        result.extend(Track(left, right, piece.layer, piece.width) for left, right in pairwise(ordered))
    return result


def _widest(pieces: list[Track]) -> list[Track]:
    """One track between any two positions: copper drawn twice counts once."""
    kept: dict[tuple[str, frozenset[Point]], Track] = {}
    for piece in pieces:
        place = piece.layer, frozenset((piece.start, piece.end))
        if place not in kept or kept[place].width < piece.width:
            kept[place] = piece
    return list(kept.values())


class _Groups:
    """Nodes that belong together."""

    def __init__(self):
        self._names: dict[Hashable, Hashable] = {}

    def find(self, node: Node) -> Node:
        while (name := self._names.get(node, node)) != node:
            node = name
        return node

    def unite(self, node: Node, other: Node) -> bool:
        """Put both in one group, named after the other. Tells whether they were apart."""
        first, second = self.find(node), self.find(other)
        self._names[first] = second
        return first != second


def _needed(edges: list[Edge], contacts: list[Contact],
            joint: Callable[[Contact], tuple[Node, Node]]) -> list[Contact]:
    """Certain contacts, and the closest others without which the net would fall apart."""
    connected = _Groups()
    for edge in edges:
        connected.unite(edge.first, edge.second)
    ordered = sorted(contacts, key=lambda contact: (not contact.certain, contact.gap))
    # Unite first: a certain contact counts even when it connects nothing new.
    return [contact for contact in ordered if connected.unite(*joint(contact)) or contact.certain]


def _merge(edges: list[Edge], joints: list[tuple[Node, Node]], places: set[Node]) -> Named:
    """The edges with these nodes joined. A pad gives its group of nodes their name and place."""
    groups = _Groups()
    for joint in joints:
        first, second = map(groups.find, joint)
        groups.unite(*((second, first) if first in places else (first, second)))
    merged: dict[Hashable, Edge] = {}
    for edge in edges:
        first, second = groups.find(edge.first), groups.find(edge.second)
        if first == second:
            continue
        if not isinstance(edge.piece, Track):
            merged[edge] = Edge(first, second, edge.piece, edge.resistance)
            continue
        # Tracks side by side between the same two nodes act as one of their combined width.
        known = merged.get(ends := frozenset((first, second)))
        track, resistance = edge.piece, edge.resistance
        if known:
            track = replace(track, width=track.width + known.piece.width)
            resistance = 1 / (1 / resistance + 1 / known.resistance)
        merged[ends] = Edge(first, second, track, resistance)
    return list(merged.values()), groups.find
