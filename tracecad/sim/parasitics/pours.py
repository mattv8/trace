"""Filled zones of a board, refused where the fill is missing, not solid or out of date."""

from collections.abc import Iterable
from dataclasses import dataclass

from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.prepared import prep

from tracecad.sim.parity import _children

from . import kicad

_ROUNDING_MM = 1e-3

Cut = tuple[str, BaseGeometry]  # A place without copper, with its name.


@dataclass(frozen=True)
class Shape:
    """Copper of one net on one layer."""

    net: str
    layer: str
    area: BaseGeometry


@dataclass(frozen=True)
class _Pour:
    """One zone on one layer with its filled copper. Zones of higher priority fill first."""

    net: str
    layer: str
    outline: BaseGeometry
    priority: int
    copper: BaseGeometry


def current_fills(zones: Iterable[tuple[str, list]], names: list[str], copper: list[Shape], cuts: list[Cut]) -> list[Shape]:
    """Filled copper per net and layer. A current fill keeps clear of other nets' `copper` and of every cut."""
    pours: list[_Pour] = []
    keepouts: dict[str, list[Cut]] = {name: [] for name in names}
    for net, zone in zones:
        layers, outline = kicad.copper_layers(zone, names), kicad.zone_outline(zone)
        if net:
            fills = _filled(net, zone, outline)
            pours += [_Pour(net, layer, outline, kicad.priority(zone), unary_union(fills.get(layer, []))) for layer in layers]
        elif kicad.forbids_copper(zone):
            for layer in layers:
                keepouts[layer].append(("a rule area without copper", outline))
    for pour in pours:
        _refuse_stale(pour, [*copper, *(Shape(other.net, other.layer, other.copper) for other in pours)],
                      [*cuts, *keepouts[pour.layer]])
        _refuse_wrong_order(pour, pours)
    shapes: dict[tuple[str, str], list[BaseGeometry]] = {}
    for pour in pours:
        shapes.setdefault((pour.net, pour.layer), []).append(pour.copper)
    merged = (Shape(net, layer, unary_union(areas)) for (net, layer), areas in shapes.items())
    return [shape for shape in merged if not shape.area.is_empty]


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


def _refuse_stale(pour: _Pour, copper: list[Shape], cuts: list[Cut]) -> None:
    fill, inside = f"the {pour.net} fill on {pour.layer}", prep(pour.copper.buffer(-_ROUNDING_MM))
    for shape in copper:
        if shape.layer == pour.layer and shape.net != pour.net and inside.intersects(shape.area):
            raise ValueError(f"{fill} touches {shape.net or 'a loose pad'}; refill the zones")
    for name, area in cuts:
        if inside.intersects(area):
            raise ValueError(f"{fill} covers {name}; refill the zones")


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
