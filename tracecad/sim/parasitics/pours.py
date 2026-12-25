"""Filled zones of a board as saved in its file, refused where the fill is missing, not solid or contradicts the file.

A saved fill can still differ from what KiCad would pour today. A fill that comes closer to other copper than its own zone
asks for is a sign of that, but no proof: a rule of the board may allow less, and the file does not show it.
"""

from collections.abc import Iterable
from dataclasses import dataclass

import shapely
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.prepared import prep

from tracecad.sim.parity import _children

from . import kicad
from .outlines import TOUCHING_MM

_ROUNDING_MM = 1e-3
_MOST_DOUBTS = 8
_CURVE_ERROR_MM = 0.01  # KiCad draws curves as straight lines that stray by up to half of this.

Cut = tuple[str, BaseGeometry]  # A place without copper, with its name.
Place = tuple[str, str]  # Net and layer.


@dataclass(frozen=True)
class Shape:
    """Copper of one net on one layer. `follows_zones` tells whether a zone's own least distance holds for it.

    `around` names a pad whose outline is unknown but lies within the area.
    """

    net: str
    layer: str
    area: BaseGeometry
    follows_zones: bool = True
    around: str = ""

    def refuse_contact(self, other: str, advice: str) -> None:
        """Copper of two nets that touches, or could if only the outline around a pad is known."""
        if self.around:
            raise ValueError(f"the outline of pad {self.around} is not supported, and the rectangle around it touches {other}")
        raise ValueError(f"{other} touches {self.owner}{advice}")

    @property
    def owner(self) -> str:
        return self.net or "a loose pad"


@dataclass(frozen=True)
class _Pour:
    """One zone on one layer with its filled copper. Zones of higher priority fill first."""

    net: str
    layer: str
    outline: BaseGeometry
    priority: int
    clearance: float
    copper: BaseGeometry


def saved_fills(zones: Iterable[tuple[str, list]], names: list[str], copper: list[Shape],
                cuts: list[Cut]) -> tuple[list[Shape], dict[Place, list[str]]]:
    """Filled copper per net and layer, and what is doubtful about it.

    It must keep clear of other nets' `copper` and of every cut in the same file.
    """
    pours: list[_Pour] = []
    keepouts: dict[str, list[Cut]] = {name: [] for name in names}
    for net, zone in zones:
        layers, outline = kicad.copper_layers(zone, names), kicad.zone_outline(zone)
        if net:
            fills = _filled(net, zone, outline)
            pours += [_Pour(net, layer, outline, kicad.priority(zone), kicad.clearance(zone), unary_union(fills.get(layer, [])))
                      for layer in layers]
        elif kicad.forbids_copper(zone):
            for layer in layers:
                keepouts[layer].append(("a rule area without copper", outline))
    shapes: dict[Place, list[BaseGeometry]] = {}
    close: dict[Place, set[tuple[float, str]]] = {}
    for pour in pours:
        others = [shape for shape in (*copper, *(Shape(other.net, other.layer, other.copper) for other in pours))
                  if shape.layer == pour.layer and shape.net != pour.net]
        _refuse_contradictions(pour, others, [*cuts, *keepouts[pour.layer]])
        _refuse_wrong_order(pour, pours)
        shapes.setdefault((pour.net, pour.layer), []).append(pour.copper)
        close.setdefault((pour.net, pour.layer), set()).update(_close_to(pour, others))
    merged = (Shape(net, layer, unary_union(areas)) for (net, layer), areas in shapes.items())
    return [shape for shape in merged if not shape.area.is_empty], {place: _doubts(place, found) for place, found in close.items()}


def _filled(net: str, zone: list, outline: BaseGeometry) -> dict[str, list[BaseGeometry]]:
    polygons = _children(zone, "filled_polygon")
    if not polygons:
        raise ValueError(f"the {net} zone is not filled; use the board saved by the native checks")
    if not kicad.is_solid_fill(zone):
        raise ValueError(f"the {net} zone is not a solid fill")
    fills: dict[str, list[BaseGeometry]] = {}
    for polygon in polygons:
        area = kicad.solid(polygon)
        if not outline.buffer(_ROUNDING_MM).covers(area):
            raise ValueError(f"the {net} fill leaves its zone outline; refill the zones")
        fills.setdefault(kicad.layer(polygon), []).append(area)
    return fills


def _refuse_contradictions(pour: _Pour, others: list[Shape], cuts: list[Cut]) -> None:
    fill, inside = f"the {pour.net} fill on {pour.layer}", prep(pour.copper.buffer(-_ROUNDING_MM))
    shapely.prepare(pour.copper)
    for shape in others:
        if shapely.dwithin(pour.copper, shape.area, TOUCHING_MM):
            shape.refuse_contact(fill, "; refill the zones")
    for name, area in cuts:
        if inside.intersects(area):
            raise ValueError(f"{fill} covers {name}; refill the zones")


def _close_to(pour: _Pour, others: list[Shape]) -> list[tuple[float, str]]:
    """The nearest copper to which the fill keeps less than its own zone asks for: the distance and a sentence."""
    least = pour.clearance - _CURVE_ERROR_MM
    close = [shape for shape in others if least > 0 and shape.follows_zones and shapely.dwithin(pour.copper, shape.area, least)]
    if not close:
        return []
    distance, owner = min((pour.copper.distance(shape.area), shape.owner) for shape in close)
    return [(distance, (f"The {pour.net} fill on {pour.layer} keeps {distance:.3f} mm to {owner}, less than the {pour.clearance:g} mm "
                        "of its own zone. Either a board rule allows this, or the fill is older than the zone's setting; the "
                        "native check refills and shows which."))]


def _doubts(place: Place, close: set[tuple[float, str]]) -> list[str]:
    """The sentences, nearest first. Beyond a few, one line stands for the rest."""
    ordered = sorted(close)
    sentences = list(dict.fromkeys(sentence for _, sentence in ordered))
    if len(sentences) <= _MOST_DOUBTS:
        return sentences
    nearest = next(distance for distance, sentence in ordered if sentence == sentences[_MOST_DOUBTS])
    net, layer = place
    return [*sentences[:_MOST_DOUBTS], (f"{len(sentences) - _MOST_DOUBTS} more places of the {net} fill on {layer} keep less than "
                                        f"their zone asks for, {nearest:.3f} mm or more.")]


def _refuse_wrong_order(pour: _Pour, pours: list[_Pour]) -> None:
    """The zone with the higher priority keeps others out. Without one, the file does not tell which fill is right."""
    inside = pour.copper.buffer(-_ROUNDING_MM)
    for other in pours:
        if other.net == pour.net or other.layer != pour.layer:
            continue
        if other.priority == pour.priority and other.outline.buffer(-_ROUNDING_MM).intersects(pour.outline):
            raise ValueError(f"the {pour.net} and {other.net} zones overlap on {pour.layer} with the same priority")
        if other.priority > pour.priority and inside.intersects(other.outline):
            raise ValueError(f"the {pour.net} fill on {pour.layer} enters the {other.net} zone, which comes first; "
                             "refill the zones")
