"""Direct-current resistance of a filled plane between the places where return current enters it.

Linear finite elements on squares clipped to the copper, finer where copper is narrower than a square and around every
landing. They are exact for uniform flow in any direction. Elsewhere they give a little too low a resistance, never too
high: the true potential dissipates least of all, and the elements can only approach it (Dirichlet's principle).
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
from .linear import Matrix, solve

_CELLS = 1000
_FINEST_MM = 0.1
_NARROW = 2.0  # Squares divide where the copper is less than this many of them wide.
_SLIVER = 0.01  # Share of a square below which copper is too thin to matter for its size.
_LEAST_MARGIN_MM = 5.0
_GRID_DIGITS = 6
_VANISHING = 1e-9

Triangle = tuple[Point, Point, Point]
Node = Point | int  # A corner of the mesh, or the number of a landing.
Graph = dict[Node, dict[Node, float]]


@dataclass(frozen=True)
class Landing:
    """A barrel or pad that feeds the plane. The sheet begins at `radius`, and its own copper reaches to `reach`."""

    at: Point
    radius: float
    reach: float


def sheet_resistance(copper: BaseGeometry, landings: Iterable[Landing], sheet_ohm: float) -> Matrix:
    """Ohm of the loops that enter the plane at each later landing and leave it at the first one."""
    order = list(landings)
    distinct = list(dict.fromkeys(order))
    network = _between(copper, distinct) if len(distinct) > 1 else {}
    others = range(1, len(distinct))
    grounded = [[sum(network[one].values()) if one == other else -network[one].get(other, 0.0) for other in others]
                for one in others]
    voltages = solve(grounded, [[float(one == other) for one in others] for other in others])

    def squares(one: Landing, other: Landing) -> float:
        first, second = distinct.index(one), distinct.index(other)
        return voltages[first - 1][second - 1] if first and second else 0.0

    return [[sheet_ohm * squares(one, other) for other in order[1:]] for one in order[1:]]


def _between(copper: BaseGeometry, landings: list[Landing]) -> Graph:
    """Conductances in squares between the landings alone."""
    places = [Location(landing.at) for landing in landings]
    copper = unary_union([copper, *(place.buffer(landing.reach) for place, landing in zip(places, landings))])
    copper = copper.difference(unary_union([place.buffer(landing.radius, quad_segs=4)
                                            for place, landing in zip(places, landings)]))
    # Current far from the landings is small. Leaving that copper out only adds resistance.
    for area in (copper.intersection(_around(landings)), copper):
        if area.is_empty:
            break
        network = _reduced(_links(_triangles(_Squares(area, landings).parts()), landings), range(len(landings)))
        if all(network[0].get(other) for other in range(1, len(landings))):
            return network
    raise ValueError("the return plane has no copper between two of its connections")


def _around(landings: list[Landing]) -> BaseGeometry:
    xs, ys = zip(*(landing.at for landing in landings))
    margin = max(_LEAST_MARGIN_MM, 2 * math.hypot(max(xs) - min(xs), max(ys) - min(ys)))
    return box(min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin)


class _Squares:
    """Copper divided along a quadtree. All corners lie on one lattice, so that neighbours share them exactly."""

    def __init__(self, copper: BaseGeometry, landings: list[Landing]):
        x0, y0, x1, y1 = copper.bounds
        coarse = max(_FINEST_MM, math.sqrt((x1 - x0) * (y1 - y0) / _CELLS))
        levels = math.ceil(math.log2(coarse / _FINEST_MM))
        self._copper, self._origin, self._unit = copper, (math.floor(x0), math.floor(y0)), round(coarse / 2**levels, 5)
        self._landings = [(Location(landing.at), landing.radius) for landing in landings]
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
        return (any(radius < size and square.distance(place) < size for place, radius in self._landings)
                or self._narrow[side].intersects(copper))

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
    for mesh in shapely.constrained_delaunay_triangles(polygons):
        for triangle in mesh.geoms:
            first, second, third, _ = triangle.exterior.coords
            yield first, second, third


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


def _links(triangles: Iterable[Triangle], landings: list[Landing]) -> dict[frozenset[Node], float]:
    """Conductance along every side of the mesh, from the cotangents of the angles that face it."""
    names: dict[Point, Node] = {}

    def name(point: Point) -> Node:
        if point not in names:
            names[point] = next((number for number, landing in enumerate(landings)
                                 if math.dist(point, landing.at) <= landing.radius * (1 + 1e-4)), point)
        return names[point]

    links: dict[frozenset[Node], float] = {}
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


def _reduced(links: dict[frozenset[Node], float], kept: Iterable[Node]) -> Graph:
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
