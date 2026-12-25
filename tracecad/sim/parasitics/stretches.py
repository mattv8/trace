"""How much room the current of a track really has: the net's copper on one layer is one shape.

More copper only lowers resistance and inductance (Rayleigh), so the lower ends of the ranges have to allow for it. Pads and
rings count as ideal for the resistance, and as wide as they are for the inductance. Where copper goes on beyond the side
of a track, at a turn, at a branch or in the end of a wider track, the track counts as wider by twice the length of that
opening, and by more if the opening is longer than the track is wide. On a raster this holds for turns of 15 to 150 degrees,
branches at any angle and tracks of different width. For copper that carries no current, already pi / 8 instead of 2 is a
strict bound (Dirichlet's principle in the half plane).
"""

import math
from itertools import pairwise
from typing import NamedTuple

from shapely.geometry import LineString, Polygon
from shapely.geometry import Point as Location
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .kicad import Point, widened
from .layout import Layout, Track

_SHORTEST_MM = 1e-6
_BESIDE_MM = 1e-3  # Beyond the rounding of a track's own outline.
_SAME_LINE_MM = 1e-4
_FAR_MM = 1e3
_LONG_OPENING = 1.5  # In widths of the track.
_SHARP = 10.0
_STATIONS = 4  # Per width of a track.
_LEAST_SHARE = 1e-6
_STEPS_PER_MM = 1000  # Widths round up to whole micrometres, so that equal ones are recognised.


class Stretch(NamedTuple):
    """A part of a track with the width that its current can use, and whether it lies in a pad or ring."""

    track: Track
    in_land: bool


class Room:
    """The copper of one net, seen from its tracks."""

    def __init__(self, layout: Layout, net: str):
        self._lands, self._copper = layout.lands(net), layout.joined(net)
        lines: dict[str, list[LineString]] = {}
        for track in layout.tracks(net):
            lines.setdefault(track.layer, []).append(track.line)
        self._lines = {layer: unary_union(found) for layer, found in lines.items()}

    def stretches(self, track: Track) -> list[Stretch]:
        inside = [found for land in self._lands.get(track.layer, ()) for found in self._within(track, land)]
        beside = [opening for side in (1.0, -1.0) for opening in self._openings(track, side)]
        cuts = {0.0, track.length, *(place for start, end, _ in (*inside, *beside) for place in (start, end))}
        result = []
        for start, end in pairwise(sorted(place for place in cuts if 0 <= place <= track.length)):
            if end - start > _SHORTEST_MM:
                middle, width = (start + end) / 2, track.width
                sides = [across for first, last, across in inside if first < middle < last]
                if sides:
                    width = max(width, max(high for _, high in sides) - min(low for low, _ in sides))
                else:
                    width += sum(_spreading(long, track.width) for first, last, long in beside if first < middle < last)
                ends = (_place(track, along, 0.0) for along in (start, end))
                result.append(Stretch(Track(next(ends), next(ends), track.layer, _rounded_up(width, track.width)), bool(sides)))
        return result

    def least_resistance(self, track: Track) -> float:
        """The resistance of a track with all this room, as a share of that of the track alone."""
        return sum(part.length * track.width / part.width for part, in_land in self.stretches(track) if not in_land) / track.length

    def _within(self, track: Track, land: BaseGeometry) -> list[tuple[float, float, tuple[float, float]]]:
        """Where a track lies in a pad or ring, and how far that reaches to both sides."""
        across = [_seen(track, point)[1] for point in land.exterior.coords]
        return [(start, end, (min(across), max(across))) for start, end in _covered(track, track.line, land)]

    def _openings(self, track: Track, side: float) -> list[tuple[float, float, float]]:
        """Where the net's copper goes on beyond one side of a track, with the length of the whole opening along the straight
        line of which the track is a part."""
        first, last = self._straight(track)
        aside = side * (track.width / 2 + _BESIDE_MM)
        line = LineString([_place(track, along, aside) for along in (first, last)])
        return [(start, end, end - start) for start, end in _covered(track, line, self._copper[track.layer])]

    def _straight(self, track: Track) -> tuple[float, float]:
        """How far tracks of the net go on in the same straight line, before and behind this one."""
        line = LineString([_place(track, along, 0.0) for along in (-_FAR_MM, track.length + _FAR_MM)])
        first, last = 0.0, track.length
        for start, end in sorted(_covered(track, line.buffer(_SAME_LINE_MM), self._lines[track.layer])):
            if start <= last + _SAME_LINE_MM and end >= first - _SAME_LINE_MM:
                first, last = min(first, start), max(last, end)
        return first, last


def covered_twice(tracks: list[Track]) -> list[float]:
    """By how much the resistance of every track rises if copper under several of them belongs to the widest alone.

    Close to an end, tracks always meet. There they do not count.
    """
    result, wider = [1.0] * len(tracks), []
    for index in sorted(range(len(tracks)), key=lambda index: -tracks[index].width):
        track = tracks[index]
        strip = widened(track.line, track.width / 2)
        others = [other for other in wider if other.layer == track.layer and strip.intersects(widened(other.line, other.width / 2))]
        wider.append(track)
        if others:
            reach = (track.width + max(other.width for other in others)) / 2
            meeting = unary_union([Location(end).buffer(reach) for end in (track.start, track.end)])
            covered = unary_union([widened(other.line, other.width / 2) for other in others]).difference(meeting)
            result[index] = _narrowed(track, covered)
    return result


def _narrowed(track: Track, covered: BaseGeometry) -> float:
    """Resistance of what is left of a track beside other copper, against that of the whole track."""
    count, half = math.ceil(track.length / track.width * _STATIONS), track.width / 2
    places = [track.length * place / count for place in range(count + 1)]
    cells = [Polygon([_place(track, *corner) for corner in ((start, -half), (end, -half), (end, half), (start, half))])
             for start, end in pairwise(places)]
    left = [cell.difference(covered).area / cell.area for cell in cells]
    return sum(1 / max(share, _LEAST_SHARE) for share in left) / count


def _spreading(opening: float, width: float) -> float:
    """Width in mm that a track gains from an opening in its side. Where it is long, two tracks meet at a sharp angle, and
    current crosses from one to the other long before their common end."""
    return 2 * opening * (1 + _SHARP * max(0.0, opening / width - _LONG_OPENING))


def _rounded_up(width: float, least: float) -> float:
    return max(least, math.ceil(width * _STEPS_PER_MM - 1e-6) / _STEPS_PER_MM)


def _covered(track: Track, one: BaseGeometry, other: BaseGeometry) -> list[tuple[float, float]]:
    """Where a line and some copper cover each other, by the distance along the track."""
    both = one.intersection(other)
    pieces = (piece for piece in getattr(both, "geoms", [both]) if piece.length > _SHORTEST_MM)
    places = ([_seen(track, point)[0] for point in piece.coords] for piece in pieces)
    return [(min(along), max(along)) for along in places]


def _seen(track: Track, point: Point) -> tuple[float, float]:
    """A point by its distance along a track from the start, and to the left."""
    (ax, ay), (bx, by), (x, y) = track.start, track.end, point
    cosine, sine = (bx - ax) / track.length, (by - ay) / track.length
    return (x - ax) * cosine + (y - ay) * sine, (y - ay) * cosine - (x - ax) * sine


def _place(track: Track, along: float, aside: float) -> Point:
    (ax, ay), (bx, by) = track.start, track.end
    cosine, sine = (bx - ax) / track.length, (by - ay) / track.length
    return ax + along * cosine - aside * sine, ay + along * sine + aside * cosine
