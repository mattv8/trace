"""Conservative front-copper routing for simple two-terminal nets."""

import itertools
import math
from dataclasses import dataclass

from shapely import affinity
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

TRACE_WIDTH = 0.25
CLEARANCE = 0.25
EDGE_CLEARANCE = 0.5
HOLE_CLEARANCE_MM = 0.25


@dataclass(frozen=True)
class Hole:
    """A round drill or routed slot: a point or line swept by the cutter radius."""

    axis: Point | LineString
    radius: float
    plated: bool

    @property
    def envelope(self):
        x1, y1, x2, y2 = self.axis.bounds
        r = self.radius
        return box(x1 - r, y1 - r, x2 + r, y2 + r)

    def placement_outline(self):
        """Conservatively enclose the drill without filling an angled slot's bounding box."""
        sides = 64
        disk = Point(0, 0).buffer(self.radius / math.cos(math.pi / sides), quad_segs=sides // 4)
        disk = affinity.rotate(disk, 180 / sides, origin=(0, 0))
        outline = unary_union([affinity.translate(disk, *point) for point in self.axis.coords]).convex_hull
        return outline.intersection(self.envelope)

    def blocks(self, pad_net, route_net):
        return not (self.plated and pad_net and pad_net == route_net)


def pad_copper(pad):
    return pad.get("copper_shape", pad["shape"])


def route_nets(pads, keepouts, width, height):
    """Return segments and findings; never route an unsupported net."""
    segments, findings = [], []
    board = box(0, 0, width, height).buffer(-(TRACE_WIDTH / 2 + EDGE_CLEARANCE))
    obstacles = [shape.buffer(TRACE_WIDTH / 2 + CLEARANCE) for shape in keepouts]
    nets = {}
    for pad in pads:
        if pad["net"]:
            nets.setdefault(pad["net"], []).append(pad)
    copper = []
    for net, terminals in sorted(nets.items()):
        if len(terminals) < 2:
            continue
        if len(terminals) != 2 or not all(pad["front"] for pad in terminals):
            findings.append({"severity": "warning", "code": "route_unsupported",
                             "message": f"Net {net}: routing requires exactly two front-copper pads."})
            continue
        start, end = (pad["center"] for pad in terminals)
        blockers = obstacles + [
            shape.buffer(TRACE_WIDTH / 2 + CLEARANCE)
            for pad in pads if pad["net"] != net and (shape := pad_copper(pad)) is not None
        ] + [shape.buffer(TRACE_WIDTH + CLEARANCE) for other, shape in copper if other != net]
        holes = [(hole.axis, hole.radius + TRACE_WIDTH / 2 + HOLE_CLEARANCE_MM)
                 for pad in pads if (hole := pad.get("hole")) and hole.blocks(pad["net"], net)]
        candidates = [[start, end], [start, (start[0], end[1]), end],
                      [start, (end[0], start[1]), end]]
        for obstacle in itertools.chain(blockers, (axis.buffer(margin) for axis, margin in holes)):
            min_x, min_y, max_x, max_y = obstacle.bounds
            for y in (min_y - 0.01, max_y + 0.01):
                candidates.append([start, (start[0], y), (end[0], y), end])
            for x in (min_x - 0.01, max_x + 0.01):
                candidates.append([start, (x, start[1]), (x, end[1]), end])
        for points in candidates:
            points = [point for i, point in enumerate(points) if i == 0 or point != points[i - 1]]
            if len(points) < 2:
                continue
            line = LineString(points)
            if (board.covers(line) and not any(line.intersects(obstacle) for obstacle in blockers)
                    and not any(line.distance(axis) < margin for axis, margin in holes)):
                for a, b in itertools.pairwise(points):
                    segments.append((net, a, b))
                copper.append((net, line))
                break
        else:
            findings.append({"severity": "warning", "code": "route_blocked",
                             "message": f"Net {net}: no safe direct or dogleg route."})
    return segments, findings
