"""Conservative front-copper routing for simple two-terminal nets."""

import itertools

from shapely.geometry import LineString, box

TRACE_WIDTH = 0.25
CLEARANCE = 0.25
EDGE_CLEARANCE = 0.5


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
            pad["shape"].buffer(TRACE_WIDTH / 2 + CLEARANCE)
            for pad in pads if pad["net"] != net
        ] + [shape.buffer(TRACE_WIDTH + CLEARANCE) for other, shape in copper if other != net]
        candidates = [[start, end], [start, (start[0], end[1]), end],
                      [start, (end[0], start[1]), end]]
        for obstacle in blockers:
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
            if board.covers(line) and not any(line.intersects(obstacle) for obstacle in blockers):
                for a, b in itertools.pairwise(points):
                    segments.append((net, a, b))
                copper.append((net, line))
                break
        else:
            findings.append({"severity": "warning", "code": "route_blocked",
                             "message": f"Net {net}: no safe direct or dogleg route."})
    return segments, findings
