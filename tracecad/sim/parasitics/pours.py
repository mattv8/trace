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

_ROUNDING_MM = 1e-3
_CURVE_ERROR_MM = 0.01  # KiCad draws curves as straight lines that stray by up to half of this.

Cut = tuple[str, BaseGeometry]  # A place without copper, with its name.
Place = tuple[str, str]  # Net and layer.


@dataclass(frozen=True)
class Shape:
    """Copper of one net on one layer. `follows_zones` tells whether a zone's own least distance holds for it."""

    net: str
    layer: str
    area: BaseGeometry
    follows_zones: bool = True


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
    doubts: dict[Place, list[str]] = {}
    for pour in pours:
        others = [shape for shape in (*copper, *(Shape(other.net, other.layer, other.copper) for other in pours))
                  if shape.layer == pour.layer and shape.net != pour.net]
        _refuse_contradictions(pour, others, [*cuts, *keepouts[pour.layer]])
        _refuse_wrong_order(pour, pours)
        shapes.setdefault((pour.net, pour.layer), []).append(pour.copper)
        doubts.setdefault((pour.net, pour.layer), []).extend(_doubts(pour, others))
    merged = (Shape(net, layer, unary_union(areas)) for (net, layer), areas in shapes.items())
    return [shape for shape in merged if not shape.area.is_empty], doubts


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
    for shape in others:
        if inside.intersects(shape.area):
            raise ValueError(f"{fill} touches {_owner(shape)}; refill the zones")
    for name, area in cuts:
        if inside.intersects(area):
            raise ValueError(f"{fill} covers {name}; refill the zones")


def _doubts(pour: _Pour, others: list[Shape]) -> list[str]:
    """A sentence about the nearest copper to which the fill keeps less than its own zone asks for."""
    least = pour.clearance - _CURVE_ERROR_MM
    if least <= 0:
        return []
    shapely.prepare(pour.copper)
    close = [shape for shape in others if shape.follows_zones and shapely.dwithin(pour.copper, shape.area, least)]
    if not close:
        return []
    nearest = min(close, key=lambda shape: pour.copper.distance(shape.area))
    distance = pour.copper.distance(nearest.area)
    return [(f"The {pour.net} fill on {pour.layer} keeps {distance:.3f} mm to {_owner(nearest)}, less than the {pour.clearance:g} mm "
             "of its own zone. Either a board rule allows this, or the fill is older than the zone's setting; the native check "
             "refills and shows which.")]


def _owner(shape: Shape) -> str:
    return shape.net or "a loose pad"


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
