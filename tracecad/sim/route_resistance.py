"""Conservative centerline DC model of a routed 3V3 feed.

Pad contacts are ideal, track cross-sections rectangular, and via barrels
annular. This is a calculation, not a measurement or a DRC.
"""

import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import combinations, pairwise
from pathlib import Path
from types import MappingProxyType

import sexpdata
from shapely import LineString, box
from shapely.affinity import rotate
from shapely.geometry import Point as Location

from tracecad.garage_characterization import Point, RouteIdentity, Series
from tracecad.sim.parity import (
    UNLISTED_PADS,
    _children,
    _net_table,
    _pad_net,
    _reference,
    board_parity,
)

MAX_EDGES = 300


@dataclass(frozen=True)
class Stackup:
    """Layer name to (depth, copper thickness) in mm; resistivity at temperature."""

    layers: Mapping[str, tuple[float, float]]
    resistivity_ohm_m: float
    temperature_c: float
    via_plating_mm: float
    relative_uncertainty: float

    def __post_init__(self):
        object.__setattr__(self, "layers", MappingProxyType({k: tuple(v) for k, v in self.layers.items()}))


def _one(node, name):
    found = _children(node, name)
    if len(found) != 1:
        raise ValueError(f"expected one {name}")
    return found[0]


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("invalid numeric geometry")
    return float(value)


def _xy(node, name):
    value = _one(node, name)
    if len(value) not in (3, 4):
        raise ValueError("invalid coordinate")
    if len(value) == 4 and _number(value[3]) != 0:
        raise ValueError("rotated geometry is unsupported")
    return _number(value[1]), _number(value[2])


def _position(node):
    at = _one(node, "at")
    if len(at) not in (3, 4):
        raise ValueError("invalid position")
    return _number(at[1]), _number(at[2]), _number(at[3]) if len(at) == 4 else 0.


def _layer(node):
    item = _one(node, "layer")
    if len(item) != 2 or not isinstance(item[1], str):
        raise ValueError("invalid layer")
    return item[1]


def _stack(stack):
    if not isinstance(stack, Stackup) or not isinstance(stack.layers, Mapping) or not stack.layers:
        raise ValueError("stackup required")
    layers = {}
    for name, values in stack.layers.items():
        if not isinstance(name, str) or not name.endswith(".Cu") or len(values) != 2:
            raise ValueError("invalid stack layer")
        z, thickness = map(_number, values)
        if z < 0 or thickness <= 0:
            raise ValueError("invalid stack dimensions")
        layers[name] = (z, thickness)
    if len({v[0] for v in layers.values()}) != len(layers):
        raise ValueError("duplicate stack depths")
    rho, temp, plating, uncertainty = map(_number, (
        stack.resistivity_ohm_m, stack.temperature_c, stack.via_plating_mm,
        stack.relative_uncertainty))
    if rho <= 0 or temp <= -273.15 or plating <= 0 or not 0 <= uncertainty < 1:
        raise ValueError("invalid material data")
    return layers, rho, temp, plating, uncertainty


def _board_stack(root, layers):
    tables = _children(root, "layers")
    if len(tables) > 1:
        raise ValueError("ambiguous layer table")
    if tables:
        copper = [str(entry[1]) for entry in tables[0][1:]
                  if isinstance(entry, list) and len(entry) >= 2 and str(entry[1]).endswith(".Cu")]
        if set(copper) != set(layers) or len(copper) != len(layers):
            raise ValueError("copper layer table differs from stack")
        if copper != sorted(copper, key=lambda name: layers[name][0]):
            raise ValueError("copper layer order differs from stack")
    setups = _children(root, "setup")
    if len(setups) > 1:
        raise ValueError("ambiguous setup")
    declarations = _children(setups[0], "stackup") if setups else []
    if not declarations:
        return
    if len(declarations) != 1:
        raise ValueError("ambiguous stackup")
    items = _children(declarations[0], "layer")
    indices = [i for i, item in enumerate(items) if len(item) > 1 and str(item[1]).endswith(".Cu")]
    if not indices or {str(items[i][1]) for i in indices} != set(layers) or len(indices) != len(layers):
        raise ValueError("incomplete physical stack")
    depth = 0.
    for item in items[indices[0]:indices[-1] + 1]:
        name = str(item[1])
        thickness_node = _one(item, "thickness")
        thickness = _number(thickness_node[1])
        if thickness <= 0:
            raise ValueError("invalid physical stack thickness")
        if name.endswith(".Cu"):
            z, copper = layers[name]
            if not math.isclose(depth, z, abs_tol=1e-6) or not math.isclose(thickness, copper, abs_tol=1e-6):
                raise ValueError("physical stack mismatch")
        depth += thickness


def _reject_copper_artwork(container, prefix):
    for item in container:
        if not isinstance(item, list) or not item or not str(item[0]).startswith(prefix):
            continue
        for layer in _children(item, "layer") + _children(item, "layers"):
            if any(str(name).endswith(".Cu") or str(name) == "*.Cu" for name in layer[1:]):
                raise ValueError("unassigned copper artwork is unsupported")


def _net(node, nets):
    item = _one(node, "net")
    if len(item) == 2:
        assignment = item[1]
        if type(assignment) is int and assignment > 0 and nets.get(assignment):
            return nets[assignment]
        if isinstance(assignment, str) and assignment and assignment in nets.values():
            return assignment
    raise ValueError("invalid routed net")


def _check_keepout(zone):
    # KiCad 10 omits the net on rule areas; older files write net 0.
    if _children(zone, "net"):
        assignment = _one(zone, "net")
        if len(assignment) != 2 or type(assignment[1]) is not int or assignment[1] != 0:
            raise ValueError("keepout has a net assignment")
    rules = _one(zone, "keepout")[1:]
    allowed_rules = {"tracks", "vias", "pads", "copperpour", "footprints"}
    seen = set()
    for rule in rules:
        if (not isinstance(rule, list) or len(rule) != 2 or str(rule[0]) not in allowed_rules
                or str(rule[0]) in seen or str(rule[1]) not in {"allowed", "not_allowed"}):
            raise ValueError("invalid keepout rule")
        seen.add(str(rule[0]))
    if not seen:
        raise ValueError("missing keepout rules")
    if _children(zone, "filled_polygon") or _children(zone, "fill_segments"):
        raise ValueError("keepout contains filled copper")
    if _children(zone, "fill") and any(not isinstance(field, list) for field in _one(zone, "fill")[1:]):
        raise ValueError("keepout enables copper fill")


def _check_zones(container, nets):
    for zone in _children(container, "zone"):
        if _children(zone, "keepout"):
            _check_keepout(zone)
            net = ""
        else:
            net = _net(zone, nets)
        if _children(zone, "net_name") and _one(zone, "net_name")[1:] != [net]:
            raise ValueError("inconsistent zone net name")
        if net == "3V3":
            raise ValueError("unsupported arc or plane")


def _distance(point, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0., min(1., ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.hypot(point[0] - a[0] - t * dx, point[1] - a[1] - t * dy)


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _pad_shape(pad, center, angle, width, height):
    """KiCad pad angles are absolute; the footprint rotates the offset only."""
    kind = str(pad[3])
    ratio = 0 if kind == "rect" else 0.5
    if kind == "roundrect" and _children(pad, "roundrect_rratio"):
        ratio = _number(_one(pad, "roundrect_rratio")[1])
    if not 0 <= ratio <= 0.5 or _children(pad, "chamfer"):
        raise ValueError("unsupported pad corners")
    radius = ratio * min(width, height)
    x, y = center
    dx, dy = width / 2 - radius, height / 2 - radius
    shape = box(x - dx, y - dy, x + dx, y + dy)
    if radius:
        shape = shape.buffer(radius)
    return rotate(shape, -angle, origin=center)


def _split_junctions(segments, pads):
    result = []
    for a, b, layer, width in segments:
        junctions = {a, b}
        line = LineString([a, b])
        for center, pad_layer, shape in pads.values():
            if pad_layer != layer or shape.distance(line) > width / 2:
                continue
            if shape.covers(Location(a)) or shape.covers(Location(b)):
                continue
            position = line.interpolate(line.project(Location(center)))
            if not shape.contains(position):
                # A branch to the pad can begin at a bend already touching
                # the pad. Count its full centerline length in this estimate.
                if any(side == layer and near in (a, b) and shape.distance(Location(near)) <= width / 2
                       and math.dist(near, far) <= width + math.dist(near, center) and shape.contains(Location(far))
                       for x, y, side, _ in segments for near, far in ((x, y), (y, x))):
                    continue
                raise ValueError("ambiguous pad contact")
            junctions.add((position.x, position.y))
        for c, d, other_layer, _ in segments:
            if layer == other_layer:
                for point in (c, d):
                    if point not in (a, b) and _distance(point, a, b) <= 1e-9:
                        junctions.add(point)
        ordered = sorted(junctions, key=lambda point: math.dist(a, point))
        result.extend((left, right, layer, width) for left, right in pairwise(ordered))
    return result


def _local_bend(a, b, c, d, layer, gap, nodes, links):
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


def _overlap(a, b, c, d, gap):
    ab = (_cross(a, b, c), _cross(a, b, d))
    cd = (_cross(c, d, a), _cross(c, d, b))
    if (ab[0] * ab[1] <= 0 and cd[0] * cd[1] <= 0
            and min(max(a[0], b[0]), max(c[0], d[0])) >= max(min(a[0], b[0]), min(c[0], d[0]))
            and min(max(a[1], b[1]), max(c[1], d[1])) >= max(min(a[1], b[1]), min(c[1], d[1]))):
        return True
    return min(_distance(a, c, d), _distance(b, c, d),
               _distance(c, a, b), _distance(d, a, b)) <= gap


def _equivalent(edges, source, destination):
    adjacency = {}
    for a, b, resistance in edges:
        adjacency.setdefault(a, []).append((b, resistance))
        adjacency.setdefault(b, []).append((a, resistance))
    reached, todo = set(), [source]
    while todo:
        node = todo.pop()
        if node not in reached:
            reached.add(node)
            todo.extend(other for other, _ in adjacency.get(node, ()))
    if destination not in reached or reached != set(adjacency):
        raise ValueError("disconnected route or detached branch")
    nodes = sorted(reached - {destination})
    index = {node: i for i, node in enumerate(nodes)}
    matrix = [[0.] * (len(nodes) + 1) for _ in nodes]
    matrix[index[source]][-1] = 1.
    for a, b, resistance in edges:
        conductance = 1 / resistance
        for x, y in ((a, b), (b, a)):
            if x != destination:
                matrix[index[x]][index[x]] += conductance
                if y != destination:
                    matrix[index[x]][index[y]] -= conductance
    for i in range(len(nodes)):
        pivot = max(range(i, len(nodes)), key=lambda j: abs(matrix[j][i]))
        matrix[i], matrix[pivot] = matrix[pivot], matrix[i]
        # Partial pivoting can select a negative off-diagonal coefficient.
        if matrix[i][i] == 0 or not math.isfinite(matrix[i][i]):
            raise ValueError("singular route")
        scale = matrix[i][i]
        for j in range(i, len(nodes) + 1):
            matrix[i][j] /= scale
        for k in range(len(nodes)):
            if k != i:
                factor = matrix[k][i]
                for j in range(i, len(nodes) + 1):
                    matrix[k][j] -= factor * matrix[i][j]
    result = matrix[index[source]][-1]
    if not math.isfinite(result) or result <= 0:
        raise ValueError("invalid equivalent resistance")
    return result


def feed_resistance(design: dict, board: Path, source: tuple[str, str],
                    destination: tuple[str, str], stack: Stackup) -> Series:
    """Extract an explicitly bounded 3V3 route, or reject unsupported copper."""
    layers, rho, temp, plating, uncertainty = _stack(stack)
    if (not isinstance(source, tuple) or not isinstance(destination, tuple)
            or len(source) != 2 or len(destination) != 2 or source == destination):
        raise ValueError("distinct pad endpoints required")
    parts = {p["ref"]: p for p in design["components"]}
    try:
        if (parts[source[0]]["pins"][source[1]] != "3V3"
                or parts[destination[0]]["pins"][destination[1]] != "3V3"
                or not parts[destination[0]]["mpn"].startswith("ESP32-MINI-1")):
            raise ValueError("endpoints must be 3V3 and destination ESP32")
    except KeyError:
        raise ValueError("missing endpoint") from None
    findings = board_parity(design, board)
    if any(finding.get("severity") != "warning" or finding.get("code") != UNLISTED_PADS for finding in findings):
        raise ValueError("board parity findings")
    data = board.read_bytes()
    root = sexpdata.loads(data.decode("utf-8"))
    # Ensure parity was evaluated against exactly the bytes used here.
    if board_parity(design, board) != findings or board.read_bytes() != data:
        raise ValueError("board changed during parity check")
    _board_stack(root, layers)
    _reject_copper_artwork(root, "gr_")
    nets = _net_table(root)
    # KiCad 10 writes named routes without a table and may name disconnected pads separately.
    routed_nets = nets or {net: net for part in parts.values() for net in part["pins"].values() if net}
    pads = {}
    for footprint in _children(root, "footprint"):
        _reject_copper_artwork(footprint, "fp_")
        _check_zones(footprint, routed_nets)
        ref = _reference(footprint)
        for pad in _children(footprint, "pad"):
            if _pad_net(pad, nets) != "3V3":
                continue
            if len(pad) < 4 or str(pad[2]) != "smd" or str(pad[3]) not in {"circle", "rect", "roundrect", "oval"}:
                raise ValueError("unsupported 3V3 pad")
            if any(_children(pad, name) for name in ("rect_delta", "drill", "primitives", "offset")):
                raise ValueError("unsupported pad geometry")
            if _layer(footprint) != "F.Cu":
                raise ValueError("back-side footprint transform unsupported")
            ox, oy, angle = _position(footprint)
            x, y, pad_angle = _position(pad)
            radians = math.radians(angle)
            center = (round(ox + x * math.cos(radians) + y * math.sin(radians), 6),
                      round(oy - x * math.sin(radians) + y * math.cos(radians), 6))
            size = _one(pad, "size")
            if len(size) != 3 or _number(size[1]) <= 0 or _number(size[2]) <= 0:
                raise ValueError("invalid pad size")
            if str(pad[3]) == "circle" and size[1] != size[2]:
                raise ValueError("invalid circular pad")
            pad_layers = _one(pad, "layers")[1:]
            copper = [layer for layer in pad_layers if isinstance(layer, str) and layer.endswith(".Cu")]
            if len(copper) != 1 or copper[0] not in layers:
                raise ValueError("unsupported pad layers")
            key = (ref, pad[1])
            if key in pads:
                raise ValueError("duplicate pad")
            pads[key] = (center, copper[0], _pad_shape(pad, center, pad_angle, *size[1:]))
    if source not in pads or destination not in pads:
        raise ValueError("missing endpoints")
    _check_zones(root, routed_nets)
    for item in _children(root, "arc"):
        if _net(item, routed_nets) == "3V3":
            raise ValueError("unsupported arc or plane")
    segments, edges, vias = [], [], []
    for item in _children(root, "segment"):
        if _net(item, routed_nets) != "3V3":
            continue
        a, b, layer = _xy(item, "start"), _xy(item, "end"), _layer(item)
        width = _number(_one(item, "width")[1])
        if layer not in layers or width <= 0 or a == b:
            raise ValueError("invalid segment")
        segments.append((a, b, layer, width))
    if len(segments) > MAX_EDGES:
        raise ValueError("route size unsupported")
    for (_, layer, shape), (_, other_layer, other_shape) in combinations(pads.values(), 2):
        if layer == other_layer and shape.intersects(other_shape):
            raise ValueError("overlapping pads")
    segments = _split_junctions(segments, pads)
    nodes = {}
    links = {(layer, frozenset((a, b))) for a, b, layer, _ in segments}
    for a, b, layer, width in segments:
        for point in (a, b):
            nodes[point, layer] = next(((pos, layer) for pos, side, shape in pads.values()
                                        if layer == side and shape.covers(Location(point))), (point, layer))
        if nodes[a, layer] == nodes[b, layer]:
            continue
        length = math.dist(a, b)
        edges.append((nodes[a, layer], nodes[b, layer], rho * length * 1000 / (width * layers[layer][1])))
    for item in _children(root, "via"):
        if _net(item, routed_nets) != "3V3":
            continue
        at = _xy(item, "at")
        ends = _one(item, "layers")[1:]
        if len(ends) != 2 or any(layer not in layers for layer in ends) or ends[0] == ends[1]:
            raise ValueError("invalid via layers")
        drill, size = _number(_one(item, "drill")[1]), _number(_one(item, "size")[1])
        if drill <= 0 or size <= drill + 2 * plating:
            raise ValueError("invalid via geometry")
        low, high = sorted((layers[ends[0]][0], layers[ends[1]][0]))
        span = sorted((z, name) for name, (z, _) in layers.items() if low <= z <= high)
        if any(existing[0] == at for existing in vias):
            raise ValueError("duplicate via")
        vias.append((at, size / 2, {name for _, name in span}))
        area = math.pi * ((drill / 2 + plating) ** 2 - (drill / 2) ** 2)
        for (z1, l1), (z2, l2) in pairwise(span):
            edges.append(((at, l1), (at, l2), rho * (z2 - z1) * 1000 / area))
    if len(edges) > MAX_EDGES or not edges:
        raise ValueError("route size unsupported")
    for (a, b, layer, width), (c, d, other, other_width) in combinations(segments, 2):
        if layer != other:
            continue
        common = {a, b} & {c, d}
        if common:
            point = next(iter(common))
            x, y = (b if a == point else a), (d if c == point else c)
            if len(common) != 1 or (_cross(point, x, y) == 0 and
                                    (x[0] - point[0]) * (y[0] - point[0]) +
                                    (x[1] - point[1]) * (y[1] - point[1]) > 0):
                raise ValueError("overlapping segments")
        elif _overlap(a, b, c, d, (width + other_width) / 2):
            if _local_bend(a, b, c, d, layer, (width + other_width) / 2, nodes, links):
                continue
            raise ValueError("ambiguous segment intersection")
    for pos, radius, via_layers in vias:
        for a, b, layer, width in segments:
            if layer in via_layers and pos not in (a, b) and _distance(pos, a, b) <= radius + width / 2:
                if any((layer, frozenset((pos, endpoint))) in links and math.dist(pos, endpoint) <= radius + width / 2
                       and math.dist(pos, far) > radius + width / 2 for endpoint, far in ((a, b), (b, a))):
                    continue
                raise ValueError("ambiguous via contact")
    for (pos, radius, via_layers), (other, other_radius, other_layers) in combinations(vias, 2):
        if via_layers & other_layers and math.dist(pos, other) <= radius + other_radius:
            raise ValueError("overlapping vias")
    for key, (pos, layer, shape) in pads.items():
        node = (pos, layer)
        if not any(node in edge[:2] for edge in edges):
            raise ValueError(f"unrouted pad {key}")
        for via_pos, via_radius, via_layers in vias:
            if layer in via_layers and shape.distance(Location(via_pos)) <= via_radius:
                raise ValueError("pad and via contact is unsupported")
    result = _equivalent(edges, pads[source][:2], pads[destination][:2])
    digest = hashlib.sha256(data).hexdigest()
    description = (f"KiCad sha256:{digest}; endpoints {source} to {destination}; "
                   f"stack={sorted(layers.items())!r}; resistivity={rho!r} ohm m; "
                   f"temperature={temp!r} C; via plating={plating!r} mm; "
                   f"relative uncertainty={uncertainty!r}; ideal pads and centerline DC network "
                   "including full length of connected short bends; "
                   f"parity warnings: {[finding['message'] for finding in findings]!r}")
    return Series("feed_r", destination[0], parts[destination[0]]["mpn"], "ohm",
                  "calculation", description, "temperature_c", {},
                  (Point(temp, result, result * uncertainty),), route=RouteIdentity(digest, source, destination))
