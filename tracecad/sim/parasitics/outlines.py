"""Outlines of whatever lies around a net: other nets' pads, curved tracks, holes and the board's own edge."""

import math

from shapely import affinity
from shapely.geometry import LineString, Polygon, box
from shapely.geometry import Point as Location
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from tracecad.sim.parity import _children

from .kicad import (
    PAD_SHAPES,
    Point,
    coordinate,
    corners,
    only,
    pad_shape,
    placement,
    rounded_box,
)
from .stack import number

_ARC_ERROR_MM = 1e-3


def arc(item: list) -> LineString:
    """A curve through its start, middle and end."""
    start, middle, end = (coordinate(item, name) for name in ("start", "mid", "end"))
    (ax, ay), (bx, by), (cx, cy) = start, middle, end
    twice_area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    if abs(twice_area) <= _ARC_ERROR_MM * math.dist(start, end):
        return LineString([start, middle, end])  # Straight enough, with a centre too far away to calculate.
    # The centre has the same distance to all three points.
    first, second = (bx - ax) ** 2 + (by - ay) ** 2, (cx - ax) ** 2 + (cy - ay) ** 2
    x = ax + ((cy - ay) * first - (by - ay) * second) / (2 * twice_area)
    y = ay + ((bx - ax) * second - (cx - ax) * first) / (2 * twice_area)
    radius, begin = math.dist((x, y), start), math.atan2(ay - y, ax - x)
    turn = (math.atan2(cy - y, cx - x) - begin) % math.tau
    if twice_area < 0:
        turn -= math.tau
    steps = math.ceil(abs(turn) / (2 * math.acos(max(0.0, 1 - _ARC_ERROR_MM / radius))))
    angles = (begin + turn * step / steps for step in range(1, steps))
    return LineString([start, *((x + radius * math.cos(angle), y + radius * math.sin(angle)) for angle in angles), end])


def drawn(item: list) -> LineString:
    """The line that a drawn shape follows."""
    kind = str(item[0]).partition("_")[2]
    if kind == "line":
        return LineString([coordinate(item, "start"), coordinate(item, "end")])
    if kind == "arc":
        return arc(item)
    if kind == "rect":
        return box(*coordinate(item, "start"), *coordinate(item, "end")).exterior
    if kind == "circle":
        center = coordinate(item, "center")
        return Location(center).buffer(math.dist(center, coordinate(item, "end")), quad_segs=32).exterior
    if kind == "poly":
        return Polygon(corners(item)).exterior
    raise ValueError(f"unsupported {item[0]}")


def placed(shape: BaseGeometry, footprint: list) -> BaseGeometry:
    """A shape from a footprint's own coordinates on the board."""
    x, y, angle = placement(footprint)
    return affinity.translate(affinity.rotate(shape, -angle, origin=(0, 0)), x, y)


def hole(pad: list, center: Point) -> BaseGeometry:
    """The drilled hole of a pad, round or a slot."""
    sizes = [number(value) for value in only(pad, "drill")[1:] if type(value) in (int, float)]
    if not sizes or min(sizes) <= 0:
        raise ValueError("invalid pad drill")
    return rounded_box(center, sizes[0], sizes[-1], min(sizes) / 2, placement(pad)[2])


def pad_area(pad: list, center: Point) -> BaseGeometry:
    """Copper of any pad, or a rectangle around it where the extractor does not support its shape."""
    angle = placement(pad)[2]
    for drill in _children(pad, "drill"):
        for offset in _children(drill, "offset"):
            shift = affinity.rotate(Location(number(offset[1]), number(offset[2])), -angle, origin=(0, 0))
            center = center[0] + shift.x, center[1] + shift.y
    kind = str(pad[3])
    if kind in PAD_SHAPES:
        try:
            return pad_shape(pad, center)
        except ValueError:
            pass
    slant = [number(value) for delta in _children(pad, "rect_delta") for value in delta[1:]]
    width, height = (number(value) + max(map(abs, slant), default=0.0) for value in only(pad, "size")[1:3])
    around = rounded_box(center, width, height, 0.0, angle)
    if kind != "custom":
        return around
    parts = [_filled(item) for item in only(pad, "primitives")[1:] if str(item[0]) not in {"gr_bbox", "gr_vector"}]
    drawing = affinity.translate(affinity.rotate(unary_union(parts), -angle, origin=(0, 0)), *center)
    return around.union(drawing)


def follows_zones(footprint: list, pad: list) -> bool:
    """Whether the least distance of a zone holds for a pad, and `pad_area` gives its exact outline.

    In KiCad a clearance of the pad or of its part replaces that of the zone, even with a smaller one.
    """
    return (str(pad[3]) in PAD_SHAPES and not _children(pad, "chamfer")
            and not _children(pad, "clearance") and not _children(footprint, "clearance"))


def _filled(item: list) -> BaseGeometry:
    """A drawn part of a pad. Closed ones count as filled."""
    line = drawn(item)
    area = line.buffer(sum(number(width[1]) for width in _children(item, "width")) / 2)
    return area.union(Polygon(line)) if line.is_ring else area
