"""Deterministic two- and four-layer routing on a 0.1 mm grid with conservative spacing.

Copper layers are F.Cu, In1.Cu, In2.Cu and B.Cu. Only GND may use In1.Cu, and a
two-layer board uses F.Cu and B.Cu. Spacing includes copper radii, clearance and
a guard band.
"""

import heapq
import itertools
import math
import re
from dataclasses import dataclass

import shapely

from .routing import CLEARANCE, HOLE_CLEARANCE_MM, TRACE_WIDTH, pad_copper

GRID_MM = 0.1
SIGNAL_WIDTH_MM = 0.20
POWER_WIDTH_MM = 0.30
CLEARANCE_MM = 0.20
GUARD_MM = 0.01
EDGE_CLEARANCE_MM = 0.50
MAX_BOARD_MM = 60.0
MAX_PADS = 300
MAX_EXPANSIONS = 2_000_000
VIA_COST = 6  # 0.6 mm in grid steps
INNER_LAYER_COST = 3  # 0.3 mm extra when a via lands on an inner layer
MAX_DISCONNECTED_TREES = 2

LAYERS = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
FRONT, GROUND_PLANE, INNER, BACK = range(4)
ALL_LAYERS = (FRONT, GROUND_PLANE, INNER, BACK)
INNER_LAYERS = frozenset({GROUND_PLANE, INNER})
STEPS = ((1, 0), (-1, 0), (0, 1), (0, -1))

VIA_RADIUS_MM = 0.30
VIA_DRILL_MM = 0.30
EDGE_MARGIN_MM = EDGE_CLEARANCE_MM + POWER_WIDTH_MM / 2
VIA_EDGE_MARGIN_MM = EDGE_CLEARANCE_MM + VIA_RADIUS_MM
POWER_NET = re.compile(r"^(?:GND|VCC|VDD|VBUS|VBAT|VIN|VSYS|V\d|\+|3V3|ACC_|BUCK_(?:SW|3V3)|USB_(?:3V3|5V))", re.IGNORECASE)


@dataclass(frozen=True)
class Stackup:
    """Copper layers a board may use, with the track width and clearance its design rules ask for."""

    layers: tuple[int, ...]
    signal_width: float
    clearance: float

    def track_width(self, net):
        return POWER_WIDTH_MM if _is_power(net) else self.signal_width

    def margin(self, radius):
        """Distance from the centre of copper with this radius to foreign copper."""
        return radius + self.clearance + GUARD_MM

    @property
    def track_via_radius(self):
        return math.ceil((self.margin(VIA_RADIUS_MM) + POWER_WIDTH_MM / 2) / GRID_MM)

    @property
    def via_via_radius(self):
        return round((2 * VIA_RADIUS_MM + self.clearance) / GRID_MM, 6)


TWO_LAYERS = Stackup((FRONT, BACK), TRACE_WIDTH, CLEARANCE)
FOUR_LAYERS = Stackup(ALL_LAYERS, SIGNAL_WIDTH_MM, CLEARANCE_MM)


class _BudgetExceeded(Exception):
    pass


def beyond_limits(pad_count: int, width: float, height: float) -> str | None:
    """Why the automatic router cannot take this board, or None."""
    if width <= MAX_BOARD_MM and height <= MAX_BOARD_MM and pad_count <= MAX_PADS:
        return None
    return (f"The automatic router takes boards up to {MAX_BOARD_MM:g} x {MAX_BOARD_MM:g} mm with {MAX_PADS} pads; "
            f"this one is {str(width).removesuffix('.0')} x {str(height).removesuffix('.0')} mm with {pad_count} pads. "
            "An external router can do it: "
            "pcb_route_export writes a four-layer board for one, and pcb_route_check takes the copper back.")


def route_multilayer(pads, keepouts, width, height, stackup=FOUR_LAYERS):
    """Return (segments, vias, findings) for every net with two or more pads."""
    if reason := beyond_limits(len(pads), width, height):
        return [], [], [_finding("route_limit", reason)]
    router = _Router(pads, keepouts, width, height, stackup)
    nets = {}
    for pad in pads:
        if pad["net"]:
            nets.setdefault(pad["net"], []).append(pad)
    segments, vias, findings = [], [], []
    try:
        for net in sorted(nets, key=lambda name: (not _is_power(name), name)):
            terminals = nets[net]
            if len(terminals) < 2:
                continue
            net_segments, net_vias, unconnected = router.route_net(net, terminals)
            segments.extend(net_segments)
            vias.extend(net_vias)
            if unconnected:
                findings.append(_finding(
                    "route_blocked",
                    f"Net {net}: {unconnected} pad(s) could not be connected on the allowed layers."))
        router.recover(segments, vias)
    except _BudgetExceeded:
        findings.append(_finding("route_budget",
                                 f"Routing stopped after {MAX_EXPANSIONS} search expansions."))
    return segments, vias, findings


def _finding(code, message):
    return {"severity": "error", "code": code, "message": message}


def _is_power(net):
    return POWER_NET.match(net) is not None


def _is_ground(net):
    return net.upper() == "GND"


def _allowed(net, layer):
    return layer != GROUND_PLANE or _is_ground(net)


def _cell(value_mm):
    return round(value_mm / GRID_MM)


def _mm(cell):
    return round(cell * GRID_MM, 4)


def _point_cell(point):
    return _cell(point[0]), _cell(point[1])


def _edge_range(size_mm, margin_mm):
    """Inclusive grid-cell range whose centres keep at least margin_mm from the edge."""
    low = math.ceil(round(margin_mm / GRID_MM, 6))
    high = math.floor(round((size_mm - margin_mm) / GRID_MM, 6))
    return low, high


def _pad_layers(pad):
    # Stencil apertures still exclude drilled vias, but contain no copper.
    if pad.get("stencil_only") or pad_copper(pad) is None:
        return ()
    if pad.get("through") or not pad["net"]:
        return ALL_LAYERS
    return (FRONT,) if pad["front"] else (BACK,)


def _cells_in_bounds(bounds, margin=0):
    x1, y1, x2, y2 = bounds
    return [(i, j)
            for i in range(max(0, math.floor((x1 - margin) / GRID_MM)),
                           math.ceil(min(MAX_BOARD_MM, x2 + margin) / GRID_MM) + 1)
            for j in range(max(0, math.floor((y1 - margin) / GRID_MM)),
                           math.ceil(min(MAX_BOARD_MM, y2 + margin) / GRID_MM) + 1)]


def _cells_within(shape, margin):
    region = shape.buffer(margin) if margin else shape
    cells = _cells_in_bounds(region.bounds)
    if not cells:
        return []
    inside = shapely.intersects_xy(region, [i * GRID_MM for i, _ in cells],
                                   [j * GRID_MM for _, j in cells])
    return [cell for cell, hit in zip(cells, inside) if hit]


def _cells_near_drill(axis, margin):
    cells = _cells_in_bounds(axis.bounds, margin)
    if not cells:
        return []
    points = shapely.points([i * GRID_MM for i, _ in cells], [j * GRID_MM for _, j in cells])
    distances = shapely.distance(axis, points)
    return [cell for cell, distance in zip(cells, distances) if distance <= margin]


def _distance_to(targets, x, y):
    return min(abs(x - target_x) + abs(y - target_y) for target_x, target_y in targets)


def _trace(parent, state):
    path = []
    while state is not None:
        path.append(state)
        state = parent[state]
    return path[::-1]


def _segment(net, start, end, width):
    return (net, (_mm(start[1]), _mm(start[2])), (_mm(end[1]), _mm(end[2])),
            width, LAYERS[start[0]])


def _copper(net, path, width):
    """Merge a grid path into straight segments and list the via positions."""
    segments, vias = [], []
    start, direction = path[0], None
    for prev, cur in itertools.pairwise(path):
        if cur[0] != prev[0]:
            if start != prev:
                segments.append(_segment(net, start, prev, width))
            vias.append((net, _mm(cur[1]), _mm(cur[2])))
            start, direction = cur, None
            continue
        step = (cur[1] - prev[1], cur[2] - prev[2])
        if step != direction:
            if start != prev:
                segments.append(_segment(net, start, prev, width))
            start, direction = prev, step
    if start != path[-1]:
        segments.append(_segment(net, start, path[-1], width))
    return segments, vias


class _Router:
    def __init__(self, pads, keepouts, width, height, stackup=FOUR_LAYERS):
        self.stackup = stackup
        self.x_range = _edge_range(width, EDGE_MARGIN_MM)
        self.y_range = _edge_range(height, EDGE_MARGIN_MM)
        self.via_x_range = _edge_range(width, VIA_EDGE_MARGIN_MM)
        self.via_y_range = _edge_range(height, VIA_EDGE_MARGIN_MM)
        self.halo = [{} for _ in ALL_LAYERS]
        self.power_halo = [{} for _ in ALL_LAYERS]
        self.holes = {}, {}
        self.via_holes = {}
        self.keepout = set()
        self.via_blocked = set()
        self.expansions = 0
        self.deferred = []
        for keepout in keepouts:
            self.keepout.update(_cells_within(keepout, stackup.margin(POWER_WIDTH_MM / 2)))
            self.via_blocked.update(_cells_within(keepout, stackup.margin(VIA_RADIUS_MM)))
        for pad in pads:
            self._add_pad(pad)

    def route_net(self, net, pads):
        """Connect pads into a tree; return (segments, vias, unconnected_count)."""
        width = self.stackup.track_width(net)
        anchors = [self._anchors(net, pad) for pad in pads]
        routable = [index for index, states in enumerate(anchors) if states]
        if not routable:
            return [], [], len(pads)
        tree = set(anchors[routable[0]])
        remaining = routable[1:]
        segments, vias = [], []
        while remaining:
            goals = {state: index for index in remaining for state in anchors[index]}
            found = self._search(net, tree, goals)
            if found is None:
                self.deferred.append((net, anchors, remaining[:]))
                return segments, vias, len(pads) - len(routable) + len(remaining)
            path, index = found
            net_segments, net_vias = _copper(net, path, width)
            segments.extend(net_segments)
            vias.extend(net_vias)
            self._commit(net, path)
            tree.update(path)
            tree.update(anchors[index])
            remaining.remove(index)
        return segments, vias, len(pads) - len(routable)

    def recover(self, segments, vias):
        """Connect remaining pads where possible without disturbing existing routes."""
        for net, anchors, remaining in self.deferred:
            width = self.stackup.track_width(net)
            for _ in range(MAX_DISCONNECTED_TREES):
                if len(remaining) < 2:
                    break
                tree = set(anchors[remaining.pop(0)])
                while remaining:
                    goals = {state: index for index in remaining for state in anchors[index]}
                    found = self._search(net, tree, goals)
                    if found is None:
                        break
                    path, index = found
                    net_segments, net_vias = _copper(net, path, width)
                    segments.extend(net_segments)
                    vias.extend(net_vias)
                    self._commit(net, path)
                    tree.update(path)
                    tree.update(anchors[index])
                    remaining.remove(index)

    def _add_pad(self, pad):
        if hole := pad.get("hole"):
            margin = hole.radius + HOLE_CLEARANCE_MM + GUARD_MM
            owner = pad["net"] if hole.plated and pad["net"] else None
            copper_margins = self.stackup.signal_width / 2, POWER_WIDTH_MM / 2, VIA_RADIUS_MM
            for halo, radius in zip((*self.holes, self.via_holes), copper_margins):
                for cell in _cells_near_drill(hole.axis, margin + radius):
                    halo.setdefault(cell, set()).add(owner)
            self.via_blocked.update(_cells_near_drill(hole.axis, margin + VIA_DRILL_MM / 2))
        copper = pad_copper(pad)
        if copper is None:
            return
        cells = _cells_within(copper, self.stackup.margin(self.stackup.signal_width / 2))
        power_cells = _cells_within(copper, self.stackup.margin(POWER_WIDTH_MM / 2))
        for layer in _pad_layers(pad):
            self._block(layer, cells, pad["net"])
            for cell in power_cells:
                self.power_halo[layer].setdefault(cell, set()).add(pad["net"])
        self.via_blocked.update(_cells_within(copper, self.stackup.margin(VIA_RADIUS_MM)))
        self.via_blocked.add(_point_cell(pad["center"]))

    def _anchors(self, net, pad):
        layers = _pad_layers(pad)
        if not layers:
            return []
        copper = pad_copper(pad)
        center = shapely.Point(pad["center"])
        if not copper.covers(center):
            center = copper.centroid
        radius = min(GRID_MM, center.distance(copper.boundary))
        return [(layer, i, j) for i, j in _cells_within(copper, 0)
                 if center.distance(shapely.Point(_mm(i), _mm(j))) <= radius + 1e-9
                 for layer in layers if self._passable(net, layer, i, j)]

    def _block(self, layer, cells, key):
        halo = self.halo[layer]
        for cell in cells:
            halo.setdefault(cell, set()).add(key)

    def _commit(self, net, path):
        width = self.stackup.track_width(net)
        signal_radius = self.stackup.margin(width / 2 + self.stackup.signal_width / 2) / GRID_MM
        power_radius = self.stackup.margin(width / 2 + POWER_WIDTH_MM / 2) / GRID_MM
        for layer, x, y in path:
            self._block(layer, self._neighbourhood(x, y, signal_radius), net)
            for cell in self._neighbourhood(x, y, power_radius):
                self.power_halo[layer].setdefault(cell, set()).add(net)
            self.via_blocked.update(self._neighbourhood(x, y, self.stackup.track_via_radius))
        for (from_layer, x, y), (to_layer, _, _) in itertools.pairwise(path):
            if from_layer != to_layer:
                self.via_blocked.update(self._neighbourhood(x, y, self.stackup.via_via_radius))
                for layer in ALL_LAYERS:
                    self._block(layer, self._neighbourhood(x, y, self.stackup.track_via_radius), net)

    @staticmethod
    def _neighbourhood(x, y, radius):
        limit = math.ceil(radius)
        span = range(-limit, limit + 1)
        return [(x + dx, y + dy) for dx in span for dy in span if dx * dx + dy * dy <= radius * radius]

    @staticmethod
    def _within(x_range, y_range, x, y):
        return x_range[0] <= x <= x_range[1] and y_range[0] <= y <= y_range[1]

    def _on_board(self, x, y):
        return self._within(self.x_range, self.y_range, x, y)

    def _clear(self, layer, x, y, net):
        power = _is_power(net)
        if (owners := self.holes[power].get((x, y))) and owners != {net}:
            return False
        owners = self.halo[layer].get((x, y))
        if owners and owners != {net}:
            return False
        return not power or self.power_halo[layer].get((x, y), set()) <= {net}

    def _passable(self, net, layer, x, y):
        return (self._on_board(x, y) and (x, y) not in self.keepout
                and layer in self.stackup.layers and _allowed(net, layer) and self._clear(layer, x, y, net))

    def _via_ok(self, net, x, y):
        if not self._within(self.via_x_range, self.via_y_range, x, y) or (x, y) in self.via_blocked:
            return False
        if (owners := self.via_holes.get((x, y))) and owners != {net}:
            return False
        return all(self._clear(layer, x, y, net) for layer in ALL_LAYERS)

    def _moves(self, net, state):
        layer, x, y = state
        for dx, dy in STEPS:
            if self._passable(net, layer, x + dx, y + dy):
                yield (layer, x + dx, y + dy), 1
        if self._via_ok(net, x, y):
            for other in self.stackup.layers:
                if other != layer and self._passable(net, other, x, y):
                    extra = INNER_LAYER_COST if other in INNER_LAYERS else 0
                    yield (other, x, y), VIA_COST + extra

    def _search(self, net, sources, goals):
        """A* from the whole tree to the nearest remaining pad; returns (path, pad index)."""
        goals = {state: index for state, index in goals.items() if self._passable(net, *state)}
        if not goals:
            return None
        targets = sorted({(x, y) for _, x, y in goals})
        best, parent, heap = {}, {}, []
        counter = itertools.count()
        for state in sorted(sources):
            if not self._passable(net, *state):
                continue
            best[state] = 0
            parent[state] = None
            heapq.heappush(heap, (_distance_to(targets, state[1], state[2]), 0, next(counter), state))
        start_count = self.expansions
        while heap and self.expansions - start_count < 40000:
            _, negative_cost, _, state = heapq.heappop(heap)
            cost = -negative_cost
            if cost > best[state]:
                continue
            self.expansions += 1
            if self.expansions > MAX_EXPANSIONS:
                raise _BudgetExceeded()
            if state in goals:
                return _trace(parent, state), goals[state]
            for nxt, step in self._moves(net, state):
                next_cost = cost + step
                if next_cost < best.get(nxt, math.inf):
                    best[nxt] = next_cost
                    parent[nxt] = state
                    estimate = _distance_to(targets, nxt[1], nxt[2])
                    heapq.heappush(heap, (next_cost + estimate, -next_cost, next(counter), nxt))
        return None
