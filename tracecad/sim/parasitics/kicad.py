"""Strict readers for the KiCad board syntax the extractor relies on."""

import math

from shapely import affinity
from shapely.geometry import Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from tracecad.sim.parity import _children

from .stack import Stackup, number

Point = tuple[float, float]

PAD_SHAPES = {"circle", "rect", "roundrect", "oval"}
CURVE_ERROR_MM = 1e-3
_LEAST_QUARTER = 16  # Lines per quarter of a circle, however small.
_CORNERS = {"top_left": (-1, -1), "top_right": (1, -1), "bottom_left": (-1, 1), "bottom_right": (1, 1)}
# Items on copper that the layout reads, or that KiCad never plots.
_KNOWN_COPPER = {"segment", "arc", "via", "zone", "footprint", "pad", "generated", "group", "point", "image"}
_VARYING = ("padstack", "backdrill", "tertiary_drill", "front_post_machining", "back_post_machining")
_KEEPOUT_RULES = {"tracks", "vias", "pads", "copperpour", "footprints"}
_THICKNESS_TOLERANCE = 0.1  # Usual finished-thickness tolerance of board manufacturers.


def only(node: list, name: str) -> list:
    found = _children(node, name)
    if len(found) != 1:
        raise ValueError(f"expected one {name}")
    return found[0]


def coordinate(node: list, name: str) -> Point:
    value = only(node, name)
    if len(value) not in (3, 4):
        raise ValueError("invalid coordinate")
    if len(value) == 4 and number(value[3]) != 0:
        raise ValueError("rotated geometry is unsupported")
    return number(value[1]), number(value[2])


def placement(node: list) -> tuple[float, float, float]:
    at = only(node, "at")
    if len(at) not in (3, 4):
        raise ValueError("invalid position")
    return number(at[1]), number(at[2]), number(at[3]) if len(at) == 4 else 0.


def layer(node: list) -> str:
    item = only(node, "layer")
    if len(item) != 2 or not isinstance(item[1], str):
        raise ValueError("invalid layer")
    return item[1]


def copper_layers(node: list, names: list[str]) -> list[str]:
    """Copper layers of a pad or zone, with KiCad's wildcards spelled out. `names` lists the board's from the top."""
    listed = {str(name) for child in _children(node, "layers") + _children(node, "layer") for name in child[1:]}
    outer = {names[0], names[-1]} if "F&B.Cu" in listed else set()
    return [name for name in names if "*.Cu" in listed or name in listed | outer]


def is_set(node: list, flag: str) -> bool:
    """Whether a flag is on. Older files write its name alone."""
    return any(len(child) == 1 or str(child[1]) == "yes" for child in _children(node, flag))


def varies_by_layer(plated: list) -> bool:
    """Whether a pad or via has other rings or drills on some of its layers."""
    return any(_children(plated, name) for name in _VARYING)


def routed_net(node: list, nets: dict) -> str:
    item = only(node, "net")
    if len(item) == 2:
        assignment = item[1]
        if type(assignment) is int and assignment > 0 and nets.get(assignment):
            return nets[assignment]
        if isinstance(assignment, str) and assignment and assignment in nets.values():
            return assignment
    raise ValueError("invalid routed net")


def pad_center(footprint: list, pad: list) -> Point:
    """Pad position on the board. The footprint's rotation turns the offset."""
    ox, oy, angle = placement(footprint)
    x, y, _ = placement(pad)
    radians = math.radians(angle)
    return (round(ox + x * math.cos(radians) + y * math.sin(radians), 6),
            round(oy - x * math.sin(radians) + y * math.cos(radians), 6))


def pad_size(pad: list) -> tuple[float, float]:
    size = only(pad, "size")
    if len(size) != 3 or number(size[1]) <= 0 or number(size[2]) <= 0:
        raise ValueError("invalid pad size")
    width, height = size[1:]
    if str(pad[3]) == "circle" and width != height:
        raise ValueError("invalid circular pad")
    return width, height


def pad_shape(pad: list, center: Point) -> BaseGeometry:
    """KiCad pad angles are absolute; the footprint rotates the offset only."""
    (width, height), kind = pad_size(pad), str(pad[3])
    ratio = 0 if kind == "rect" else 0.5
    if kind == "roundrect" and _children(pad, "roundrect_rratio"):
        ratio = number(only(pad, "roundrect_rratio")[1])
    cut = number(only(pad, "chamfer_ratio")[1]) if kind == "roundrect" and _children(pad, "chamfer") else 0.0
    if not 0 <= ratio <= 0.5 or not 0 <= cut <= 0.5 or kind != "roundrect" and _children(pad, "chamfer"):
        raise ValueError("unsupported pad corners")
    shorter, angle = min(width, height), placement(pad)[2]
    shape = rounded_box(center, width, height, ratio * shorter, 0.0)
    for corner in (only(pad, "chamfer")[1:] if cut else ()):
        shape = _chamfered(shape, center, (width, height), str(corner), cut * shorter)
    return affinity.rotate(shape, -angle, origin=center)


def _chamfered(shape: BaseGeometry, center: Point, size: tuple[float, float], corner: str, cut: float) -> BaseGeometry:
    """A pad with one of its corners cut straight instead of rounded. KiCad's y axis points down."""
    if corner not in _CORNERS:
        raise ValueError("unsupported pad corners")
    (right, down), (width, height) = _CORNERS[corner], size
    x, y = center[0] + right * width / 2, center[1] + down * height / 2
    (x0, x1), (y0, y1) = sorted((x, center[0])), sorted((y, center[1]))
    return shape.union(box(x0, y0, x1, y1)).difference(Polygon([(x, y), (x - right * cut, y), (x, y - down * cut)]))


def rounded_box(center: Point, width: float, height: float, radius: float, angle: float) -> BaseGeometry:
    x, y = center
    dx, dy = width / 2 - radius, height / 2 - radius
    shape = box(x - dx, y - dy, x + dx, y + dy)
    if radius:
        shape = widened(shape, radius)
    return affinity.rotate(shape, -angle, origin=center)


def widened(shape: BaseGeometry, radius: float) -> BaseGeometry:
    """Everything within a radius of a shape. The straight lines that stand for a curve lie at most 1 um inside of it."""
    step = 2 * math.acos(max(0.0, 1 - CURVE_ERROR_MM / radius))
    return shape.buffer(radius, quad_segs=max(_LEAST_QUARTER, math.ceil(math.pi / 2 / step)))


def corners(node: list) -> list[Point]:
    points = only(node, "pts")[1:]
    if any(not isinstance(point, list) or len(point) != 3 or str(point[0]) != "xy" for point in points):
        raise ValueError("curved zone outlines are unsupported")
    return [(number(x), number(y)) for _, x, y in points]


def solid(polygon: list) -> BaseGeometry:
    """A filled polygon. KiCad joins its holes to the outline with zero-width cuts, which this undoes."""
    cut = Polygon(corners(polygon))
    shape = cut.buffer(0)
    if shape.is_empty or not math.isclose(shape.area, cut.area, rel_tol=1e-6):
        raise ValueError("invalid zone fill")
    return shape


def zone_outline(zone: list) -> BaseGeometry:
    return unary_union([solid(polygon) for polygon in _children(zone, "polygon")])


def zone_net(zone: list, nets: dict) -> str:
    """The net of a zone, or an empty string for a rule area."""
    if _children(zone, "keepout"):
        _check_keepout(zone)
        net = ""
    else:
        net = routed_net(zone, nets)
    if _children(zone, "net_name") and only(zone, "net_name")[1:] != [net]:
        raise ValueError("inconsistent zone net name")
    return net


def forbids_copper(zone: list) -> bool:
    """Whether a rule area keeps copper fills out."""
    return any(str(rule[0]) == "copperpour" and str(rule[1]) == "not_allowed" for rule in only(zone, "keepout")[1:])


def priority(zone: list) -> int:
    return int(number(only(zone, "priority")[1])) if _children(zone, "priority") else 0


def clearance(zone: list) -> float:
    """The least distance in mm that a zone declares for its copper from other nets."""
    return max((number(value[1]) for connection in _children(zone, "connect_pads") for value in _children(connection, "clearance")),
               default=0.0)


def is_teardrop(zone: list) -> bool:
    return any(_children(attribute, "teardrop") for attribute in _children(zone, "attr"))


def is_solid_fill(zone: list) -> bool:
    hatched = any(str(mode[1]) == "hatch" for fill in _children(zone, "fill") for mode in _children(fill, "mode"))
    # Before KiCad 7 a fill could rely on the width of its outline.
    outlined = any(str(flag[1]) == "yes" for flag in _children(zone, "filled_areas_thickness"))
    return not hatched and not outlined


def reject_copper_artwork(container: list, prefix: str) -> None:
    for item in container:
        if not isinstance(item, list) or not item or not str(item[0]).startswith(prefix):
            continue
        for names in _children(item, "layer") + _children(item, "layers"):
            if any(str(name).endswith(".Cu") or str(name) == "*.Cu" for name in names[1:]):
                raise ValueError("unassigned copper artwork is unsupported")


def reject_other_copper(container: list) -> None:
    """Visible fields, dimensions, tables or images on copper, which KiCad stores apart from its drawn shapes."""
    for item in container:
        if (isinstance(item, list) and item and str(item[0]) not in _KNOWN_COPPER and not is_set(item, "hide")
                and any(str(name).endswith(".Cu") for names in _children(item, "layer") + _children(item, "layers")
                        for name in names[1:])):
            raise ValueError("unassigned copper artwork is unsupported")


def compare_stack(root: list, stack: Stackup) -> None:
    """The board's own layer table and physical stack, where present, must match the declaration."""
    tables = _children(root, "layers")
    if len(tables) > 1:
        raise ValueError("ambiguous layer table")
    if tables:
        copper = [str(entry[1]) for entry in tables[0][1:]
                  if isinstance(entry, list) and len(entry) >= 2 and str(entry[1]).endswith(".Cu")]
        if set(copper) != set(stack.layers) or len(copper) != len(stack.layers):
            raise ValueError("copper layer table differs from stack")
        if copper != stack.names:
            raise ValueError("copper layer order differs from stack")
    setups = _children(root, "setup")
    if len(setups) > 1:
        raise ValueError("ambiguous setup")
    declarations = _children(setups[0], "stackup") if setups else []
    if len(declarations) > 1:
        raise ValueError("ambiguous stackup")
    if declarations:
        _compare_physical_stack(_children(declarations[0], "layer"), stack)
    if stack.permittivity is not None:
        _compare_thickness(root, stack)


def _compare_physical_stack(items: list, stack: Stackup) -> None:
    indices = [i for i, item in enumerate(items) if len(item) > 1 and str(item[1]).endswith(".Cu")]
    if (not indices or {str(items[i][1]) for i in indices} != set(stack.layers)
            or len(indices) != len(stack.layers)):
        raise ValueError("incomplete physical stack")
    depth, gap = 0., -1
    for item in items[indices[0]:indices[-1] + 1]:
        name = str(item[1])
        thickness = number(only(item, "thickness")[1])
        if thickness <= 0:
            raise ValueError("invalid physical stack thickness")
        if name.endswith(".Cu"):
            gap += 1
            declared, copper_thickness = stack.layers[name]
            if (not math.isclose(depth, declared, abs_tol=1e-6)
                    or not math.isclose(thickness, copper_thickness, abs_tol=1e-6)):
                raise ValueError("physical stack mismatch")
        elif stack.permittivity is not None and any(
                not math.isclose(number(value[1]), stack.permittivity[gap], rel_tol=1e-6)
                for value in _children(item, "epsilon_r")):
            raise ValueError("physical stack permittivity mismatch")
        depth += thickness


def _compare_thickness(root: list, stack: Stackup) -> None:
    for general in _children(root, "general"):
        for thickness in _children(general, "thickness"):
            depth, copper = stack.layers[stack.names[-1]]
            if not math.isclose(depth + copper, number(thickness[1]), rel_tol=_THICKNESS_TOLERANCE):
                raise ValueError("stack thickness differs from the board thickness by more than 10%")


def _check_keepout(zone: list) -> None:
    # KiCad 10 omits the net on rule areas; older files write net 0.
    if _children(zone, "net"):
        assignment = only(zone, "net")
        if len(assignment) != 2 or type(assignment[1]) is not int or assignment[1] != 0:
            raise ValueError("keepout has a net assignment")
    seen = set()
    for rule in only(zone, "keepout")[1:]:
        if (not isinstance(rule, list) or len(rule) != 2 or str(rule[0]) not in _KEEPOUT_RULES
                or str(rule[0]) in seen or str(rule[1]) not in {"allowed", "not_allowed"}):
            raise ValueError("invalid keepout rule")
        seen.add(str(rule[0]))
    if not seen:
        raise ValueError("missing keepout rules")
    if _children(zone, "filled_polygon") or _children(zone, "fill_segments"):
        raise ValueError("keepout contains filled copper")
    if _children(zone, "fill") and any(not isinstance(field, list) for field in only(zone, "fill")[1:]):
        raise ValueError("keepout enables copper fill")
