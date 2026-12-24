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
from itertools import islice, pairwise

import shapely
from shapely.geometry import Point as Location
from shapely.geometry import Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.prepared import prep

from .kicad import Point
from .linear import Matrix, least_ratio, solve

_CELLS = 1000
_FINEST_MM = 0.1
_NARROW = 2.0  # Squares divide where the copper is less than this many of them wide.
_SLIVER = 0.01  # Share of a square below which copper is too thin to matter for its size.
_LEAST_MARGIN_MM = 5.0
_OPEN_SHARE = 0.10  # Of a plane's resistance that copper outside may decide: as much as the usual tolerance of copper.
_MOST_PARTS = 20_000  # Pieces of copper in an area that had to grow, for a few seconds of work.
_LEAST_DETAIL_MM = 0.05  # Smallest radius of a landing, and smallest gap between two, that the mesh resolves.
_PER_DETAIL = 2  # Squares across that detail.
_ROUGHNESS = 0.005  # Share of it by which a landing's outline may stray from its circle.
_GRID_DIGITS = 6
_VANISHING = 1e-9

Triangle = tuple[Point, Point, Point]
Node = Point | int  # A corner of the mesh, or the number of a group of landings.
Links = dict[frozenset[Node], float]
Graph = dict[Node, dict[Node, float]]
Cuts = tuple[set[float], set[float]]  # Places of the upright and of the level lines that cut copper off.

_OUTSIDE: Point = (math.inf, math.inf)  # Stands for every corner on a cut.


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
    result = _within(margin, copper, groups, details, None)
    while result is None:
        margin *= 2
        result = _within(margin, copper, groups, details, _MOST_PARTS)
    return result


def _within(margin: float, copper: BaseGeometry, groups: list[list[Landing]], details: dict[Landing, float],
            most_parts: int | None) -> tuple[Matrix, Matrix] | None:
    """The same from the copper up to this distance from the landings, or None if copper outside could decide too much."""
    area, cuts = _around(copper, details, margin)
    parts = list(islice(_Squares(area, details).parts(), most_parts))
    if len(parts) == most_parts:
        raise ValueError(f"the return plane is too intricate to calculate: copper more than {margin / 2:.3g} mm from the "
                         f"connections could change its resistance by over {_OPEN_SHARE:.0%}")
    links = _links(_triangles(parts), groups)
    alone = _reduced(links, range(len(groups)))
    if not _is_connected(alone):
        if any(cuts):
            return None
        raise ValueError("the return plane has no copper between two of its connections")
    joined = _reduced(_with_joined_cuts(links, cuts), range(len(groups))) if any(cuts) else alone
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


def _with_joined_cuts(links: Links, cuts: Cuts) -> Links:
    """The same links with every corner on a cut as one."""
    upright, level = cuts

    def name(node: Node) -> Node:
        return _OUTSIDE if isinstance(node, tuple) and (node[0] in upright or node[1] in level) else node

    result: Links = {}
    for side, conductance in links.items():
        ends = frozenset(map(name, side))
        if len(ends) == 2:
            result[ends] = result.get(ends, 0.0) + conductance
    return result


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
        self._landings = [(Location(landing.at), landing.radius, detail / _PER_DETAIL) for landing, detail in details.items()]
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
        (i, j), half = corner, side // 2
        for quarter in ((i, j), (i + half, j), (i, j + half), (i + half, j + half)):
            yield from self._divide(copper.intersection(self._square(quarter, half)), quarter, half)

    def _needs_finer(self, copper: BaseGeometry, corner: tuple[int, int], side: int) -> bool:
        size, square = side * self._unit, self._square(corner, side)
        return (any(fine < size and square.distance(place) < radius + size for place, radius, fine in self._landings)
                or (size > _FINEST_MM and self._narrow[side].intersects(copper)))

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


def _links(triangles: Iterable[Triangle], groups: list[list[Landing]]) -> Links:
    """Conductance along every side of the mesh, from the cotangents of the angles that face it."""
    names: dict[Point, Node] = {}

    def name(point: Point) -> Node:
        if point not in names:
            names[point] = next((number for number, group in enumerate(groups) for landing in group
                                 if math.dist(point, landing.at) <= landing.radius * (1 + 1e-4)), point)
        return names[point]

    links: Links = {}
    for corners in triangles:
        (ax, ay), (bx, by), (cx, cy) = corners
        twice_area = abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay))
        if twice_area < _VANISHING:
            continue
        for turn in range(3):
            facing, one, other = corners[turn], corners[turn - 2], corners[turn - 1]
            cotangent = ((one[0] - facing[0]) * (other[0] - facing[0]) + (one[1] - facing[1]) * (other[1] - facing[1])) / twice_area
            side = frozenset((name(one), name(other)))
            if len(side) == 2:
                links[side] = links.get(side, 0.0) + cotangent / 2
    return {side: value for side, value in links.items() if abs(value) > _VANISHING}


def _reduced(links: Links, kept: Iterable[Node]) -> Graph:
    """Eliminate every other node, those with the fewest neighbours first (star-mesh transformation)."""
    graph: Graph = {node: {} for node in kept}
    for (one, other), conductance in links.items():
        graph.setdefault(one, {})[other] = graph.setdefault(other, {})[one] = conductance
    queue = [(len(ends), node) for node, ends in graph.items() if isinstance(node, tuple)]
    heapq.heapify(queue)
    while queue:
        size, node = heapq.heappop(queue)
        if node not in graph or size != len(graph[node]):
            continue
        ends = list(graph.pop(node).items())
        total = sum(conductance for _, conductance in ends)
        for position, (one, first) in enumerate(ends):
            row = graph[one]
            del row[node]
            for other, second in ends[position + 1:]:
                row[other] = graph[other][one] = row.get(other, 0.0) + first * second / total
        for neighbour, _ in ends:
            if isinstance(neighbour, tuple):
                heapq.heappush(queue, (len(graph[neighbour]), neighbour))
    return graph
