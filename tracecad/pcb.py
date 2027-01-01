"""Generate a conservative KiCad PCB from local footprint libraries."""

import copy
import hashlib
import itertools
import math
import os
import re
import uuid
from pathlib import Path
from typing import NamedTuple

import sexpdata
from shapely import affinity
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from .kicad_libraries import EDGE_ESP, EDGE_USB, PCB_FORMAT_VERSION, edge_footprint
from .multilayer import TWO_LAYERS, VIA_DRILL_MM, VIA_RADIUS_MM, route_multilayer
from .project_footprints import footprint_node, is_c6_mini_1
from .routing import TRACE_WIDTH, Hole, pad_copper, route_nets
from .sim.parasitics.kicad import rounded_box
from .sim.parasitics.outlines import drawn, hole

S = sexpdata.Symbol
UNUSABLE_FOOTPRINT = (OSError, ValueError, TypeError, IndexError, sexpdata.ExpectClosingBracket)
MIN_PLANE_CUTOUT_MM = 0.5
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.+-]+$")
C6_FOOTPRINT = "RF_Module:ESP32-C6-MINI-1"
C6_SHA256 = "b5f77eb87600c5b65a437d079beb3cf13b373769beb41f0cb8304ea0bd341e15"
STOCK_MODEL = re.compile(
    r"^\$\{KICAD10_3DMODEL_DIR\}/[A-Za-z0-9_+-][A-Za-z0-9_.+-]*"
    r"\.3dshapes/[A-Za-z0-9_+-][A-Za-z0-9_.+-]*\.(?:wrl|step|stp)$",
    re.IGNORECASE,
)


def _item(node, name):
    return next((part for part in node if isinstance(part, list) and part
                 and str(part[0]) == name), None)


def _uuid(name):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "trace:" + name))


def _finding(code, message, ref=None):
    finding = {"severity": "error", "code": code, "message": message}
    if ref is not None:
        finding["ref"] = ref
    return finding


def footprint_problem(error: BaseException) -> str:
    """Describe an unusable footprint without disclosing library paths."""
    return "Trace's KiCad library has no such footprint" if isinstance(error, OSError) else str(error)


def _footprint(component, project_footprints=None):
    if component["footprint"].startswith("Project:"):
        identifier = component["footprint"][len("Project:"):]
        definitions = project_footprints or {}
        if identifier not in definitions:
            raise ValueError(f"Project footprint {identifier} is missing")
        return footprint_node(identifier, definitions[identifier])
    if component["footprint"] in {EDGE_ESP, EDGE_USB}:
        return edge_footprint(component["footprint"])
    identifier = component["footprint"].split(":")
    root = (str(Path(__file__).parent / "footprints")
            if component["footprint"] == "Espressif:ESP32-MINI-1"
            else os.environ.get("KICAD10_FOOTPRINT_DIR"))
    if len(identifier) != 2 or not root or not all(
        SAFE_NAME.fullmatch(part) and part not in {".", ".."} for part in identifier
    ):
        raise ValueError("Invalid footprint identifier or KICAD10_FOOTPRINT_DIR is unset")
    path = Path(root) / (identifier[0] + ".pretty") / (identifier[1] + ".kicad_mod")
    if not path.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError("Footprint path escapes library root")
    data = path.read_bytes()
    if component["footprint"] == C6_FOOTPRINT and hashlib.sha256(data).hexdigest() != C6_SHA256:
        raise ValueError("The ESP32-C6-MINI-1 footprint is untrusted: its file differs from the pinned KiCad footprint")
    node = sexpdata.loads(data.decode("utf-8"))
    if not isinstance(node, list) or not node or str(node[0]) != "footprint":
        raise ValueError("Not a KiCad footprint")
    return node


def _approximate(component):
    node = [S("footprint"), "SCHEMATIC-REVIEW-ONLY:" + component["ref"],
            [S("layer"), "F.Cu"]]
    for index, pin in enumerate(sorted(component["pins"])):
        node.append([S("pad"), pin, S("smd"), S("rect"),
                     [S("at"), index * 2, 0], [S("size"), 1, 1],
                     [S("layers"), "F.Cu", "F.Paste", "F.Mask"]])
    return node


def _pad_geometry(pad, component):
    supported = {"rect", "roundrect", "circle", "oval"}
    if component["footprint"] in {"Espressif:ESP32-MINI-1", EDGE_ESP}:
        supported.add("custom")
    if len(pad) < 4 or str(pad[2]) not in {"smd", "thru_hole", "np_thru_hole"} or str(pad[3]) not in supported:
        raise ValueError("Unsupported pad type or shape")
    if str(pad[2]) == "np_thru_hole" and pad[1]:
        raise ValueError("A mechanical locator cannot have an electrical pin number")
    at, size, layers = _item(pad, "at"), _item(pad, "size"), _item(pad, "layers")
    if not at or not size or not layers or len(at) < 3 or len(size) < 3:
        raise ValueError("Pad has incomplete geometry")
    x, y, sx, sy = map(float, (at[1], at[2], size[1], size[2]))
    if str(pad[3]) == "custom":
        # Conservative envelope of the pinned footprint's single custom pad.
        sx, sy = 1.0, 1.0
    if sx <= 0 or sy <= 0 or not all(math.isfinite(v) for v in (x, y, sx, sy)):
        raise ValueError("Invalid pad geometry")
    angle = float(at[3]) if len(at) > 3 else 0
    kind = str(pad[3])
    ratio_node = _item(pad, "roundrect_rratio")
    ratio = float(ratio_node[1]) if kind == "roundrect" and ratio_node else (
        0.5 if kind in {"circle", "oval", "roundrect"} else 0
    )
    if not math.isfinite(ratio) or not 0 <= ratio <= 0.5:
        raise ValueError("Invalid pad corner ratio")
    if str(component.get("footprint", "")).startswith("Project:"):
        shape = rounded_box((x, y), sx, sy, ratio * min(sx, sy), 0)
    else:
        # Library footprints keep their historical rectangular envelope, so their routing stays unchanged.
        shape = box(x - sx / 2, y - sy / 2, x + sx / 2, y + sy / 2)
    shape = affinity.rotate(shape, -angle, origin=(x, y))
    rotation = float(component.get("rotation", 0))
    shape = affinity.rotate(shape, rotation, origin=(0, 0))
    shape = affinity.translate(shape, float(component["x"]), float(component["y"]))
    point = affinity.rotate(box(x, y, x, y).centroid, rotation, origin=(0, 0))
    center = (point.x + float(component["x"]), point.y + float(component["y"]))
    return shape, center, "F.Cu" in layers[1:] or "*.Cu" in layers[1:]


def _capsule(center, size, angle):
    width, height = size
    if width == height:
        return Point(center)
    half_span = abs(width - height) / 2
    dx, dy = (half_span, 0) if width > height else (0, half_span)
    axis = LineString([(-dx, -dy), (dx, dy)])
    return affinity.translate(affinity.rotate(axis, angle, origin=(0, 0)), *center)


def _drilled_pad(pad, component, shape, center):
    at = _item(pad, "at")
    local_angle = float(at[3]) if len(at) > 3 else 0
    angle = float(component.get("rotation", 0)) - local_angle
    copper_size = tuple(map(float, _item(pad, "size")[1:3]))
    drill = _item(pad, "drill")
    oval = drill and len(drill) > 1 and str(drill[1]) == "oval"
    values = [value for value in (drill or [])[2 if oval else 1:] if not isinstance(value, list)]
    if len(values) not in ((1, 2) if oval else (1,)):
        raise ValueError("Pad has incomplete drill geometry")
    size = tuple(map(float, values if len(values) == 2 else values * 2))
    if not all(math.isfinite(value) and value > 0 for value in size):
        raise ValueError("Invalid pad drill size")
    offset = _item(drill, "offset")
    if offset and len(offset) != 3:
        raise ValueError("Invalid pad drill offset")
    shift = tuple(map(float, offset[1:])) if offset else (0, 0)
    if not all(math.isfinite(value) for value in shift):
        raise ValueError("Invalid pad drill offset")
    plated = str(pad[2]) == "thru_hole"
    hole = Hole(_capsule(center, size, angle), min(size) / 2, plated)
    # KiCad's drill offset moves the copper about the hole's anchor, not the hole.
    shift = affinity.rotate(Point(shift), angle, origin=(0, 0))
    copper_kind = str(pad[3])
    bare_hole = (not plated and shift.x == shift.y == 0
                 and copper_kind == ("oval" if oval else "circle")
                 and all(drill_dim >= pad_dim for drill_dim, pad_dim in zip(size, copper_size)))
    layers = _item(pad, "layers")[1:]
    if bare_hole or not any(str(layer).endswith(".Cu") for layer in layers):
        return {"hole": hole, "copper_shape": None}
    if not plated and copper_kind in {"circle", "oval"}:
        copper = _capsule((center[0] + shift.x, center[1] + shift.y), copper_size, angle)
        return {"hole": hole, "copper_shape": copper.buffer(min(copper_size) / 2, quad_segs=64)}
    if shift.x or shift.y:
        return {"hole": hole, "copper_shape": affinity.translate(shape, shift.x, shift.y)}
    return {"hole": hole}


def _prepare(component, project_footprints=None):
    node = copy.deepcopy(_footprint(component, project_footprints))
    project = component["footprint"].startswith("Project:")
    zones = [part for part in node if isinstance(part, list) and part and str(part[0]) == "zone"]
    if (project and len(zones) != 1 and any(is_c6_mini_1(value) for value in (
            component.get("mpn"), component.get("value"), component["footprint"].removeprefix("Project:")))):
        raise ValueError("C6 project footprint requires the esp32-c6-mini-1 antenna keepout")
    layer = _item(node, "layer")
    if not layer or len(layer) < 2 or layer[1] != "F.Cu":
        raise ValueError("Only front-side footprints are supported")
    for part in node:
        if not isinstance(part, list) or not part:
            continue
        tag = str(part[0])
        if tag == "group" or (tag == "zone" and not project
                              and component["footprint"] not in {"Espressif:ESP32-MINI-1", EDGE_ESP, C6_FOOTPRINT}):
            raise ValueError("Footprint contains unsupported copper or group geometry")
        if tag.startswith("fp_"):
            graphic_layer = _item(part, "layer")
            if graphic_layer and len(graphic_layer) > 1 and str(graphic_layer[1]).endswith(".Cu"):
                raise ValueError("Footprint contains unsupported copper graphics")
    pads = [part for part in node if isinstance(part, list) and part and str(part[0]) == "pad"]
    numbers = {str(pad[1]) for pad in pads if len(pad) > 1 and pad[1]}
    pins = component["pins"].keys()
    if not pads or not pins <= numbers:
        raise ValueError("Footprint does not contain every specified pin")
    if component.get("assembly") == "board-only" and pins != numbers:
        raise ValueError("A board-only feature must specify all numbered pads as pins")
    geometry = [_pad_geometry(pad, component) for pad in pads]
    if project and zones:
        area = _placed_keepout(zones[0], component)
        for pad, (shape, center, _) in zip(pads, geometry):
            if shape.intersects(area):
                raise ValueError(f"Pad {pad[1]} intersects its antenna keepout")
            if str(pad[2]) != "smd" and _drilled_pad(pad, component, shape, center)["hole"].placement_outline().intersects(area):
                raise ValueError(f"Pad {pad[1]} drill intersects its antenna keepout")
    return node, pads, geometry


def _sanitize(node, prefix):
    result = []
    for index, part in enumerate(node):
        if isinstance(part, list) and part:
            tag = str(part[0])
            if tag in {"uuid", "tstamp"} or (tag == "net" and str(node[0]) != "zone"):
                continue
            if tag == "model" and (
                len(part) < 2 or not isinstance(part[1], str)
                or not STOCK_MODEL.fullmatch(part[1])
            ):
                continue
            part = _sanitize(part, f"{prefix}:{index}")
            # Pad properties (e.g. pad_prop_heatsink) are enums, not graphical objects.
            if str(node[0]) == "footprint" and tag in {
                "pad", "fp_line", "fp_arc", "fp_circle", "fp_rect", "fp_poly", "fp_text", "property", "zone"
            }:
                part.append([S("uuid"), _uuid(f"{prefix}:{index}")])
        result.append(part)
    return result


def _courtyard_curve(part):
    try:
        return drawn(part)
    except ZeroDivisionError:
        raise ValueError(f"its courtyard uses {part[0]}, which Trace cannot measure") from None
    except (ValueError, TypeError, IndexError):
        raise ValueError("its courtyard has a shape without coordinates") from None


def _courtyard(node, component):
    points, curves = [], []
    for part in node:
        if not isinstance(part, list) or not part:
            continue
        layer = _item(part, "layer")
        if not layer or len(layer) < 2 or layer[1] not in {"F.CrtYd", "B.CrtYd"}:
            continue
        kind = str(part[0])
        if kind in {"fp_circle", "fp_arc"}:
            curves.append(_courtyard_curve(part))
            continue
        if kind not in {"fp_line", "fp_rect", "fp_poly"}:
            raise ValueError(f"its courtyard uses {kind}, which Trace cannot measure")
        coordinates = [item for item in part if isinstance(item, list) and item
                       and str(item[0]) in {"start", "end"}]
        pts = _item(part, "pts")
        if pts:
            coordinates.extend(item for item in pts[1:] if isinstance(item, list)
                               and item and str(item[0]) == "xy")
        if not coordinates or any(len(item) < 3 for item in coordinates):
            raise ValueError("its courtyard has a shape without coordinates")
        points.extend((float(item[1]), float(item[2])) for item in coordinates)
    if not points and not curves:
        return None
    if points:
        xs, ys = zip(*points)
        straight_box = box(min(xs), min(ys), max(xs), max(ys))
        if not curves:
            shape = straight_box
        else:
            shape = unary_union([*curves, straight_box]).convex_hull
    else:
        shape = unary_union(curves).convex_hull
    shape = affinity.rotate(shape, float(component.get("rotation", 0)), origin=(0, 0))
    return affinity.translate(shape, float(component["x"]), float(component["y"]))


def _pad_net(component, pin):
    net = component["pins"].get(pin)
    if net == "":
        return f"unconnected-({component['ref']}-Pad{pin})"
    return net or ""


def _exclude_from_assembly(node):
    attributes = _item(node, "attr")
    if attributes is None:
        attributes = [S("attr")]
        node.insert(node.index(_item(node, "layer")) + 1, attributes)
    for flag in (S("exclude_from_pos_files"), S("exclude_from_bom")):
        if flag not in attributes:
            attributes.append(flag)


def _silkscreen_text(label):
    bottom = label["side"] == "bottom"
    height = label["height"]
    effects = [S("effects"), [S("font"), [S("size"), height, height], [S("thickness"), label["line_width"]]]]
    if bottom:
        effects.append([S("justify"), S("mirror")])
    # KiCad turns counterclockwise as seen from the top.
    angle = (label["rotation"] if bottom else -label["rotation"]) % 360
    return [S("gr_text"), label["text"], [S("at"), label["x"], label["y"], angle],
            [S("layer"), "B.SilkS" if bottom else "F.SilkS"], effects, [S("uuid"), _uuid("label:" + label["id"])]]


class PlacedPart(NamedTuple):
    """Board coordinates for pads as routers and copper checks see them, keepouts, and courtyard."""

    pads: list[dict]
    keepouts: list[Polygon]
    courtyard: Polygon | None


def _placed_pads(component, pads, geometry):
    result, counts = [], {}
    for pad, (shape, center, front) in zip(pads, geometry):
        number = str(pad[1])
        no_connect = component["pins"].get(number) == ""
        net = _pad_net(component, number)
        if no_connect:
            count = counts.get(number, 0)
            counts[number] = count + 1
            if count:
                net = f"{net}_{count}"
        stencil_only = (not pad[1] and str(pad[2]) == "smd"
                        and set(_item(pad, "layers")[1:]) <= {"F.Paste", "B.Paste", "F.Mask", "B.Mask"})
        through = str(pad[2]) != "smd"
        drill = _drilled_pad(pad, component, shape, center) if through else {}
        stamp = {}
        if str(component.get("footprint", "")).startswith("Project:") and str(pad[3]) in {"circle", "oval"}:
            rectangular = list(pad)
            rectangular[3] = S("rect")
            stamp["fingerprint_shape"] = _pad_geometry(rectangular, component)[0]
            if through and "copper_shape" in drill:
                legacy_drill = _drilled_pad(pad, component, stamp["fingerprint_shape"], center)
                stamp["fingerprint_copper_shape"] = legacy_drill["copper_shape"]
        result.append({"net": net, "ref": component["ref"], "number": number, "no_connect": no_connect,
                       "shape": shape, "center": center, "front": front,
                       "through": through, "stencil_only": stencil_only, **drill, **stamp})
    return result


def _pad_envelope(pads):
    shapes = [pad["shape"] for pad in pads]
    for pad in pads:
        if hole := pad.get("hole"):
            shapes.append(hole.placement_outline())
            if "copper_shape" in pad and (copper := pad_copper(pad)) is not None:
                shapes.append(copper)
    return unary_union(shapes).convex_hull


def _placed_keepout(zone, component):
    pts = _item(_item(zone, "polygon"), "pts")
    area = Polygon([(float(point[1]), float(point[2])) for point in pts[1:]])
    area = affinity.rotate(area, float(component.get("rotation", 0)), origin=(0, 0))
    return affinity.translate(area, float(component["x"]), float(component["y"]))


def place_part(component: dict, project_footprints=None) -> PlacedPart:
    """Read a part's placed geometry, raising one of UNUSABLE_FOOTPRINT for an unusable footprint."""
    node, pads, geometry = _prepare(component, project_footprints)
    keepouts = [_placed_keepout(part, component) for part in node
                if isinstance(part, list) and part and str(part[0]) == "zone"]
    return PlacedPart(_placed_pads(component, pads, geometry), keepouts, _courtyard(node, component))


def _leaves_fewer_nets_open(grid_findings, simple_findings):
    """Both routers report one finding per open net, unless the grid router stopped early."""
    return (all(finding["code"] == "route_blocked" for finding in grid_findings)
            and len(grid_findings) < len(simple_findings))


def _no_connects(design):
    """Every pad the design lists with an empty net, as (ref, pad number)."""
    return {(component["ref"], pin) for component in design["components"]
            for pin, net in component["pins"].items() if net == ""}


class Board(NamedTuple):
    """What writing a board found, and the fingerprint to store if its routing was stamped under an earlier listing."""

    findings: list[dict]
    restamped: str | None


def generate_pcb(design: dict, dest: Path) -> list[dict]:
    """Write a board and return placement, footprint and routing findings."""
    return write_board(design, dest).findings


class _BoardRouting(NamedTuple):
    traces: list
    vias: list
    findings: list
    restamped: str | None


def _select_board_routing(design, all_pads, keepouts, width, height, layers, unplated_holes,
                          earlier_no_connects, strict_routing, fingerprint_supplied):
    findings = []
    restamped = None
    explicit = design.get("routing")
    if explicit:
        from . import routed

        fingerprints = routed.Fingerprints(all_pads, keepouts, width, height)
        stored = explicit["fingerprint"]
        listed = _no_connects(design)
        stamped_as_listed = (strict_routing and not fingerprint_supplied) or stored in (
            fingerprints.current, fingerprints.naming(listed))
        # Legacy stamps never included drills; re-check them against native holes even when they bind.
        stamped_legacy = not stamped_as_listed and stored in (
            fingerprints.naming((), legacy=True), fingerprints.naming(listed, legacy=True))
        # Only an exact hash binds the copper; earlier revisions merely say which pads to name.
        stamped_earlier = None
        if not strict_routing and not (stamped_as_listed or stamped_legacy):
            stamped_earlier = fingerprints.after_earlier(stored, earlier_no_connects)
        stale = not (stamped_as_listed or stamped_legacy or stamped_earlier)
        if not stale:
            traces, vias, route_findings = routed.validate(
                explicit, all_pads, keepouts, width, height,
                strict=strict_routing, unplated_holes=unplated_holes)
            # A pad the design no longer lists blocks every layer: copper that passed under it is stale, not wrong.
            stale = not strict_routing and bool(route_findings) and not routed.validate(
                explicit, routed.unlisted_as_no_connects(all_pads), keepouts, width, height)[2]
        if stale:
            if strict_routing:
                route_findings = [_finding("routing_stale", "Routing fingerprint does not match current pad and keepout geometry.")]
                traces, vias = [], []
            else:
                findings.append({"severity": "warning", "code": "routing_stale",
                                 "message": "The saved routing no longer fits the pads or keepouts. "
                                            "Its copper was left out and the regular router was used."})
                explicit = None
        elif not route_findings:
            # Keep supplied legacy stamps on strict roundtrips and preserve the format of historical restamps.
            restamped = fingerprints.current if strict_routing and not stamped_legacy else stamped_earlier
    if not explicit and layers == 4:
        traces, vias, route_findings = route_multilayer(all_pads, keepouts, width, height)
    elif not explicit:
        segments, route_findings = route_nets(all_pads, keepouts, width, height)
        traces = [(*segment, TRACE_WIDTH, "F.Cu") for segment in segments]
        vias = []
        if route_findings:
            both_sides = route_multilayer(all_pads, keepouts, width, height, TWO_LAYERS)
            if _leaves_fewer_nets_open(both_sides[2], route_findings):
                traces, vias, route_findings = both_sides
    findings.extend(route_findings)
    return _BoardRouting(traces, vias, findings, restamped)


def write_board(design: dict, dest: Path, earlier_no_connects=(), *, strict_routing=False, fingerprint_supplied=False) -> Board:
    """Write a board. Routing stamped while the pads of one of earlier_no_connects were the no-connects still binds."""
    from .artwork import adjusted_node, edits_by_ref

    artwork = edits_by_ref(design)
    findings, all_pads, shapes = [], [], []
    unplated_holes = {}
    restamped = None
    width, height = float(design["width"]), float(design["height"])
    board_area = box(0, 0, width, height)
    keepouts, embedded_keepouts = [], []
    for keepout in design.get("constraints", {}).get("keepouts", []):
        x, y, w, h = (float(keepout[key]) for key in ("x", "y", "width", "height"))
        if w <= 0 or h <= 0:
            findings.append(_finding("invalid_keepout", "Keepout dimensions must be positive."))
            continue
        keepouts.append(box(x, y, x + w, y + h))
    net_names = sorted({_pad_net(comp, pin) for comp in design["components"] for pin in comp["pins"]})
    nets = {net: index + 1 for index, net in enumerate(net_names)}
    footprints = []
    routing_safe = True
    for component in design["components"]:
        ref = component["ref"]
        try:
            node, pads, geometry = _prepare(component, design.get("project_footprints"))
            placed_pads = _placed_pads(component, pads, geometry)
            holes = {
                index: affinity.rotate(hole(pad, item[1]), float(component.get("rotation", 0)), origin=item[1])
                for index, (pad, item) in enumerate(zip(pads, geometry)) if str(pad[2]) == "np_thru_hole"
            } if strict_routing else {}
        except UNUSABLE_FOOTPRINT as error:
            if ref in artwork:
                raise ValueError(f"{ref}: cannot apply artwork to an unavailable footprint") from error
            findings.append(_finding("footprint_unavailable", f"{ref}: {footprint_problem(error)}; approximate pads are schematic-review-only. Choose an available name or supply project geometry.", ref))
            node = _approximate(component)
            pads = [part for part in node if isinstance(part, list) and part and str(part[0]) == "pad"]
            geometry = [_pad_geometry(pad, component) for pad in pads]
            placed_pads = _placed_pads(component, pads, geometry)
            routing_safe = False
            holes = {}
        identifier = component["footprint"]
        if ref in artwork:
            identifier, node = adjusted_node(node, artwork[ref])
        for zone in (part for part in node if isinstance(part, list) and part and str(part[0]) == "zone"):
            pts = _item(_item(zone, "polygon"), "pts")
            area = _placed_keepout(zone, component)
            # KiCad stores footprint zone vertices in board coordinates, unlike pads.
            for point, (x, y) in zip(pts[1:], area.exterior.coords):
                point[1:3] = [round(x, 6), round(y, 6)]
            embedded_keepouts.append((ref, area))
        node = _sanitize(node, ref)
        if not str(node[1]).startswith("SCHEMATIC"):
            node[1] = identifier
        if component.get("assembly") == "board-only":
            _exclude_from_assembly(node)
        fab_reference = any(
            isinstance(text, list) and len(text) >= 3 and str(text[0]) == "fp_text"
            and text[2] == "${REFERENCE}" and _item(text, "layer") == [S("layer"), "F.Fab"]
            and not _item(text, "hide") for text in node
        )
        for part in node:
            if isinstance(part, list) and len(part) >= 3:
                if str(part[0]) == "property" and part[1] in {"Reference", "Value"}:
                    part[2] = ref if part[1] == "Reference" else component["value"]
                    if (fab_reference and design.get("constraints", {}).get("assembly_references_only")
                            and not _item(part, "hide")):
                        part.append([S("hide"), S("yes")])
                elif str(part[0]) == "fp_text" and str(part[1]) in {"reference", "value"}:
                    part[2] = ref if str(part[1]) == "reference" else component["value"]
        node = [part for part in node if not (isinstance(part, list) and part and str(part[0]) in {"at", "path"})]
        # KiCad rotates already-parsed pads when it encounters the footprint transform.
        node.insert(node.index(_item(node, "layer")) + 1,
                    [S("at"), component["x"], component["y"], -float(component.get("rotation", 0))])
        node.extend([[S("uuid"), _uuid("footprint:" + ref)],
                     [S("path"), "/" + _uuid(ref)]])
        board_pads = [part for part in node if isinstance(part, list) and part and str(part[0]) == "pad"]
        unplated_holes.update({len(all_pads) + index: shape for index, shape in holes.items()})
        for pad, placed_pad in zip(board_pads, placed_pads):
            at = _item(pad, "at")
            angle = float(at[3]) if len(at) > 3 else 0
            if len(at) > 3:
                at[3] = angle - float(component.get("rotation", 0))
            elif component.get("rotation", 0):
                at.append(-float(component["rotation"]))
            net = placed_pad["net"]
            if placed_pad["no_connect"] and net != _pad_net(component, placed_pad["number"]):
                nets[net] = len(nets) + 1
            if net:
                pad.append([S("net"), nets[net], net])
        all_pads.extend(placed_pads)
        pad_envelope = _pad_envelope(placed_pads)
        footprint_shape = pad_envelope
        try:
            courtyard = _courtyard(node, component)
            if courtyard is None:
                findings.append({"severity": "warning", "code": "courtyard_missing",
                                 "message": f"{ref}: placement checked using pad envelope only.", "ref": ref})
            else:
                footprint_shape = unary_union([footprint_shape, courtyard]).convex_hull
        except (ValueError, TypeError) as error:
            findings.append(_finding("courtyard_unsupported", f"{ref}: {error}; placement cannot be verified "
                                     "and the board stays unrouted until the footprint is replaced.", ref))
        if not board_area.covers(pad_envelope):
            findings.append(_finding("placement_out_of_bounds", f"{ref}: pads or drills extend outside the board.", ref))
        elif not board_area.covers(footprint_shape):
            findings.append({"severity": "warning", "code": "courtyard_overhang", "ref": ref,
                             "message": f"{ref}: courtyard crosses the board edge. Check mechanical clearance."})
        if any(footprint_shape.intersects(area) for area in keepouts):
            findings.append(_finding("placement_keepout", f"{ref}: pads intersect a keepout.", ref))
        for other_ref, other_shape in shapes:
            if footprint_shape.intersects(other_shape):
                findings.append(_finding("placement_overlap", f"{ref} overlaps {other_ref}.", ref))
        shapes.append((ref, footprint_shape))
        footprints.append(node)
    design_keepouts = keepouts.copy()
    for owner, area in embedded_keepouts:
        for ref, shape in shapes:
            if ref != owner and shape.intersects(area):
                findings.append(_finding("placement_keepout", f"{ref}: footprint intersects {owner} keepout.", ref))
        keepouts.append(area)
    layers = int(design.get("layers", 2))
    if layers < 2 or layers > 32 or layers % 2:
        findings.append(_finding("invalid_layers", "Copper layer count must be even and between 2 and 32."))
        layers = 2
    plane_cutouts = []
    for index, cutout in enumerate(design.get("constraints", {}).get("plane_cutouts", [])):
        x, y, w, h = (float(cutout[key]) for key in ("x", "y", "width", "height"))
        if w < MIN_PLANE_CUTOUT_MM or h < MIN_PLANE_CUTOUT_MM or not board_area.covers(box(x, y, x + w, y + h)) or layers != 4 or "GND" not in nets:
            findings.append(_finding("invalid_plane_cutout", f"Plane cutout dimensions must be at least {MIN_PLANE_CUTOUT_MM} mm, lie inside the board, and have a four-layer GND plane."))
            continue
        plane_cutouts.append((index, box(x, y, x + w, y + h)))
    copper_layers = [[0, "F.Cu", S("signal")]]
    copper_layers.extend([index, f"In{index}.Cu", S("signal")] for index in range(1, layers - 1))
    copper_layers.append([31, "B.Cu", S("signal")])
    board = [S("kicad_pcb"), [S("version"), PCB_FORMAT_VERSION], [S("generator"), S("trace")],
             [S("general"), [S("thickness"), 1.6]], [S("paper"), "A4"],
             [S("layers"), *copper_layers,
              [44, "Edge.Cuts", S("user")], [36, "B.SilkS", S("user")],
              [37, "F.SilkS", S("user")], [38, "B.Mask", S("user")],
              [39, "F.Mask", S("user")], [34, "B.Paste", S("user")],
              [35, "F.Paste", S("user")], [46, "B.CrtYd", S("user")],
              [47, "F.CrtYd", S("user")], [48, "B.Fab", S("user")],
              [49, "F.Fab", S("user")]],
             [S("setup")], [S("net"), 0, ""]]
    board.extend([S("net"), number, name] for name, number in nets.items())
    board.extend(footprints)
    corners = [(0, 0), (width, 0), (width, height), (0, height), (0, 0)]
    for index, (start, end) in enumerate(itertools.pairwise(corners)):
        board.append([S("gr_line"), [S("start"), *start], [S("end"), *end],
                      [S("stroke"), [S("width"), 0.05], [S("type"), S("default")]],
                      [S("layer"), "Edge.Cuts"], [S("uuid"), _uuid(f"edge:{index}")]])
    for label in design.get("silkscreen", []):
        board.append(_silkscreen_text(label))
        if label["x"] > width or label["y"] > height:
            findings.append({"severity": "warning", "code": "silk_off_board",
                             "message": f"Label {label['id']} ({label['text']}) lies outside the board and will not be printed."})
    for index, area in enumerate(design_keepouts):
        x1, y1, x2, y2 = area.bounds
        board.append([
            S("zone"), [S("net"), 0], [S("net_name"), ""], [S("layers"), "*.Cu"],
            [S("uuid"), _uuid(f"zone:keepout:{index}")], [S("hatch"), S("edge"), 0.508],
            [S("connect_pads"), [S("clearance"), 0]], [S("min_thickness"), 0.254],
            [S("keepout"), *([S(kind), S("not_allowed")]
                             for kind in ("tracks", "vias", "pads", "copperpour", "footprints"))],
            [S("polygon"), [S("pts"), *([S("xy"), *point] for point in
                                        ((x1, y1), (x2, y1), (x2, y2), (x1, y2)))]],
        ])
    for index, area in plane_cutouts:
        x1, y1, x2, y2 = area.bounds
        board.append([
            S("zone"), [S("net"), 0], [S("net_name"), ""], [S("layer"), "In1.Cu"],
            [S("uuid"), _uuid(f"zone:plane-cutout:{index}")], [S("hatch"), S("edge"), 0.508],
            [S("connect_pads"), [S("clearance"), 0]], [S("min_thickness"), 0.254],
            [S("keepout"), *([S(kind), S("not_allowed" if kind == "copperpour" else "allowed")]
                             for kind in ("tracks", "vias", "pads", "copperpour", "footprints"))],
            [S("polygon"), [S("pts"), *([S("xy"), *point] for point in
                                        ((x1, y1), (x2, y1), (x2, y2), (x1, y2)))]],
        ])
    if layers == 4 and "GND" in nets:
        board.append([
            S("zone"), [S("net"), nets["GND"]], [S("net_name"), "GND"],
            [S("layer"), "In1.Cu"], [S("uuid"), _uuid("zone:ground-plane")],
            [S("connect_pads"), S("yes"), [S("clearance"), 0.2]],
            [S("min_thickness"), 0.2], [S("filled_areas_thickness"), S("no")],
            [S("fill"), S("yes"), [S("thermal_gap"), 0.5], [S("thermal_bridge_width"), 0.5],
             [S("island_removal_mode"), 0]],
            [S("polygon"), [S("pts"), *([S("xy"), *point] for point in corners[:-1])]],
        ])
    if design.get("autoroute"):
        if routing_safe and not any(f["severity"] == "error" for f in findings):
            traces, vias, route_findings, restamped = _select_board_routing(
                design, all_pads, keepouts, width, height, layers, unplated_holes,
                earlier_no_connects, strict_routing, fingerprint_supplied)
            findings.extend(route_findings)
            for index, (net, start, end, thickness, layer) in enumerate(traces):
                board.append([S("segment"), [S("start"), *start], [S("end"), *end],
                              [S("width"), thickness], [S("layer"), layer],
                              [S("net"), nets[net]], [S("uuid"), _uuid(f"segment:{index}")]])
            for index, (net, x, y) in enumerate(vias):
                board.append([S("via"), [S("at"), x, y], [S("size"), 2 * VIA_RADIUS_MM], [S("drill"), VIA_DRILL_MM],
                              [S("layers"), "F.Cu", "B.Cu"], [S("net"), nets[net]],
                              [S("uuid"), _uuid(f"via:{index}")]])
        else:
            errors = [f for f in findings if f["severity"] == "error"]
            reasons = list(dict.fromkeys(f"{f['ref']} {f['code']}" if f.get("ref") else f["code"] for f in errors))
            description = ", ".join(reasons[:5])
            if len(reasons) > 5:
                description += f" and {len(reasons) - 5} more"
            findings.append({"severity": "warning", "code": "route_unsupported",
                             "message": f"Routing skipped until these errors are fixed: {description}."})
    dest.write_text(sexpdata.dumps(board) + "\n")
    return Board(findings, restamped)
