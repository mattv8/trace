"""What the edges and holes of a return plane do to the loops above it.

In cross-section, w = z + sqrt(z**2 - a**2) maps the space around a flat strip of copper onto that around a circle. This
solves a filament over a plane that ends at any distance to its left and right: its inductance, and the density and loss
of the crowded return current. A hole counts as a plane edge as long as the hole's largest extent: the current can
always take that detour, so the true loop is smaller.

Filaments across a wide track share these effects. An added energy is a positive form of the current, so the squared
mean of the filaments' roots is never below the value for the whole track (Cauchy and Schwarz).
"""

import cmath
import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cached_property

from shapely import STRtree, affinity
from shapely.geometry import LineString, Polygon
from shapely.geometry import Point as Location
from shapely.geometry.base import BaseGeometry
from shapely.prepared import prep

from .kicad import Point
from .lines import MU0, plane_loss
from .returns import Plane
from .sheet import Landing

_HOLE_REACH = 3.0  # Plane heights beside a track within which a hole's own allowance counts.
_EDGE_REACH = 6.0  # Within which the end of the copper matters. Beyond, it adds less than 1 %.
_ENDLESS = 1e3  # Plane heights that stand for a plane without an end.
_SAMPLE_MM = 0.25
_FLAT = 0.5  # Width over height up to which a track acts as one filament.
_GAUSS = ((-math.sqrt(0.6) / 2, 5 / 18), (0.0, 8 / 18), (math.sqrt(0.6) / 2, 5 / 18))


def edge_allowance(height: float, distance: float, extent: float) -> float:
    """H that a straight plane edge adds along `extent` mm of a filament. `distance` is negative beyond the edge."""
    return -MU0 / (2 * math.pi) * extent * 1e-3 * math.log(math.cos(math.atan2(height, distance) / 2))


def strip_inductance(left: float, right: float, height: float) -> float:
    """H/m that a filament gains because the plane ends `left` and `right` of it. Negative distances lie beyond an end."""
    half, place = (left + right) / 2, complex((left - right) / 2, height)
    root = cmath.sqrt(place**2 - half**2)
    radius = max(abs(place + root), abs(place - root))
    return MU0 / (2 * math.pi) * math.log((radius**2 - half**2) * abs(root) / (half * radius * 2 * height))


def strip_loss(left: float, right: float, height: float, rounding: float) -> float:
    """Loss of the same return current in squares per mm of filament: the integral of its squared density.

    Along x the density is Re(s / (z - x)) / (pi sqrt(a**2 - x**2)), which partial fractions integrate. An ideal edge
    would carry infinite density. Real copper rounds it off, here within `rounding` mm.
    """
    half = (left + right) / 2
    place, end = complex((left - right) / 2, height) / half, 1 - min(rounding / half, 0.5)
    square, edges = place * place - 1, math.log((1 + end) / (1 - end))
    passing = cmath.log(place - end) - cmath.log(place + end)
    near, far = 0.5 / (place - 1) ** 2, 0.5 / (place + 1) ** 2
    own = (near + far) * edges + (near - far) * passing - (1 / (place - end) - 1 / (place + end)) / square
    paired = (abs(near) + abs(far)) * edges + 2 * (passing / (square * (place.conjugate() - place))).real
    return (abs(square) * paired + (square * own).real) / (2 * math.pi**2 * half)


@dataclass(frozen=True)
class Line:
    """Straight current above or below a plane: a track, or the span of a component. `height` is positive above."""

    path: LineString
    height: float
    width: float

    @property
    def offsets(self) -> tuple[tuple[float, float], ...]:
        """Positions of filaments across the width, with their shares of the current."""
        if self.width <= _FLAT * abs(self.height):
            return ((0.0, 1.0),)
        return tuple((position * self.width, share) for position, share in _GAUSS)

    @cached_property
    def across(self) -> Point:
        """Unit vector to the right of the current."""
        (ax, ay), (bx, by) = self.path.coords
        return (by - ay) / self.path.length, (ax - bx) / self.path.length

    @property
    def reach(self) -> float:
        """Distance in mm from its middle within which missing copper matters."""
        return _EDGE_REACH * abs(self.height) + self.width / 2

    def shared(self, values: Iterable[float]) -> float:
        """Upper bound for the whole width from a positive quantity of every filament."""
        return sum(share * math.sqrt(max(value, 0.0)) for (_, share), value in zip(self.offsets, values)) ** 2


@dataclass(frozen=True)
class Route:
    """Tracks, and spans of components, that carry the same current. `beside` holds what edges add to each of them, in H."""

    tracks: list[Line] = field(default_factory=list)
    spans: list[Line] = field(default_factory=list)
    beside: list[tuple[Line, float]] = field(default_factory=list)


@dataclass(frozen=True)
class Beside:
    """H that the ends of the plane beside a line add, and the loss of its return current in squares."""

    added: float
    squares: float


@dataclass(frozen=True)
class _Hole:
    outline: Polygon
    extent: float
    own: bool


@dataclass(frozen=True)
class _Copper:
    """Copper across a line: how far it reaches to either side, and whether it ends there at a hole."""

    left: float
    right: float
    left_hole: bool = False
    right_hole: bool = False


class Voids:
    """The missing copper of one plane, for any current beside it. The net itself `drops` through some of its holes."""

    def __init__(self, plane: Plane, drops: Iterable[Point], thickness: float):
        self._copper, self._border = plane.copper, plane.copper.exterior
        self._filled, self._rounding = Polygon(self._border), thickness / 10
        self._solid, self._outline = prep(plane.copper), prep(self._filled)
        places = [Location(drop) for drop in drops]
        self._holes = [_Hole(outline, _extent(ring), any(outline.contains(place) for place in places))
                       for ring in plane.copper.interiors for outline in [Polygon(ring)]]
        self._places = STRtree([hole.outline for hole in self._holes])

    def refuse_gaps(self, path: tuple[Point, ...], landing: Landing, name: str) -> None:
        """A return may overhang the plane's border. A notch across it would send the current around the notch."""
        if len(set(path)) < 2:
            return
        filled = self._filled.union(Location(landing.at).buffer(landing.reach)).buffer(1e-3)
        outside = LineString(path).difference(filled)
        for part in getattr(outside, "geoms", [outside]):
            if not part.is_empty and not filled.buffer(1e-3).covers(LineString([part.coords[0], part.coords[-1]])):
                x, y = part.interpolate(0.5, normalized=True).coords[0]
                raise ValueError(f"the return plane has a gap under {name} near ({x:.4g}, {y:.4g})")

    def beside(self, line: Line) -> Beside:
        """What the plane's border and channels between its holes do along a line."""
        height, wide, reach = abs(line.height), plane_loss(line.width, abs(line.height), 1.0) * 1e-3, line.reach
        corridor = line.path.buffer(1.01 * reach, cap_style="flat")  # Its sides must not look like ends of the copper.
        if self._solid.contains(corridor):
            return Beside(0.0, wide * line.path.length)
        local = self._copper.intersection(corridor)
        count = max(1, math.ceil(line.path.length / _SAMPLE_MM))
        step = line.path.length / count
        added = squares = 0.0
        for index in range(count):
            place = line.path.interpolate((index + 0.5) * step)
            copper = self._across(local, place, line.across, reach) if self._outline.covers(place) else self._beyond(place)
            if copper is None:
                squares += wide * step
                continue
            sides = [(copper.left + offset, copper.right - offset) for offset, _ in line.offsets]
            both = line.shared(strip_inductance(left, right, height) for left, right in sides) * step * 1e-3
            added += max(0.0, both - self._known(line, copper, sides, step))
            alone = 1 / (2 * math.pi * height)
            crowded = line.shared(strip_loss(left, right, height, self._rounding) - alone for left, right in sides)
            # No current loses less than one that fills the copper evenly.
            squares += max(wide + crowded, 1 / (copper.left + copper.right)) * step
        return Beside(added, squares)

    def holes(self, tracks: list[Line], spans: list[Line]) -> float:
        """Upper allowance in H for the holes near a loop's tracks and under the components it passes."""
        near = {index for line in tracks for index in self._places.query(line.path, "dwithin", _hole_reach(line))}
        near |= {index for span in spans for index in self._places.query(span.path, "intersects")}
        return sum(_allowance(self._holes[index], *([line for line in lines if (line.height > 0) == above] for lines in (tracks, spans)))
                   for index in sorted(near) for above in (True, False))

    def allowances(self, routes: list[Route]) -> list[float]:
        """For every current x a factor h in H, so that Σ h x² is at least what holes and edges add to all of them together.

        The allowance for a hole has room for currents that pass it side by side. That for an edge is nearly exact. If an
        edge adds h to each current alone, it adds at most (Σ √h x)² <= Σ √h · Σ √h x² to all.
        """
        return [self.holes(route.tracks, route.spans) + sum(
            math.sqrt(added) * sum(math.sqrt(_beside_the_same(line, other)) for other in routes if other is not route) + added
            for line, added in route.beside if added) for route in routes]

    def _known(self, line: Line, copper: _Copper, sides: list[tuple[float, float]], step: float) -> float:
        """The part of a strip's inductance that the allowance of a hole at its end contains."""
        height = abs(line.height)
        return sum(line.shared(edge_allowance(height, side[end], step) for side in sides)
                   for end, is_hole in enumerate((copper.left_hole, copper.right_hole))
                   if is_hole and (copper.left, copper.right)[end] < _HOLE_REACH * height)

    def _across(self, local: BaseGeometry, place: Location, across: Point, reach: float) -> _Copper | None:
        """The copper under a place in the plane, or None over a hole."""
        if not local.covers(place):
            return None
        ends = []
        for sign in (-1, 1):
            dx, dy = (sign * value for value in across)
            missing = LineString([place, (place.x + dx * reach, place.y + dy * reach)]).difference(local)
            if missing.is_empty:
                ends.append((_ENDLESS * reach, False))
                continue
            gap = place.distance(missing)
            ends.append((gap, self._border.distance(Location(place.x + dx * gap, place.y + dy * gap)) > 1e-6))
        (left, left_hole), (right, right_hole) = ends
        return _Copper(left, right, left_hole, right_hole)

    def _beyond(self, place: Location) -> _Copper:
        """The plane as seen from outside its border."""
        gap = place.distance(self._border)
        return _Copper(-gap, _ENDLESS * max(gap, 1.0))


def _beside_the_same(line: Line, route: Route) -> float:
    """What the edge beside a line adds to another route on the same length."""
    return line.path.length * max((added / other.path.length for other, added in route.beside
                                   if line.path.distance(other.path) < line.reach + other.reach), default=0.0)


def _allowance(hole: _Hole, tracks: list[Line], spans: list[Line]) -> float:
    """A detour around the hole where current crosses it, or edges beside it.

    Where the net itself passes through a hole, each of its tracks there ends halfway across.
    """
    def detour(line: Line) -> float:
        return edge_allowance(abs(line.height), -hole.extent / 2, hole.extent)

    across, beside = [], 0.0
    for line in tracks:
        value = _passing(hole, line, detour(line))
        if line.path.intersects(hole.outline):
            across.append(value)
        else:
            beside += value
    if hole.own:
        crossing = min(1.0, len(across) / 2) * max(across, default=0.0)
    else:
        crossing = max([*across, *(detour(span) for span in spans if span.path.intersects(hole.outline))], default=0.0)
    return max(crossing, min(beside, max(map(detour, tracks), default=0.0)))


def _hole_reach(line: Line) -> float:
    return _HOLE_REACH * abs(line.height) + line.width / 2


def _passing(hole: _Hole, line: Line, detour: float) -> float:
    """H that a hole adds to one line: all of its detour for filaments across the hole, an edge for those beside it."""
    height = abs(line.height)
    if line.path.distance(hole.outline) >= _hole_reach(line):
        return 0.0
    values = []
    for offset, _ in line.offsets:
        distance = affinity.translate(line.path, *(offset * value for value in line.across)).distance(hole.outline)
        near = edge_allowance(height, distance, hole.extent) if distance < _HOLE_REACH * height else 0.0
        values.append(near if distance else detour)
    return line.shared(values)


def _extent(ring: BaseGeometry) -> float:
    """Diagonal of the smallest rectangle around a hole."""
    corners = list(ring.minimum_rotated_rectangle.exterior.coords)
    return math.dist(corners[0], corners[2])
