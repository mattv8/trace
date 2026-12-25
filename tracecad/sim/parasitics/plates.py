"""The most capacitance that a net over a plane can have while all other copper is grounded.

Nothing here is averaged along a track. The net's copper on one layer is one shape. What lies next above and below cuts it
into plates, and every plate counts with its own area and distance. The field at the outline of every piece comes on top, and
then what copper beside it adds.
"""

import math
from dataclasses import dataclass

import shapely
from shapely.geometry import Point as Location
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .kicad import widened
from .layout import Layout, Track
from .lines import EPS0
from .neighbours import Neighbours
from .returns import REACH, Plane

_ON_OUTLINE_MM = 1e-4
_SAMPLE_MM = 0.25
_NOTHING = shapely.Point()


@dataclass(frozen=True)
class _Piece:
    """A track, pad or ring on one layer, with the strip that stands for it and the length of its outline in mm."""

    area: BaseGeometry
    strip: Track
    outline: float


class Plates:
    """Capacitance in F between the copper of a net and everything else."""

    def __init__(self, layout: Layout, net: str, plane: Plane, neighbours: Neighbours):
        self._stack, self._plane, self._neighbours = layout.stack, plane, neighbours
        self._pieces: dict[str, list[_Piece]] = {}
        for piece in _pieces(layout, net):
            self._pieces.setdefault(piece.strip.layer, []).append(piece)
        self._shapes = {layer: unary_union([shape.area for shape in layout.copper if (shape.net, shape.layer) == (net, layer)]
                                           + [piece.area for piece in pieces]) for layer, pieces in self._pieces.items()}
        grounded: dict[str, list[BaseGeometry]] = {}
        for shape in (*layout.copper, *layout.fills):
            if shape.net != net:
                grounded.setdefault(shape.layer, []).append(shape.area)
        self._grounded = {layer: unary_union(areas) for layer, areas in grounded.items() if layer != plane.layer}

    def most(self) -> float:
        return sum(self._between_faces(layer) + sum(map(self._around, pieces)) for layer, pieces in self._pieces.items())

    def _between_faces(self, layer: str) -> float:
        """Every part of the net's copper against the first grounded copper above it and below it.

        That copper counts one distance beyond its outline, which is more than the field at its edges holds.
        """
        total = 0.0
        for others in self._outwards(layer):
            left = self._shapes[layer]
            for other in others:
                gap, per_area = self._apart(layer, other)
                if other == self._plane.layer:
                    total += per_area * left.area  # As if it had no holes, so nothing behind it counts.
                    break
                if other in self._grounded:
                    covered = left.intersection(self._grounded[other].buffer(gap))
                    total += per_area * covered.area
                    left = left.difference(covered)
        return total

    def _outwards(self, layer: str) -> tuple[list[str], list[str]]:
        """The copper layers above and below one, each from the nearest on."""
        names = self._stack.names
        index = names.index(layer)
        return names[:index][::-1], names[index + 1:]

    def _apart(self, layer: str, other: str) -> tuple[float, float]:
        """Distance between the faces of two layers in mm, and F per mm2 of plates on them."""
        side = self._stack.side(layer, self._stack.names.index(other) > self._stack.names.index(layer), other)
        return side.depth, EPS0 * 1e-3 / sum(thickness / permittivity for thickness, permittivity in side.layers)

    def _around(self, piece: _Piece) -> float:
        """The field at the free part of a piece's outline, and what copper beside it adds."""
        layer = piece.strip.layer
        if layer == self._plane.layer:
            return 0.0  # A ring in a hole of the plane.
        free = self._shapes[layer].boundary.intersection(piece.area.buffer(_ON_OUTLINE_MM))
        return max(self._edge(piece, free.length, *sheets) for sheets in self._sheets(piece)) + self._beside(piece, free)

    def _beside(self, piece: _Piece, free: BaseGeometry) -> float:
        """What other copper adds from beside, by its distance from every stretch of the free outline."""
        layer, width = piece.strip.layer, piece.strip.width
        count = math.ceil(free.length / _SAMPLE_MM)
        if not count:
            return 0.0
        places = shapely.line_interpolate_point(shapely.line_merge(free), [(k + 0.5) / count for k in range(count)], normalized=True)
        alone, longer = self._neighbours.line(layer, width, self._plane.layer, None).capacitance() * 1e-3, 0.0
        for other in self._neighbours.levels(layer):
            near = self._grounded.get(other, _NOTHING).intersection(piece.area.buffer(REACH * self._height(layer)))
            if not near.is_empty:
                distances = shapely.distance(places, near)
                longer += sum(self._neighbours.added_beside(layer, width, other, float(distance)) for distance in distances
                              if other == layer or distance > 0) * free.length / count
        return alone * longer

    def _height(self, layer: str) -> float:
        return abs(self._plane.depth - self._stack.middle(layer))

    def _edge(self, piece: _Piece, exposed: float, towards: str, away: str | None) -> float:
        """What a strip between these sheets holds beyond its plates, for the free part of its outline."""
        strip = piece.strip
        line = self._neighbours.line(strip.layer, strip.width, towards, away)
        plates = strip.width * sum(self._apart(strip.layer, sheet)[1] for sheet in (towards, away) if sheet)
        per_metre = line.capacitance() * 1e-3
        along = (per_metre - plates) / 2
        whole = per_metre * (strip.length + 2 * line.end_extension()) - plates * strip.length
        return along * exposed + max(0.0, whole - along * piece.outline) * min(1.0, exposed / piece.outline)

    def _sheets(self, piece: _Piece) -> list[tuple[str, str | None]]:
        """The plane and every layer with grounded copper nearby, as sheets under and over a piece."""
        layer = piece.strip.layer
        reach = REACH * self._height(layer)
        near = [other for other, area in self._grounded.items() if other != layer and shapely.dwithin(area, piece.area, reach)]
        above, below = ([other for other in others if other in near] for others in self._outwards(layer))
        between, beyond = (below, above) if self._stack.middle(layer) < self._plane.depth else (above, below)
        order = self._stack.names.index
        between = [other for other in between if (order(other) - order(self._plane.layer)) * (order(layer) - order(self._plane.layer)) > 0]
        return [(towards, away) for towards in (self._plane.layer, *between) for away in (None, *beyond)]


def _pieces(layout: Layout, net: str) -> list[_Piece]:
    found = [_Piece(widened(track.line, track.width / 2), track, 2 * track.length + math.pi * track.width) for track in layout.tracks(net)]
    for pad in layout.distinct_pads(net).values():
        start, end = pad.middle_line
        found += [_Piece(pad.shape, Track(start, end, layer, pad.sides[1]), 2 * sum(pad.sides)) for layer in pad.layers]
    for via in layout.vias(net):
        side = via.size * math.sqrt(math.pi) / 2
        start, end = ((via.at[0] + sign * side / 2, via.at[1]) for sign in (-1, 1))
        found += [_Piece(widened(Location(via.at), via.size / 2), Track(start, end, layer, side), 4 * side) for layer in via.layers]
    return found
