"""Direct-current resistance of a filled plane between the places where return current enters it.

Linear finite elements on squares clipped to the copper, finer where copper is narrower than a square and around every
landing. They are exact for uniform flow in any direction. Elsewhere they give a little too low a resistance: the true
potential dissipates least of all, and the elements can only approach it (Dirichlet's principle).

Only an area around the landings is calculated. More copper can only lower the loss of any currents (Rayleigh's monotonicity
law). So the area alone gives too high a resistance, and the area with a perfect conductor along all its cuts too low a one,
whatever lies outside. The area grows until both are close.
"""

import heapq
import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import pairwise

import shapely
from shapely.geometry import Point as Location
from shapely.geometry import Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.prepared import prep

from .kicad import Point
from .linear import Matrix, least_ratio, solve

_CELLS = 1000
_FINEST_MM = 0.05
_NARROW = 4.0  # Squares divide where the copper is less than this many of them wide.
_SLIVER = 0.01  # Share of a square below which copper is too thin to matter for its size.
_LEAST_MARGIN_MM = 5.0
_OPEN_SHARE = 0.10  # Of a plane's resistance that copper outside may decide: as much as the usual tolerance of copper.
_MOST_CORNERS = 300_000  # Of all pieces of copper in an area, for about 10 s of work.
_LEAST_DETAIL_MM = 0.05  # Smallest radius of a landing, and smallest gap between two, that the mesh resolves.
_PER_DETAIL = 2  # Squares across that detail.
_ROUGHNESS = 0.005  # Share of it by which a landing's outline may stray from its circle.
_GRID_DIGITS = 6
_VANISHING = 1e-9
_DISTANCE_TIE = 1e-11

Triangle = tuple[Point, Point, Point]
EdgeLinks = dict[tuple[int, int], float]
Graph = list[dict[int, float]]
Cuts = tuple[set[float], set[float]]  # Places of the upright and of the level lines that cut copper off.


@dataclass(frozen=True)
class Landing:
    """A barrel or pad that feeds the plane. The sheet begins at `radius`, and its own copper reaches to `reach`."""

    at: Point
    radius: float
    reach: float


@dataclass(frozen=True)
class SheetResistance:
    """Ohm of the loops that enter the plane at each later landing and leave it at the first one.

    The loss of any combination of currents lies between both, apart from the error of the mesh. Single elements of the
    matrices need not.
    """

    least: Matrix
    most: Matrix


@dataclass(frozen=True)
class _Mesh:
    """Integer-indexed conductance network: `0..groups_count - 1` are landing groups, followed by sorted interior corners."""

    groups_count: int
    interior: list[Point]
    links: EdgeLinks


def sheet_resistance(copper: BaseGeometry, landings: Iterable[Landing], sheet_ohm: float) -> SheetResistance:
    order = list(landings)
    groups = _joined(order)
    number = {landing: index for index, group in enumerate(groups) for landing in group}

    def loops(conductances: Matrix) -> Matrix:
        others = range(len(conductances))
        voltages = solve(conductances, [[float(one == other) for one in others] for other in others])
        return [[sheet_ohm * voltages[number[one] - 1][number[other] - 1] if number[one] and number[other] else 0.0
                 for other in order[1:]] for one in order[1:]]

    joined, alone = _between(copper, groups) if len(groups) > 1 else ([], [])
    return SheetResistance(least=loops(joined), most=loops(alone))


def _joined(landings: list[Landing]) -> list[list[Landing]]:
    """Landings in groups with common copper, the first one's group first."""
    groups: list[list[Landing]] = []
    for landing in dict.fromkeys(landings):
        touching = [group for group in groups if any(_gap(landing, other) <= 0 for other in group)]
        merged = [*(other for group in touching for other in group), landing]
        place = groups.index(touching[0]) if touching else len(groups)
        groups = [group for group in groups if group not in touching]
        groups.insert(place, merged)
    return groups


def _gap(one: Landing, other: Landing) -> float:
    return math.dist(one.at, other.at) - one.radius - other.radius


def _detail(landing: Landing, groups: list[list[Landing]]) -> float:
    """The smallest length around a landing that shapes the current: its radius, or the gap to one of another group."""
    gaps = (_gap(landing, other) for group in groups if landing not in group for other in group)
    detail = min(landing.radius, *gaps)
    if detail < _LEAST_DETAIL_MM * (1 - 1e-6):
        x, y = landing.at
        raise ValueError(f"the connection to the return plane at ({x:g}, {y:g}) has a radius or a gap to the next one of less "
                         f"than {_LEAST_DETAIL_MM:g} mm, too little to calculate the current around it")
    return detail


def _between(copper: BaseGeometry, groups: list[list[Landing]]) -> tuple[Matrix, Matrix]:
    """Conductances in squares between the later groups with the first one at ground.

    They come with a perfect conductor in place of all copper outside the calculated area, and without that copper.
    """
    details = {landing: _detail(landing, groups) for group in groups for landing in group}
    copper = unary_union([copper, *(Location(landing.at).buffer(landing.reach) for landing in details)])
    copper = copper.difference(unary_union([_outline(landing, detail) for landing, detail in details.items()]))
    margin = _first_margin(list(details))
    while (result := _within(margin, copper, groups, details)) is None:
        margin *= 2
    return result


def _within(margin: float, copper: BaseGeometry, groups: list[list[Landing]],
            details: dict[Landing, float]) -> tuple[Matrix, Matrix] | None:
    """The same from the copper up to this distance from the landings, or None if copper outside could decide too much."""
    area, cuts = _around(copper, details, margin)
    parts, corners = [], 0
    for part in _Squares(area, details).parts():
        parts.append(part)
        corners += int(shapely.get_num_coordinates(part))
        if corners > _MOST_CORNERS:
            raise ValueError(f"the return plane is too intricate to calculate up to {margin:.3g} mm from its connections, "
                             "which its resistance needs")
    mesh = _build_mesh(_triangles(parts), groups)
    node_count = mesh.groups_count + len(mesh.interior)
    alone = _reduced(mesh.links, mesh.groups_count, node_count)
    if not _is_connected(alone):
        if any(cuts):
            return None
        raise ValueError("the return plane has no copper between two of its connections")
    if any(cuts):
        cut_links, cut_count = _with_joined_cuts(mesh, cuts)
        joined = _reduced(cut_links, mesh.groups_count, cut_count)
    else:
        joined = alone
    result = _grounded(joined), _grounded(alone)
    # The ratio of the losses at given currents is that of the conductances upside down.
    return result if least_ratio(*reversed(result)) >= 1 - _OPEN_SHARE else None


def _first_margin(landings: list[Landing]) -> float:
    xs, ys = zip(*(landing.at for landing in landings))
    return max(_LEAST_MARGIN_MM, 2 * math.hypot(max(xs) - min(xs), max(ys) - min(ys)),
               2 * max(landing.radius for landing in landings))


def _around(copper: BaseGeometry, landings: Iterable[Landing], margin: float) -> tuple[BaseGeometry, Cuts]:
    """The copper up to this distance from the landings, and where that cuts it off."""
    xs, ys = zip(*(landing.at for landing in landings))
    left, bottom, right, top = (round(value, _GRID_DIGITS) for value in (
        min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin))
    x0, y0, x1, y1 = copper.bounds
    cuts = ({line for line, cuts_copper in ((left, x0 < left), (right, right < x1)) if cuts_copper},
            {line for line, cuts_copper in ((bottom, y0 < bottom), (top, top < y1)) if cuts_copper})
    return copper.intersection(box(left, bottom, right, top)), cuts


def _with_joined_cuts(mesh: _Mesh, cuts: Cuts) -> tuple[EdgeLinks, int]:
    """The same links with every corner on a cut merged into one outside node."""
    upright, level = cuts
    groups_count = mesh.groups_count
    outside = groups_count + len(mesh.interior)
    remap = [*range(groups_count),
             *(outside if point[0] in upright or point[1] in level else groups_count + index
               for index, point in enumerate(mesh.interior))]
    result: EdgeLinks = {}
    for (one, other), conductance in mesh.links.items():
        first, second = remap[one], remap[other]
        if first != second:
            edge = (first, second) if first < second else (second, first)
            result[edge] = result.get(edge, 0.0) + conductance
    return result, outside + 1


def _is_connected(network: Graph) -> bool:
    reached, todo = {0}, [0]
    while todo:
        new = network[todo.pop()].keys() - reached
        reached |= new
        todo.extend(new)
    return len(reached) == len(network)


def _grounded(network: Graph) -> Matrix:
    """The conductances between all groups but the first."""
    others = range(1, len(network))
    return [[sum(network[one].values()) if one == other else -network[one].get(other, 0.0) for other in others]
            for one in others]


def _outline(landing: Landing, detail: float) -> BaseGeometry:
    """The circle of a landing, drawn finer the closer the next one is."""
    corners_per_quarter = math.ceil(math.pi / 4 / math.acos(1 - _ROUGHNESS * detail / landing.radius))
    return Location(landing.at).buffer(landing.radius, quad_segs=corners_per_quarter)


class _Squares:
    """Copper divided along a quadtree. All corners lie on one lattice, so that neighbours share them exactly."""

    def __init__(self, copper: BaseGeometry, details: dict[Landing, float]):
        x0, y0, x1, y1 = copper.bounds
        finest = min(_FINEST_MM, min(details.values()) / _PER_DETAIL)
        coarse = max(finest, math.sqrt((x1 - x0) * (y1 - y0) / _CELLS))
        levels = math.ceil(math.log2(coarse / finest))
        self._copper, self._origin, self._unit = copper, (math.floor(x0), math.floor(y0)), round(coarse / 2**levels, 5)
        raw_landings = [(Location(landing.at), landing.radius, detail / _PER_DETAIL) for landing, detail in details.items()]
        self._native = (
            type(self._unit) is float
            and math.isfinite(self._unit)
            and all(
                not place.is_empty
                and type(radius) in (int, float)
                and type(fine) is float
                and math.isfinite(place.x)
                and math.isfinite(place.y)
                and math.isfinite(radius)
                and math.isfinite(fine)
                for place, radius, fine in raw_landings
            )
        )
        self._landings = (
            [(place, place.x, place.y, radius, fine) for place, radius, fine in raw_landings]
            if self._native
            else [(place, 0.0, 0.0, radius, fine) for place, radius, fine in raw_landings]
        )
        self._coarse = 2**levels
        self._narrow = {2**level: prep(_narrower(copper, self._unit * 2**level)) for level in range(1, levels + 1)}
        extent = max(x1 - self._origin[0], y1 - self._origin[1])
        self._whole = 2 ** math.ceil(math.log2(extent / self._unit + 1))

    def parts(self) -> Iterator[Polygon]:
        """Connected copper in every square."""
        return self._divide(self._copper, (0, 0), self._whole)

    def _divide(self, copper: BaseGeometry, corner: tuple[int, int], side: int) -> Iterator[Polygon]:
        if copper.is_empty:
            return
        if side == 1 or (side <= self._coarse and not self._needs_finer(copper, corner, side)):
            yield from (part for part in getattr(copper, "geoms", [copper])
                        if isinstance(part, Polygon) and part.area > _VANISHING)
            return
        if not self._native:
            (i, j), half = corner, side // 2
            for quarter in ((i, j), (i + half, j), (i, j + half), (i + half, j + half)):
                yield from self._divide(copper.intersection(self._square(quarter, half)), quarter, half)
            return
        cx0, cy0, cx1, cy1 = copper.bounds
        (i, j), half = corner, side // 2
        ox, oy = self._origin
        for qi, qj in ((i, j), (i + half, j), (i, j + half), (i + half, j + half)):
            qx0, qy0 = ox + qi * self._unit, oy + qj * self._unit
            qx1, qy1 = ox + (qi + half) * self._unit, oy + (qj + half) * self._unit
            if cx1 < qx0 or cx0 > qx1 or cy1 < qy0 or cy0 > qy1:
                continue
            yield from self._divide(copper.intersection(shapely.box(qx0, qy0, qx1, qy1)), (qi, qj), half)

    def _needs_finer(self, copper: BaseGeometry, corner: tuple[int, int], side: int) -> bool:
        size = side * self._unit
        if not self._native:
            square = self._square(corner, side)
            return (any(fine < size and square.distance(place) < radius + size
                        for place, _, _, radius, fine in self._landings)
                    or (size > _FINEST_MM and self._narrow[side].intersects(copper)))
        ox, oy = self._origin
        x0, y0 = ox + corner[0] * self._unit, oy + corner[1] * self._unit
        x1, y1 = ox + (corner[0] + side) * self._unit, oy + (corner[1] + side) * self._unit
        square = None
        for place, lx, ly, radius, fine in self._landings:
            if fine >= size:
                continue
            dx = max(0.0, x0 - lx, lx - x1)
            dy = max(0.0, y0 - ly, ly - y1)
            limit = radius + size
            tie = _DISTANCE_TIE * (limit + 1.0)
            if dx > limit + tie or dy > limit + tie:
                continue
            dist = dx if dy == 0.0 else (dy if dx == 0.0 else math.hypot(dx, dy))
            if abs(dist - limit) <= tie:
                if square is None:
                    square = shapely.box(x0, y0, x1, y1)
                near = square.distance(place) < limit
            else:
                near = dist < limit
            if near:
                return True
        return size > _FINEST_MM and self._narrow[side].intersects(copper)

    def _square(self, corner: tuple[int, int], side: int) -> BaseGeometry:
        x, y = (start + index * self._unit for start, index in zip(self._origin, corner))
        right, top = (start + (index + side) * self._unit for start, index in zip(self._origin, corner))
        return box(x, y, right, top)


def _narrower(copper: BaseGeometry, size: float) -> BaseGeometry:
    """Copper too narrow for a disc as wide as `_NARROW` squares."""
    radius = _NARROW * size / 2
    return copper.difference(copper.buffer(-radius).buffer(radius)).buffer(-_SLIVER * size / 2)


def _triangles(parts: Iterable[Polygon]) -> Iterator[Triangle]:
    """Triangles whose corners also divide the sides of their neighbours."""
    snapped = shapely.get_parts(shapely.set_precision(list(parts), 10.0**-_GRID_DIGITS))
    rings = [[[(round(x, _GRID_DIGITS), round(y, _GRID_DIGITS)) for x, y in ring.coords]
              for ring in (part.exterior, *part.interiors)] for part in snapped if isinstance(part, Polygon) and part.area]
    lines: tuple[dict[float, list[float]], ...] = ({}, {})
    for point in {point for part in rings for ring in part for point in ring}:
        for axis in (0, 1):
            lines[axis].setdefault(point[axis], []).append(point[1 - axis])
    for line in (line for axis in lines for line in axis.values()):
        line.sort()
    polygons = [Polygon(*_with_corners(part, lines)) for part in rings]
    triangles = shapely.get_parts(shapely.constrained_delaunay_triangles(polygons))
    for first, second, third, _ in shapely.get_coordinates(triangles).reshape(-1, 4, 2).tolist():
        yield tuple(first), tuple(second), tuple(third)


def _with_corners(rings: list[list[Point]], lines: tuple[dict[float, list[float]], ...]) -> tuple[list[Point], list]:
    """Outline and holes with every corner that neighbours have on their upright and level sides."""
    result = []
    for ring in rings:
        points = []
        for start, end in pairwise(ring):
            points.append(start)
            axis = next((axis for axis in (0, 1) if start[axis] == end[axis]), None)
            if axis is not None:
                along, (low, high) = lines[axis][start[axis]], sorted((start[1 - axis], end[1 - axis]))
                between = along[bisect_right(along, low):bisect_left(along, high)]
                ordered = between if start[1 - axis] < end[1 - axis] else reversed(between)
                points += [(start[0], value) if axis == 0 else (value, start[1]) for value in ordered]
        result.append(points)
    return result[0], result[1:]


def _landing_targets(groups: list[list[Landing]]) -> list[tuple[int, Point, float, float, float]] | None:
    """Double-precision bounding-box targets for landings, or None when any landing needs the raw predicate."""
    targets: list[tuple[int, Point, float, float, float]] = []
    for number, group in enumerate(groups):
        for landing in group:
            if not (isinstance(landing.at, (tuple, list)) and len(landing.at) == 2 and type(landing.radius) in (int, float)):
                return None
            try:
                lx, ly = float(landing.at[0]), float(landing.at[1])
            except (TypeError, ValueError, OverflowError):
                return None
            reach = landing.radius * (1 + 1e-4)
            if not (math.isfinite(lx) and math.isfinite(ly) and math.isfinite(reach)):
                return None
            targets.append((number, landing.at, lx, ly, reach))
    return targets


def _build_mesh(triangles: Iterable[Triangle], groups: list[list[Landing]]) -> _Mesh:
    """Conductance along every side of the mesh, from the cotangents of the angles that face it."""
    targets = _landing_targets(groups)
    names: dict[Point, int] = {}
    interior_points: list[Point] = []
    valid: list[tuple[Triangle, float]] = []
    for corners in triangles:
        (ax, ay), (bx, by), (cx, cy) = corners
        twice_area = abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay))
        if twice_area < _VANISHING:
            continue
        valid.append((corners, twice_area))
        for point in corners:
            if point not in names:
                if targets is not None:
                    px, py = point
                    group_id = next((number for number, raw_at, lx, ly, reach in targets
                                     if abs(px - lx) <= reach and abs(py - ly) <= reach and math.dist(point, raw_at) <= reach),
                                    -1)
                else:
                    group_id = next((number for number, group in enumerate(groups) for landing in group
                                     if math.dist(point, landing.at) <= landing.radius * (1 + 1e-4)),
                                    -1)
                names[point] = group_id
                if group_id < 0:
                    interior_points.append(point)
    interior_points.sort()
    groups_count = len(groups)
    for index, point in enumerate(interior_points):
        names[point] = groups_count + index
    links: EdgeLinks = {}
    for corners, twice_area in valid:
        ids = (names[corners[0]], names[corners[1]], names[corners[2]])
        for turn in range(3):
            one_id, other_id = ids[turn - 2], ids[turn - 1]
            if one_id == other_id:
                continue
            facing, one, other = corners[turn], corners[turn - 2], corners[turn - 1]
            cotangent = ((one[0] - facing[0]) * (other[0] - facing[0]) + (one[1] - facing[1]) * (other[1] - facing[1])) / twice_area
            edge = (one_id, other_id) if one_id < other_id else (other_id, one_id)
            links[edge] = links.get(edge, 0.0) + cotangent / 2
    kept = {edge: value for edge, value in links.items() if abs(value) > _VANISHING}
    return _Mesh(groups_count, interior_points, kept)


def _reduced(links: EdgeLinks, groups_count: int, node_count: int) -> Graph:
    """Eliminate every interior node, those with the fewest neighbours first (star-mesh transformation)."""
    adj: list[dict[int, float] | None] = [{} if node < groups_count else None for node in range(node_count)]
    for (one, other), conductance in links.items():
        row_one = adj[one]
        if row_one is None:
            adj[one] = row_one = {}
        row_other = adj[other]
        if row_other is None:
            adj[other] = row_other = {}
        row_one[other] = row_other[one] = conductance
    queue = [(len(row), node) for node in range(groups_count, node_count) if (row := adj[node]) is not None]
    heapq.heapify(queue)
    heappop, heappush = heapq.heappop, heapq.heappush
    while queue:
        size, node = heappop(queue)
        row_node = adj[node]
        if row_node is None or size != len(row_node):
            continue
        adj[node] = None
        ends = list(row_node.items())
        total = sum(row_node.values())
        degree = len(ends)
        for position in range(degree):
            one, first = ends[position]
            row = adj[one]
            del row[node]
            for next_pos in range(position + 1, degree):
                other, second = ends[next_pos]
                row[other] = adj[other][one] = row.get(other, 0.0) + first * second / total
        for neighbour, _ in ends:
            if neighbour >= groups_count:
                heappush(queue, (len(adj[neighbour]), neighbour))
    return [adj[node] for node in range(groups_count)]
