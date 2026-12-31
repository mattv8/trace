"""Read the physical copper used by routed-path analysis, and search it for supply paths."""

import copy
import heapq
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Literal

import sexpdata
import shapely
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points

from tracecad.sim.parasitics import kicad
from tracecad.sim.parasitics.pours import _filled
from tracecad.sim.parity import _children, _net_table, _pad_net, _reference

Xy = tuple[float, float]
Node = tuple
_EPS_MM = 1e-9
_TOL_MM = 1e-6
_MAX_TRACK_PAIRS = 50_000


@dataclass
class PadContact:
    ref: str
    pin: str
    net: str
    center: tuple[float, float]
    layers: tuple[str, ...]
    polygon: BaseGeometry
    is_through_hole: bool


@dataclass
class TrackSegment:
    start: tuple[float, float]
    end: tuple[float, float]
    layer: str
    width_mm: float


@dataclass
class ViaBarrel:
    at: tuple[float, float]
    layers: tuple[str, ...]
    diameter_mm: float
    drill_mm: float


@dataclass
class BoardCopper:
    stack_layers: tuple[str, ...]
    pads: dict[tuple[str, str], list[PadContact]]
    tracks: dict[str, list[TrackSegment]]
    vias: dict[str, list[ViaBarrel]]
    fills: dict[tuple[str, str], list[BaseGeometry]]
    unfilled_zone_layers: set[tuple[str, str]]
    unsupported_nets: set[str] = field(default_factory=set)
    unsupported_pads: frozenset[tuple[str, str]] = frozenset()


@dataclass
class PathOutcome:
    status: Literal["pass", "fail", "unknown"]
    reason: str | None
    length_mm: float | None
    via_count: int | None
    layer_changes: int | None
    layers: tuple[str, ...]
    geometry: dict | None


@dataclass
class AccessOutcome:
    status: Literal["found", "unknown"]
    reason: str | None
    polygon_index: int | None
    length_mm: float | None
    via_count: int | None
    layer_changes: int | None
    layers: tuple[str, ...]
    geometry: dict | None
    contact_point: tuple[float, float] | None = None


@dataclass
class AllAccessResult:
    """Cheapest access per reachable polygon. ``exhausted`` means a search ran out of budget.

    An empty ``accesses`` with ``exhausted`` False is proof that nothing is reachable.
    """

    accesses: dict[int, AccessOutcome]
    exhausted: bool = False
    reason: str | None = None


@dataclass(frozen=True)
class Edge:
    """A traversal between nodes. Track pieces carry a width; hub and pad links do not."""

    target: Node
    length_mm: float
    via_inc: int
    layer: str
    width_mm: float | None = None
    kind: str | None = None


@dataclass
class NetGraph:
    """Copper of one net. Planar nodes are (layer, x, y); pads are ("pad", ref, pin, index); vias are ("via", index)."""

    net: str
    adjacency: dict[Node, list[Edge]]
    vias: list[ViaBarrel]
    pads: dict[Node, PadContact]
    pad_nodes: dict[tuple[str, str], list[Node]]
    polygon_contacts: dict[Node, set[int]]
    budget_exceeded: bool = False
    _prepared: "_Builder | None" = None
    # Set by with_polygon_contacts: the layer and the exact polygon list it was built from.
    polygon_layer: str | None = None
    polygon_source: Sequence[BaseGeometry] | None = None
    # Exact copper landing on a polygon, keyed by (node, polygon index). Unrounded, so it
    # stays inside its fill even when the node itself is rounded to 4 dp.
    polygon_landing: dict[tuple[Node, int], Xy] = field(default_factory=dict)


@dataclass(frozen=True)
class _Label:
    node: Node
    last_layer: str | None
    length_mm: float
    via_count: int
    layer_changes: int
    parent: int | None
    edge: Edge | None


@dataclass
class _Search:
    labels: list[_Label]
    arrivals: list[int]
    exceeded: bool


def read_board_copper(board_text: str) -> BoardCopper:
    """Read saved copper without substituting zone outlines for fills."""
    root = sexpdata.loads(board_text)
    rows = kicad.only(root, "layers")[1:]
    # KiCad 10 writes the layer table in stack order; the numeric IDs are not physical order.
    layers = tuple(
        str(row[1]) for row in rows if len(row) > 1 and str(row[1]).endswith(".Cu")
    )
    if not layers:
        raise ValueError("board has no copper layers")
    nets = _net_table(root)
    copper = BoardCopper(layers, {}, {}, {}, {}, set())
    footprints = _children(root, "footprint")
    items = [
        item
        for kind in ("segment", "via", "zone", "arc")
        for item in _children(root, kind)
    ]
    items += [
        item
        for footprint in footprints
        for kind in ("pad", "zone")
        for item in _children(footprint, kind)
    ]
    routed_nets = nets or {
        net[-1]: net[-1]
        for item in items
        for net in _children(item, "net")
        if isinstance(net[-1], str) and net[-1]
    }
    for arc in _children(root, "arc"):
        copper.unsupported_nets.add(kicad.routed_net(arc, routed_nets))
    unsupported_pads: set[tuple[str, str]] = set()
    for footprint in footprints:
        ref = _reference(footprint)
        if ref is None:
            continue
        for pad in _children(footprint, "pad"):
            net = _pad_net(pad, nets)
            pin = str(pad[1]) if len(pad) > 1 else ""
            try:
                if len(pad) < 4 or str(pad[2]) not in {"smd", "connect", "thru_hole"}:
                    raise ValueError("unsupported pad type")
                if str(pad[3]) not in kicad.PAD_SHAPES or kicad.varies_by_layer(pad):
                    raise ValueError("unsupported pad")
                center = kicad.pad_center(footprint, pad)
                contact = PadContact(
                    ref,
                    pin,
                    net,
                    center,
                    tuple(kicad.copper_layers(pad, list(layers))),
                    kicad.pad_shape(pad, center),
                    str(pad[2]) == "thru_hole",
                )
            except (ValueError, IndexError, TypeError):
                if net:
                    copper.unsupported_nets.add(net)
                unsupported_pads.add((ref, pin))
                continue
            copper.pads.setdefault((ref, pin), []).append(contact)
    copper.unsupported_pads = frozenset(unsupported_pads)
    for item in _children(root, "segment"):
        net = kicad.routed_net(item, routed_nets)
        track = TrackSegment(
            kicad.coordinate(item, "start"),
            kicad.coordinate(item, "end"),
            kicad.layer(item),
            float(kicad.only(item, "width")[1]),
        )
        copper.tracks.setdefault(net, []).append(track)
    for item in _children(root, "via"):
        net = kicad.routed_net(item, routed_nets)
        ends = [layers.index(str(end)) for end in kicad.only(item, "layers")[1:]]
        if len(ends) != 2:
            raise ValueError("invalid via layers")
        low, high = sorted(ends)
        via = ViaBarrel(
            kicad.coordinate(item, "at"),
            layers[low : high + 1],
            float(kicad.only(item, "size")[1]),
            float(kicad.only(item, "drill")[1]),
        )
        copper.vias.setdefault(net, []).append(via)
    for container in [root, *footprints]:
        for zone in _children(container, "zone"):
            net = kicad.zone_net(zone, routed_nets)
            if not net:
                continue
            zone_layers = kicad.copper_layers(zone, list(layers))
            try:
                filled = _filled(net, zone, kicad.zone_outline(zone))
            except ValueError:
                copper.unfilled_zone_layers.update(
                    (net, layer) for layer in zone_layers
                )
                continue
            for layer in zone_layers:
                if layer not in filled:
                    copper.unfilled_zone_layers.add((net, layer))
            for layer, polygons in filled.items():
                copper.fills.setdefault((net, layer), []).extend(polygons)
    return copper


def build_net_graph(copper: BoardCopper, net: str) -> NetGraph:
    """Layer-qualified copper graph of one net, reusable across supply and access queries."""
    prepared = _Builder(copper, net)
    prepared.prepare()
    graph = prepared.fork().finish(None, ())
    graph._prepared = prepared
    return graph


def with_polygon_contacts(
    copper: BoardCopper,
    net: str,
    target_layer: str,
    target_polygons: Sequence[BaseGeometry],
    *,
    graph: NetGraph | None = None,
) -> NetGraph:
    """The net's graph with one layer's fills attached. Build it once per layer.

    Pass the result as ``graph`` with the same ``target_polygons`` list to any access
    query on that layer, and the query reuses it instead of attaching the fills again.
    """
    prepared = _prepared_builder(copper, net, graph)
    layer_graph = prepared.fork().finish(target_layer, target_polygons)
    layer_graph._prepared = prepared
    layer_graph.polygon_layer = target_layer
    layer_graph.polygon_source = target_polygons
    return layer_graph


def find_supply_path(
    copper: BoardCopper,
    from_pad: tuple[str, str],
    to_pad: tuple[str, str],
    *,
    max_length_mm: float,
    max_vias: int,
    max_expansions: int = 50_000,
    graph: NetGraph | None = None,
) -> PathOutcome:
    """Shortest copper path between two pads, judged against a length and via budget.

    An optional ``graph`` must come from ``build_net_graph`` on this same ``copper``
    snapshot and ``net``; a graph from another board answers for that board instead.
    """
    if from_pad in copper.unsupported_pads or to_pad in copper.unsupported_pads:
        return _unknown_path("unsupported_geometry")
    source, target = copper.pads.get(from_pad), copper.pads.get(to_pad)
    if not source or not target:
        return _unknown_path("missing_pad")
    net = source[0].net
    if not net or not target[0].net:
        return _unknown_path("unrouted")
    if net != target[0].net:
        return _unknown_path("net_mismatch")
    if net in copper.unsupported_nets:
        return _unknown_path("unsupported_geometry")
    if graph is None:
        graph = build_net_graph(copper, net)
    if graph.budget_exceeded:
        return _unknown_path("analysis_budget_exceeded")
    search = _search(
        graph,
        graph.pad_nodes.get(from_pad, []),
        set(graph.pad_nodes.get(to_pad, [])),
        max_expansions,
    )
    if search.exceeded:
        return _unknown_path("analysis_budget_exceeded")
    if not search.arrivals:
        return _unknown_path("unrouted")
    fitting = [
        index
        for index in search.arrivals
        if _fits(search.labels[index], max_length_mm, max_vias)
    ]
    chosen = min(
        fitting or search.arrivals, key=lambda index: _cost(search.labels[index])
    )
    path = _path(search.labels, chosen)
    end = path[-1]
    return PathOutcome(
        "pass" if fitting else "fail",
        None,
        end.length_mm,
        end.via_count,
        end.layer_changes,
        _layers(path),
        _geometry(graph, path),
    )


def find_access_to_polygons(
    copper: BoardCopper,
    net: str,
    from_pad: tuple[str, str],
    target_layer: str,
    target_polygons: list[BaseGeometry],
    *,
    max_expansions: int = 50_000,
    graph: NetGraph | None = None,
) -> AccessOutcome:
    """Shortest copper path from a pad to a filled polygon on one layer.

    An optional ``graph`` must come from ``build_net_graph`` on this same ``copper``
    snapshot and ``net``; a graph from another board answers for that board instead.
    """
    blocked = _access_blocker(copper, net, from_pad)
    if blocked is not None:
        return blocked
    direct = _direct_accesses(copper.pads[from_pad], target_layer, target_polygons)
    if direct:
        return next(iter(direct.values()))
    polygon_graph = _polygon_graph(copper, net, graph, target_layer, target_polygons)
    if polygon_graph.budget_exceeded:
        return _unknown_access("analysis_budget_exceeded")
    search = _search(
        polygon_graph,
        polygon_graph.pad_nodes.get(from_pad, []),
        set(polygon_graph.polygon_contacts),
        max_expansions,
    )
    if search.exceeded:
        return _unknown_access("analysis_budget_exceeded")
    if not search.arrivals:
        return _unknown_access("unrouted")
    chosen = min(search.arrivals, key=lambda index: _cost(search.labels[index]))
    end_node = search.labels[chosen].node
    return _access_outcome(
        polygon_graph,
        search.labels,
        chosen,
        min(polygon_graph.polygon_contacts[end_node]),
    )


def find_all_polygon_accesses(
    copper: BoardCopper,
    net: str,
    from_pad: tuple[str, str],
    target_layer: str,
    target_polygons: list[BaseGeometry],
    *,
    graph: NetGraph | None = None,
    max_expansions: int = 50_000,
) -> AllAccessResult:
    """Shortest access from a pad to every reachable polygon, keyed by polygon index.

    A search that runs out of budget keeps the direct pad hits and every polygon it
    had already settled, and sets ``exhausted``. An empty result with ``exhausted`` False
    proves nothing is reachable. An optional ``graph`` must come from ``build_net_graph``
    on this same ``copper`` snapshot and ``net``; a graph from another board answers for
    that board instead.
    """
    blocker = _access_blocker(copper, net, from_pad)
    if blocker is not None:
        return AllAccessResult({}, reason=blocker.reason)
    found = _direct_accesses(copper.pads[from_pad], target_layer, target_polygons)
    polygon_graph = _polygon_graph(copper, net, graph, target_layer, target_polygons)
    if polygon_graph.budget_exceeded:
        return _exhausted(found)
    search = _search(
        polygon_graph,
        polygon_graph.pad_nodes.get(from_pad, []),
        set(polygon_graph.polygon_contacts),
        max_expansions,
        through_targets=True,
    )
    found = _settled_accesses(polygon_graph, search, found)
    if search.exceeded:
        return _exhausted(found)
    if not found:
        return AllAccessResult({}, reason="unrouted")
    return AllAccessResult(found)


def _settled_accesses(
    graph: NetGraph, search: _Search, found: dict[int, AccessOutcome]
) -> dict[int, AccessOutcome]:
    """Add the cheapest settled arrival for each polygon not already found directly."""
    best: dict[int, int] = {}
    for arrival in search.arrivals:
        cost = _cost(search.labels[arrival])
        # One node can touch several disjoint polygons; the arrival serves all of them.
        for index in graph.polygon_contacts[search.labels[arrival].node]:
            if index in found:
                continue
            if index not in best or cost < _cost(search.labels[best[index]]):
                best[index] = arrival
    for index, arrival in best.items():
        found[index] = _access_outcome(graph, search.labels, arrival, index)
    return found


def _exhausted(found: dict[int, AccessOutcome]) -> AllAccessResult:
    """Direct hits are exact even when the search could not finish, so they are kept."""
    reason = None if found else "analysis_budget_exceeded"
    return AllAccessResult(found, exhausted=True, reason=reason)


class _Builder:
    """Splits one net's tracks at every touch point and links them to pads, vias and polygons.

    ``prepare`` does the work that does not depend on polygons, once per net. ``fork``
    copies that state, and ``finish`` adds one polygon layer on the copy, so a prepared
    builder can serve many queries without being mutated.
    """

    def __init__(self, copper: BoardCopper, net: str) -> None:
        self.copper = copper
        self.graph = NetGraph(net, {}, list(copper.vias.get(net, [])), {}, {}, {})
        self.tracks = [
            track for track in copper.tracks.get(net, []) if track.start != track.end
        ]
        self.lines = [LineString([track.start, track.end]) for track in self.tracks]
        self.buffers = [
            line.buffer(track.width_mm / 2)
            for line, track in zip(self.lines, self.tracks)
        ]
        by_layer: dict[str, list[int]] = {}
        for index, track in enumerate(self.tracks):
            by_layer.setdefault(track.layer, []).append(index)
        self.track_indices = {
            layer: (indices, shapely.STRtree([self.lines[index] for index in indices]),
                    max(max(0.0, self.tracks[index].width_mm / 2) for index in indices))
            for layer, indices in by_layer.items()
        }
        self.splits: list[list[Xy]] = [
            [track.start, track.end] for track in self.tracks
        ]
        self.attachments: list[tuple[Node, str, Xy]] = []
        self.bridges: list[tuple[str, Xy, Xy, float]] = []
        self.overlaps: list[tuple[int, int]] = []
        # (layer, node point, polygon index, exact landing on that polygon)
        self.polygon_points: list[tuple[str, Xy, int, Xy]] = []

    def prepare(self) -> None:
        self._join_tracks()
        if self.graph.budget_exceeded:
            return
        self._attach_pads()
        self._attach_vias()
        self._bridge_overlaps()

    def fork(self) -> "_Builder":
        clone = copy.copy(self)
        clone.splits = [list(points) for points in self.splits]
        clone.attachments = list(self.attachments)
        clone.polygon_points = []
        graph = self.graph
        clone.graph = NetGraph(
            graph.net,
            {},
            list(graph.vias),
            dict(graph.pads),
            {node: list(nodes) for node, nodes in graph.pad_nodes.items()},
            {},
            graph.budget_exceeded,
        )
        return clone

    def finish(
        self, polygon_layer: str | None, polygons: Sequence[BaseGeometry]
    ) -> NetGraph:
        if self.graph.budget_exceeded:
            return self.graph
        self._touch_polygons(polygon_layer, polygons)
        self._chain_tracks()
        for layer, start, end, width in self.bridges:
            if _planar(layer, start) != _planar(layer, end):
                _connect(
                    self.graph,
                    _planar(layer, start),
                    _planar(layer, end),
                    math.dist(start, end),
                    layer,
                    width_mm=width,
                    kind="overlap_bridge",
                )
        for other, layer, point in self.attachments:
            _connect(
                self.graph,
                _planar(layer, point),
                other,
                0.0,
                layer,
                via_ab=int(other[0] == "via"),
            )
        for layer, point, index, landing in self.polygon_points:
            node = _planar(layer, point)
            self.graph.polygon_contacts.setdefault(node, set()).add(index)
            self.graph.polygon_landing.setdefault((node, index), landing)
        return self.graph

    def _join_tracks(self) -> None:
        """Same-layer tracks that cross or overlap through their copper become connected.

        Each copper layer has its own index, so tracks on different layers never pair up.
        Pairs are counted as they are found, and the budget stops the scan early.
        """
        by_layer: dict[str, list[int]] = {}
        for index, track in enumerate(self.tracks):
            by_layer.setdefault(track.layer, []).append(index)
        pair_count = 0
        for indices in by_layer.values():
            if len(indices) < 2:
                continue
            tree = shapely.STRtree([self.buffers[index] for index in indices])
            for i in indices:
                for hit in sorted(tree.query(self.buffers[i], predicate="intersects")):
                    j = indices[int(hit)]
                    if j <= i:
                        continue
                    pair_count += 1
                    if pair_count > _MAX_TRACK_PAIRS:
                        self.graph.budget_exceeded = True
                        return
                    self._join_pair(i, j)

    def _join_pair(self, i: int, j: int) -> None:
        common = self.lines[i].intersection(self.lines[j])
        if common.is_empty:
            self.overlaps.append((i, j))
            return
        for point in _points(common):
            self.splits[i].append(point)
            self.splits[j].append(point)

    def _bridge_overlaps(self) -> None:
        """Bridge overlapping parallel tracks at mutually nearest points inside their copper union."""
        for i, j in self.overlaps:
            first, second = self.tracks[i], self.tracks[j]
            overlap = self.buffers[i].intersection(self.buffers[j])
            union = self.buffers[i].union(self.buffers[j]).buffer(_TOL_MM)
            relevant = [*_points(overlap), *self.splits[i], *self.splits[j]]
            seen: set[tuple[Node, Node]] = set()
            for point in relevant:
                for source, target in ((i, j), (j, i)):
                    near_source = _on_line(self.lines[source], point)
                    near_target = _nearest_on(self.lines[target], near_source)
                    back = _nearest_on(self.lines[source], near_target)
                    if math.dist(back, near_source) > _TOL_MM:
                        continue
                    if not union.covers(LineString([near_source, near_target])):
                        continue
                    a, b = (
                        (near_source, near_target)
                        if source == i
                        else (near_target, near_source)
                    )
                    key = (_planar(first.layer, a), _planar(first.layer, b))
                    if key in seen:
                        continue
                    seen.add(key)
                    self.splits[i].append(a)
                    self.splits[j].append(b)
                    self.bridges.append(
                        (first.layer, a, b, min(first.width_mm, second.width_mm))
                    )

    def _attach_pads(self) -> None:
        for (ref, pin), contacts in self.copper.pads.items():
            for index, pad in enumerate(contacts):
                if pad.net != self.graph.net:
                    continue
                node = ("pad", ref, pin, index)
                self.graph.pads[node] = pad
                self.graph.pad_nodes.setdefault((ref, pin), []).append(node)
                for i in self._near_tracks(pad.layers, pad.polygon, 0):
                    track = self.tracks[i]
                    for point in self._contacts(i, pad.polygon):
                        self.splits[i].append(point)
                        self.attachments.append((node, track.layer, point))

    def _attach_vias(self) -> None:
        for index, via in enumerate(self.graph.vias):
            hub = ("via", index)
            center = Point(via.at)
            for layer in via.layers:
                for i in self._near_tracks((layer,), center, via.diameter_mm / 2):
                    track = self.tracks[i]
                    reach = via.diameter_mm / 2 + track.width_mm / 2
                    if track.layer == layer and self.lines[i].distance(center) <= reach:
                        point = _on_line(self.lines[i], via.at)
                        self.splits[i].append(point)
                        self.attachments.append((hub, layer, point))
                # The via's copper disc, not its centre, decides pad contact.
                barrel = center.buffer(via.diameter_mm / 2)
                for node, pad in self.graph.pads.items():
                    if layer in pad.layers and pad.polygon.intersects(barrel):
                        self.attachments.append((hub, layer, via.at))
                        self.attachments.append((node, layer, via.at))

    def _touch_polygons(
        self, layer: str | None, polygons: Sequence[BaseGeometry]
    ) -> None:
        if layer is None:
            return
        for index, polygon in enumerate(polygons):
            for i in self._near_tracks((layer,), polygon, 0):
                for point in self._contacts(i, polygon):
                    # The centreline point stays the node, so routed length is unchanged.
                    # The copper itself lands in the overlap of its width envelope.
                    self.splits[i].append(point)
                    landing = _landing(point, self.buffers[i], polygon)
                    self.polygon_points.append((layer, point, index, landing))
            for node, pad in self.graph.pads.items():
                if layer not in pad.layers or not pad.polygon.intersects(polygon):
                    continue
                landing = _pad_landing(pad, polygon)
                if pad.is_through_hole or landing != pad.center:
                    # Through-hole: reached through the barrel, so the landing is a layer change.
                    # Edge contact: the centre is outside the fill, so land in the overlap.
                    self.attachments.append((node, layer, landing))
                    self.polygon_points.append((layer, landing, index, landing))
                else:
                    self.graph.polygon_contacts.setdefault(node, set()).add(index)
            for hub, via in enumerate(self.graph.vias):
                disc = Point(via.at).buffer(via.diameter_mm / 2)
                if layer not in via.layers or not disc.intersects(polygon):
                    continue
                # The hub stays at the via centre. An off-centre landing in this fill is a
                # second node on the same hub, so each fill keeps its own contact point.
                landing = _landing(via.at, disc, polygon)
                self.attachments.append((("via", hub), layer, via.at))
                if landing != via.at:
                    self.attachments.append((("via", hub), layer, landing))
                self.polygon_points.append((layer, landing, index, landing))

    def _near_tracks(self, layers: Sequence[str], geometry: BaseGeometry, extra: float) -> list[int]:
        if geometry.is_empty:
            return []
        x1, y1, x2, y2 = geometry.bounds
        found = set()
        for layer in layers:
            if layer not in self.track_indices:
                continue
            indices, tree, width = self.track_indices[layer]
            reach = max(0.0, extra + width) + _EPS_MM
            bounds = shapely.box(
                math.nextafter(x1 - reach, -math.inf),
                math.nextafter(y1 - reach, -math.inf),
                math.nextafter(x2 + reach, math.inf),
                math.nextafter(y2 + reach, math.inf),
            )
            found.update(indices[int(hit)] for hit in tree.query(bounds))
        return sorted(found)

    def _contacts(self, i: int, geometry: BaseGeometry) -> list[Xy]:
        """Centreline points where track i's copper meets geometry.

        When only the track's width envelope touches the geometry, the nearest centreline
        point is the contact.
        """
        if not self.buffers[i].intersects(geometry):
            return []
        points = _points(self.lines[i].intersection(geometry))
        return points or [_xy(nearest_points(self.lines[i], geometry)[0])]

    def _chain_tracks(self) -> None:
        for i, track in enumerate(self.tracks):
            line = self.lines[i]
            ordered = sorted(
                (
                    (line.project(Point(point)), _planar(track.layer, point))
                    for point in self.splits[i]
                ),
                key=lambda item: item[0],
            )
            for (start_t, start), (end_t, end) in pairwise(ordered):
                if start != end:
                    _connect(
                        self.graph,
                        start,
                        end,
                        end_t - start_t,
                        track.layer,
                        width_mm=track.width_mm,
                    )


def _prepared_builder(
    copper: BoardCopper, net: str, graph: NetGraph | None
) -> _Builder:
    if graph is not None and graph._prepared is not None:
        return graph._prepared
    prepared = _Builder(copper, net)
    prepared.prepare()
    return prepared


def _polygon_graph(
    copper: BoardCopper,
    net: str,
    graph: NetGraph | None,
    layer: str,
    polygons: Sequence[BaseGeometry],
) -> NetGraph:
    if (
        graph is not None
        and graph.polygon_layer == layer
        and graph.polygon_source is polygons
    ):
        return graph
    return _prepared_builder(copper, net, graph).fork().finish(layer, polygons)


def _connect(
    graph: NetGraph,
    a: Node,
    b: Node,
    length_mm: float,
    layer: str,
    *,
    via_ab: int = 0,
    width_mm: float | None = None,
    kind: str | None = None,
) -> None:
    """Add both directions. Entering a via hub costs one via; leaving costs none."""
    graph.adjacency.setdefault(a, []).append(
        Edge(b, length_mm, via_ab, layer, width_mm, kind)
    )
    graph.adjacency.setdefault(b, []).append(
        Edge(a, length_mm, 0, layer, width_mm, kind)
    )


def _search(
    graph: NetGraph,
    starts: list[Node],
    targets: set[Node],
    max_expansions: int,
    *,
    through_targets: bool = False,
) -> _Search:
    """Pareto Dijkstra over (length, vias), keyed by node and the last planar layer seen.

    Search stops at each target unless ``through_targets`` keeps expanding past it.
    """
    labels = [_Label(node, None, 0.0, 0, 0, None, None) for node in starts]
    queue = [(0.0, 0, 0, index) for index in range(len(labels))]
    heapq.heapify(queue)
    settled: dict[tuple[Node, str | None], list[tuple[float, int]]] = {}
    arrivals: list[int] = []
    expansions = 0
    while queue:
        _, _, _, index = heapq.heappop(queue)
        label = labels[index]
        front = settled.setdefault((label.node, label.last_layer), [])
        if any(
            length <= label.length_mm + _EPS_MM and vias <= label.via_count
            for length, vias in front
        ):
            continue
        front.append((label.length_mm, label.via_count))
        expansions += 1
        if expansions > max_expansions:
            return _Search(labels, arrivals, exceeded=True)
        if label.node in targets:
            arrivals.append(index)
            if not through_targets:
                continue
        for edge in graph.adjacency.get(label.node, []):
            labels.append(_extend(label, index, edge))
            step = labels[-1]
            heapq.heappush(
                queue,
                (step.length_mm, step.via_count, step.layer_changes, len(labels) - 1),
            )
    return _Search(labels, arrivals, exceeded=False)


def _extend(label: _Label, parent: int, edge: Edge) -> _Label:
    layer_changes, last_layer = label.layer_changes, label.last_layer
    if _is_planar(edge.target):
        if last_layer is not None and edge.target[0] != last_layer:
            layer_changes += 1
        last_layer = edge.target[0]
    return _Label(
        edge.target,
        last_layer,
        label.length_mm + edge.length_mm,
        label.via_count + edge.via_inc,
        layer_changes,
        parent,
        edge,
    )


def _fits(label: _Label, max_length_mm: float, max_vias: int) -> bool:
    return label.length_mm <= max_length_mm + _EPS_MM and label.via_count <= max_vias


def _cost(label: _Label) -> tuple[float, int]:
    return label.length_mm, label.via_count


def _path(labels: list[_Label], index: int) -> list[_Label]:
    path: list[_Label] = []
    current: int | None = index
    while current is not None:
        path.append(labels[current])
        current = labels[current].parent
    return path[::-1]


def _layers(path: list[_Label]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(label.node[0] for label in path if _is_planar(label.node))
    )


def _geometry(graph: NetGraph, path: list[_Label]) -> dict:
    segments = []
    for before, after in pairwise(path):
        if after.edge.width_mm is None:
            continue
        segment = {
            "from_mm": list(before.node[1:3]),
            "to_mm": list(after.node[1:3]),
            "layer": after.edge.layer,
            "width_mm": after.edge.width_mm,
        }
        if after.edge.kind is not None:
            segment["kind"] = after.edge.kind
        segments.append(segment)
    vias: dict[Node, dict] = {}
    pads: dict[Node, dict] = {}
    for position, label in enumerate(path):
        node = label.node
        if node[0] == "via":
            barrel = graph.vias[node[1]]
            vias[node] = {
                "at_mm": list(barrel.at),
                "diameter_mm": barrel.diameter_mm,
                "drill_mm": barrel.drill_mm,
            }
        elif len(node) == 4:
            pad = graph.pads[node]
            pads[node] = _pad_entry(pad, _pad_layer(path, position, pad))
    return {
        "segments": segments,
        "vias": list(vias.values()),
        "pads": list(pads.values()),
    }


def _pad_layer(path: list[_Label], position: int, pad: PadContact) -> str:
    if position > 0:
        return path[position].edge.layer
    if len(path) > 1:
        return path[1].edge.layer
    return pad.layers[0]


def _pad_entry(pad: PadContact, layer: str) -> dict:
    return {"ref": pad.ref, "pin": pad.pin, "at_mm": list(pad.center), "layer": layer}


def _access_blocker(
    copper: BoardCopper, net: str, from_pad: tuple[str, str]
) -> AccessOutcome | None:
    if from_pad in copper.unsupported_pads:
        return _unknown_access("unsupported_geometry")
    source = copper.pads.get(from_pad)
    if not source:
        return _unknown_access("missing_pad")
    if not net:
        return _unknown_access("unrouted")
    if any(pad.net != net for pad in source):
        return _unknown_access("net_mismatch")
    if net in copper.unsupported_nets:
        return _unknown_access("unsupported_geometry")
    return None


def _direct_accesses(
    pads: list[PadContact], layer: str, polygons: Sequence[BaseGeometry]
) -> dict[int, AccessOutcome]:
    """Polygons that a pad already sits on, in polygon order."""
    found: dict[int, AccessOutcome] = {}
    for index, polygon in enumerate(polygons):
        for pad in pads:
            if layer in pad.layers and pad.polygon.intersects(polygon):
                found[index] = _direct_outcome(pad, layer, index, polygon)
                break
    return found


def _direct_outcome(
    pad: PadContact, layer: str, index: int, polygon: BaseGeometry
) -> AccessOutcome:
    geometry = {"segments": [], "vias": [], "pads": [_pad_entry(pad, layer)]}
    return AccessOutcome(
        "found",
        None,
        index,
        0.0,
        0,
        0,
        (layer,),
        geometry,
        _pad_landing(pad, polygon),
    )


def _pad_landing(pad: PadContact, polygon: BaseGeometry) -> Xy:
    return _landing(pad.center, pad.polygon, polygon)


def _landing(anchor: Xy, footprint: BaseGeometry, polygon: BaseGeometry) -> Xy:
    """Where copper anchored at ``anchor`` lands on a fill.

    The anchor itself when the fill covers it. Otherwise the overlap point nearest the
    anchor, so a leg that reaches one part of a connected fill lands on that part, not on
    a far overlap on the same copper. The point is not rounded, so a narrow overlap stays
    inside the fill.
    """
    if polygon.covers(Point(anchor)):
        return anchor
    overlap = footprint.intersection(polygon)
    if overlap.is_empty:
        point = nearest_points(footprint, polygon)[1]
    else:
        point = nearest_points(Point(anchor), overlap)[1]
    return float(point.x), float(point.y)


def _access_outcome(
    graph: NetGraph, labels: list[_Label], arrival: int, polygon_index: int
) -> AccessOutcome:
    path = _path(labels, arrival)
    end = path[-1]
    return AccessOutcome(
        "found",
        None,
        polygon_index,
        end.length_mm,
        end.via_count,
        end.layer_changes,
        _layers(path),
        _geometry(graph, path),
        _contact_point(graph, end.node, polygon_index),
    )


def _contact_point(
    graph: NetGraph, node: Node, polygon_index: int
) -> tuple[float, float] | None:
    """Where the path lands on polygon ``polygon_index``: its recorded landing, else a pad centre or planar node."""
    landing = graph.polygon_landing.get((node, polygon_index))
    if landing is not None:
        return landing
    if node[0] == "pad":
        return graph.pads[node].center
    if _is_planar(node):
        return (float(node[1]), float(node[2]))
    return None


def _unknown_path(reason: str) -> PathOutcome:
    return PathOutcome("unknown", reason, None, None, None, (), None)


def _unknown_access(reason: str) -> AccessOutcome:
    return AccessOutcome("unknown", reason, None, None, None, None, (), None)


def _is_planar(node: Node) -> bool:
    return len(node) == 3


def _planar(layer: str, point: Xy) -> Node:
    return (layer, round(point[0], 4), round(point[1], 4))


def _xy(geometry: Point) -> Xy:
    return float(geometry.x), float(geometry.y)


def _points(geometry: BaseGeometry) -> list[Xy]:
    return [(float(x), float(y)) for x, y in shapely.get_coordinates(geometry)]


def _on_line(line: LineString, point: Xy) -> Xy:
    return _xy(line.interpolate(line.project(Point(point))))


def _nearest_on(line: LineString, point: Xy) -> Xy:
    return _xy(nearest_points(line, Point(point))[0])
