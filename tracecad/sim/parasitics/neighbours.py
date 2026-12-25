"""What the copper of other nets could take from a route over a plane if every piece of it were a closed turn.

A closed turn keeps its flux, so in cross-section it acts like the plane. The reciprocal of an inductance is then a
capacitance in air with this copper grounded. More grounded copper never lowers it, and what separate pieces add to it is
never more than the sum of what each adds alone.

Copper counts along the length for which it lies under, over or beside a track, and no further. In space, 60 closed turns
of 0.5 to 14 mm between, beside and beyond a track over a meshed plane took at most 1.00 times what this allows them.
What stands above that is the general margin of 3 % on inductance.
"""

import math
from collections.abc import Iterator
from dataclasses import replace
from functools import cache
from typing import NamedTuple

import shapely
from shapely import affinity
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .layout import Hole, Layout, Track
from .lines import MU0, CrossSection, plane_loss, shared_over_plane, taken_beside
from .pairs import loss_beside_turn
from .partial import Piece, mutual
from .returns import REACH, Plane
from .stretches import Room, Stretch

_SAMPLE_MM = 0.25
_SHOWN_HOLES = 3
_WIDEST_ROOM = 200  # In heights over the plane.
_STEPS_PER_MM = 1000  # Distances round down to whole micrometres, so that equal sections are recognised.
# Current of a thin strip far from other copper gathers at its edges like this, in half widths.
_ACROSS = tuple(math.cos((2 * k + 1) * math.pi / 8) for k in range(4))


def _counted(in_land: bool) -> float:
    """Where a component touches a pad all over, current builds up evenly on the way to the middle. The square of a rising
    current is on average a third of its last value: of the way from the edge to the middle, two thirds are left."""
    return 2 / 3 if in_land else 1.0


class Section(NamedTuple):
    """The copper around a track at one place.

    The nearest layers with copper under or over the track, as seen from it, count as closed sheets. On other layers the
    copper begins at some distance beside the track.
    """

    towards: str
    away: str | None
    beside: tuple[tuple[str, float], ...]


class Neighbours:
    """Other nets' copper on the same side of the plane as each track."""

    def __init__(self, layout: Layout, net: str, plane: Plane, highest_hz: float):
        self._stack, self._plane, self._highest_hz = layout.stack, plane, highest_hz
        self._own, self._others = ([shape for shape in layout.copper if (shape.net == net) == own] for own in (True, False))
        self._holes = [hole for hole in layout.plated if hole.net != net]
        self._room = layout.once(Room, net)
        # Most tracks share their width and the copper around them.
        for method in (self._area, self._clearance, self._stretches, self._sections, self.taken_from_track, self.line, self._least, self._loss):
            setattr(self, method.__name__, cache(method))

    def surface_inductance(self, track: Track) -> float:
        """H/m of a track without other copper, with all current on its surfaces."""
        return self.line(track.layer, track.width, self._plane.layer, None).surface_inductance()

    def spread(self, track: Track) -> float:
        """H that a track loses if its current spreads over all copper of its net."""
        kept = sum(self.surface_inductance(part) * part.length * _counted(in_land) for part, in_land in self._stretches(track))
        return max(0.0, self.surface_inductance(track) * track.length - kept) * 1e-3

    def taken_from_track(self, track: Track) -> float:
        """H that other nets' copper could take from a track, whose current spreads over all copper of its net."""
        total = 0.0
        for part, in_land in self._stretches(track):
            sections = self._sections(part, self._clearance(part.layer) if part.width > track.width else 0.0)
            least = sum(self._least(part.layer, part.width, section) for section in sections) / len(sections)
            # Rounding can turn no loss into a gain.
            total += max(0.0, self.surface_inductance(part) - least) * part.length * 1e-3 * _counted(in_land)
        return total

    def taken_from_via(self, barrel: Piece) -> float:
        """H that other plated holes, such as ground vias, could take from an upright piece of the route."""
        added = sum(1 / (1 - share) - 1 for share, _ in self._holes_beside(barrel))
        return self._over_plane(barrel, barrel) * (1 - 1 / (1 + added))

    def _holes_beside(self, barrel: Piece) -> list[tuple[float, Hole]]:
        """Other plated holes with the share of the barrel's inductance that each takes alone."""
        plane, own = self._plane.depth, self._over_plane(barrel, barrel)
        below = (barrel.start[2] + barrel.end[2]) / 2 > plane
        outer = (max if below else min)(map(self._stack.middle, self._stack.names))
        found = []
        for hole in self._holes:
            # Only what lies on the barrel's side of the plane shares its field. A hole in the same place is the route or its return.
            upper, lower = map(self._stack.middle, (hole.upper, hole.lower))
            upper, lower = (max(upper, plane), lower) if below else (upper, min(lower, plane))
            if upper < lower and _STEPS_PER_MM**-1 < math.dist(hole.at, barrel.start[:2]) <= REACH * abs(outer - plane):
                turn = Piece((*hole.at, upper), (*hole.at, lower), radius=(hole.drill + self._stack.via_plating_mm) / 2)
                found.append((self._over_plane(barrel, turn) ** 2 / self._over_plane(turn, turn) / own, hole))
        return found

    def strongest_holes(self, barrels: list[Piece]) -> str:
        """The nets and places of the holes that take most from these vias."""
        shares: dict[Hole, float] = {}
        for share, hole in (found for barrel in barrels for found in self._holes_beside(barrel)):
            shares[hole] = max(share, shares.get(hole, 0.0))
        ordered = sorted(shares, key=lambda hole: -shares[hole])
        shown = ", ".join(f"{hole.net or 'no net'} at ({hole.at[0]:g}, {hole.at[1]:g})" for hole in ordered[:_SHOWN_HOLES])
        more = len(ordered) - _SHOWN_HOLES
        return f"plated holes beside its vias: {shown}{f' and {more} more' if more > 0 else ''}"

    def _over_plane(self, one: Piece, other: Piece) -> float:
        return mutual(one, other) + mutual(one, other.mirrored(self._plane.depth))

    def added_beside(self, layer: str, width: float, other: str, distance: float) -> float:
        """What copper at this distance from one side of a track adds to the reciprocal of its inductance, which is its
        capacitance, against that of the track alone."""
        kept = 1 - self._taken(layer, width, other, distance) / self.line(layer, width, self._plane.layer, None).surface_inductance()
        return 1 / kept - 1 if kept > 0 else math.inf

    def added_loss(self, track: Track) -> float:
        """Ohm/m at the highest frequency, in the closed copper and in the track that it crowds, on average over the track."""
        narrowest = tuple((layer, self._narrowest(track, layer)) for layer in self.levels(track.layer))
        sections = self._sections(track, 0.0)
        return sum(self._loss(track.layer, track.width, section, narrowest) for section in sections) / len(sections)

    def thickness(self, layer: str) -> float:
        return self._stack.layers[layer][1]

    def longest_beside(self, tracks: list[Track]) -> str | None:
        """The net whose copper stays within one height of these tracks for the greatest length, with its layer."""
        lengths: dict[tuple[str, str], float] = {}
        for track in tracks:
            reach = abs(self._height(track.layer)) + track.width / 2
            levels, corridor = self.levels(track.layer), track.line.buffer(reach)
            near: dict[tuple[str, str], list[BaseGeometry]] = {}
            for shape in self._others:
                if shape.layer in levels and shape.area.intersects(corridor):
                    near.setdefault((shape.owner, shape.layer), []).append(shape.area)
            for place, areas in near.items():
                lengths[place] = lengths.get(place, 0.0) + track.line.intersection(unary_union(areas).buffer(reach)).length
        if not lengths:
            return None
        (owner, layer), length = max(lengths.items(), key=lambda item: item[1])
        return f"{owner} on {layer} within one height of it for {length:.1f} mm"

    def _loss(self, layer: str, width: float, section: Section, narrowest: tuple[tuple[str, float], ...]) -> float:
        alone, closed = (self.line(layer, width, *sheets) for sheets in ((self._plane.layer, None), (section.towards, section.away)))
        before, after = (line.skin_resistance(self._stack.resistivity_ohm_m, self._highest_hz) for line in (alone, closed))
        height, widths, added = self._height(layer), dict(narrowest), max(0.0, after - before)
        for other, share in self._returning(layer, section):
            # A narrow turn carries less than a sheet: at most the flux it can catch over its own inductance.
            narrow, apart = max(widths[other], 2 * self._stack.layers[other][1]), height - self._height(other)
            caught = min(alone.surface_inductance(), shared_over_plane(0.0, height, self._height(other)))
            carried = min(share, caught / self.line(other, narrow, self._plane.layer, None).surface_inductance())
            added += self._sheet_ohm(other) * (carried**2 / widths[other] * 1e3 + share**2 * plane_loss(width, abs(apart), 1.0))
        for other, distance in section.beside:
            if (other, distance) != (layer, 0.0):
                widest = max(widths[other], REACH * abs(height))
                squares = (loss_beside_turn(width, turn, distance + (width + turn) / 2, abs(height), abs(self._height(other)))
                           for turn in (widths[other], widest))
                added += max(map(self._sheet_ohm, (layer, other))) * max(squares)
        return added

    def _returning(self, layer: str, section: Section) -> Iterator[tuple[str, float]]:
        """The closed sheets under and over a track, each with the largest share of the return current that it can carry."""
        height = self._height(layer)
        below, above = (abs(height - self._height(sheet)) if sheet else math.inf for sheet in (section.towards, section.away))
        if section.towards != self._plane.layer:
            yield section.towards, above / (below + above) if section.away else 1.0
        if section.away:
            yield section.away, below / (below + above)

    def _sheet_ohm(self, layer: str) -> float:
        """Resistance of a square of copper whose current keeps to one face."""
        thin = self._stack.resistivity_ohm_m / (self._stack.layers[layer][1] * 1e-3)
        return math.hypot(thin, math.sqrt(math.pi * self._highest_hz * MU0 * self._stack.resistivity_ohm_m))

    def _narrowest(self, track: Track, layer: str) -> float:
        """Width of the narrowest copper near a track: the area of every piece over its longest extent."""
        height = abs(self._height(track.layer))
        near = shapely.box(*track.line.buffer(REACH * height + track.width / 2).bounds)
        return min((shape.area.area / (2 * float(shapely.minimum_bounding_radius(shape.area))) for shape in self._others
                    if shape.layer == layer and shape.area.intersects(near)), default=math.inf)

    def _least(self, layer: str, width: float, section: Section) -> float:
        added = self._added(layer, width, section)
        free, closed = (self.line(layer, width, *sheets).surface_inductance()
                        for sheets in ((self._plane.layer, None), (section.towards, section.away)))
        return 1 / (1 / closed + added / free)

    def _added(self, layer: str, width: float, section: Section) -> float:
        """What copper beside the track adds to the reciprocal of its inductance, against that of the track alone."""
        if (layer, 0.0) in section.beside:
            return math.inf  # Other copper of the same net beside a return track carries its current just as well.
        return sum(self.added_beside(layer, width, other, distance) for other, distance in section.beside)

    def _taken(self, layer: str, width: float, other: str, distance: float) -> float:
        """H/m that copper on one level takes at most, from this distance beside the track on."""
        height, level = abs(self._height(layer)), abs(self._height(other))
        taken = sum(taken_beside(distance + width / 2 * (1 - place), height, level) for place in _ACROSS) / len(_ACROSS)
        if other == layer:
            return taken
        closed = (other, None) if level < height else (self._plane.layer, other)
        free, least = (self.line(layer, width, *sheets).surface_inductance() for sheets in ((self._plane.layer, None), closed))
        return min(taken, free - least)

    def line(self, layer: str, width: float, towards: str, away: str | None) -> CrossSection:
        """A track between two layers as sheets, or with nothing on the side away from the plane."""
        downwards = self._height(layer) > 0
        return CrossSection(width, self._stack.layers[layer][1], self._stack.side(layer, downwards, towards),
                            self._stack.side(layer, not downwards, away))

    def _height(self, layer: str) -> float:
        return self._plane.depth - self._stack.middle(layer)

    def _stretches(self, track: Track) -> list[Stretch]:
        """Beyond 200 heights over the plane, more width changes next to nothing and only makes the calculation long."""
        widest = max(track.width, _WIDEST_ROOM * abs(self._height(track.layer)))
        return [part if part.in_land else part._replace(track=replace(part.track, width=min(part.track.width, widest)))
                for part in self._room.stretches(track)]

    def _clearance(self, layer: str) -> float:
        """Least distance between the net and other copper on one layer."""
        own = unary_union([shape.area for shape in self._own if shape.layer == layer])
        return math.floor(own.distance(self._area(layer)) * _STEPS_PER_MM) / _STEPS_PER_MM if self._area(layer) else 0.0

    def _sections(self, track: Track, clearance: float) -> tuple[Section, ...]:
        """The surroundings at evenly spaced places along the track. Other copper on its layer is at least the clearance away."""
        height, half = abs(self._height(track.layer)), track.width / 2
        reach = REACH * height + half
        around = {layer: self._in_frame(track, layer, reach) for layer in self.levels(track.layer)}
        count, result = max(1, math.ceil(track.length / _SAMPLE_MM)), []
        for index in range(count):
            start, end = (track.length * place / count for place in (index, index + 1))
            towards, away, beside = self._plane.layer, None, []
            for layer, area in around.items():
                between = abs(self._height(layer)) < height
                if layer != track.layer and (towards != self._plane.layer if between else away):
                    continue  # Behind a closed sheet.
                if not shapely.clip_by_rect(area, start, -half, end, half).is_empty:
                    if layer == track.layer:
                        beside.append((layer, clearance))
                    elif between:
                        towards = layer
                    else:
                        away = layer
                    continue
                for low, high in ((half, reach), (-reach, -half)):
                    if not (side := shapely.clip_by_rect(area, start, low, end, high)).is_empty:
                        nearest = min(abs(side.bounds[1]), abs(side.bounds[3])) - half
                        beside.append((layer, math.floor(nearest * _STEPS_PER_MM) / _STEPS_PER_MM))
            result.append(Section(towards, away, tuple(sorted(beside))))
        return tuple(result)

    def levels(self, layer: str) -> list[str]:
        """Copper layers on the track's side of the plane, the nearest ones first."""
        own = self._height(layer)
        return sorted((name for name in self._stack.names if self._height(name) * own > 0),
                      key=lambda name: abs(self._height(name) - own))

    def _area(self, layer: str) -> BaseGeometry:
        area = unary_union([shape.area for shape in self._others if shape.layer == layer])
        shapely.prepare(area)
        return area

    def _in_frame(self, track: Track, layer: str, reach: float) -> BaseGeometry:
        """The copper near a track, seen along it from its start."""
        (ax, ay), (bx, by) = track.start, track.end
        cosine, sine = (bx - ax) / track.length, (by - ay) / track.length
        corridor = affinity.affine_transform(shapely.box(0, -reach, track.length, reach), [cosine, -sine, sine, cosine, ax, ay])
        near = self._area(layer).intersection(corridor)
        return affinity.affine_transform(near, [cosine, sine, -sine, cosine, -cosine * ax - sine * ay, sine * ax - cosine * ay])
