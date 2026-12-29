"""Import only the placement and fixed-size copper that Trace can regenerate."""

import math
from collections import Counter
from copy import deepcopy

import sexpdata

from . import multilayer
from .sim.parity import _children, _net_table, _reference

MAX_BOARD_BYTES = 8 * 1024 * 1024
_IGNORED = {"uuid", "tstamp", "filled_polygon", "fill_segments"}


def parse(text: str) -> list:
    if len(text.encode()) > MAX_BOARD_BYTES:
        raise ValueError("Board exceeds 8 MiB")
    try:
        root = sexpdata.loads(text)
    except (ValueError, AssertionError, RecursionError, IndexError, sexpdata.ExpectClosingBracket) as error:
        raise ValueError("Invalid KiCad board") from error
    if (not isinstance(root, list) or not root or str(root[0]) != "kicad_pcb"
            or any(not isinstance(node, list) or not node for node in root[1:])):
        raise ValueError("Expected one KiCad board")
    return root


def _one(node: list, name: str) -> list:
    items = list(_children(node, name))
    if len(items) != 1:
        raise ValueError(f"Expected one {name} in {node[0]}")
    return items[0][1:]


def _numbers(values, count):
    if len(values) != count or any(type(x) not in (int, float) or not math.isfinite(x) for x in values):
        raise ValueError("Invalid copper or placement coordinates")
    return values


def _net(node, table):
    key, = _one(node, "net")
    name = table.get(key) if type(key) is int else key
    if not isinstance(name, str) or not name or (table and name not in table.values()):
        raise ValueError("Unknown copper net")
    return name


def _supported(node, keys):
    for item in node[1:]:
        if not isinstance(item, list) or not item or str(item[0]) not in keys | {"uuid", "tstamp"}:
            raise ValueError(f"Unsupported {node[0]} feature")


def copper(root: list) -> dict:
    table = _net_table(root)
    segments, vias = [], []
    for node in _children(root, "segment"):
        _supported(node, {"net", "layer", "start", "end", "width"})
        name = _net(node, table)
        layer, = _one(node, "layer")
        if _one(node, "width") != [multilayer.FOUR_LAYERS.track_width(name)]:
            raise ValueError(f"Unsupported track width for {name}")
        segments.append([name, *_numbers(_one(node, "start"), 2), *_numbers(_one(node, "end"), 2), layer])
    for node in _children(root, "via"):
        _supported(node, {"net", "at", "drill", "size", "layers"})
        name = _net(node, table)
        if (_one(node, "size") != [2 * multilayer.VIA_RADIUS_MM]
                or _one(node, "drill") != [multilayer.VIA_DRILL_MM]
                or _one(node, "layers") != ["F.Cu", "B.Cu"]):
            raise ValueError(f"Unsupported via for {name}")
        vias.append([name, *_numbers(_one(node, "at"), 2)])
    return {"segments": segments, "vias": vias}


def _parts(root):
    parts = {}
    for node in _children(root, "footprint"):
        ref = _reference(node)
        if not ref or ref in parts:
            raise ValueError("Missing or ambiguous footprint reference")
        parts[ref] = node
    return parts


def _placement(node):
    at = _one(node, "at")
    x, y, angle = _numbers([*at, 0] if len(at) == 2 else at, 3)
    if angle % 90:
        raise ValueError("Only orthogonal rotations are supported")
    return {"x": x, "y": y, "rotation": int(-angle % 360)}


def _signature(item):
    if not isinstance(item, list):
        return item
    return tuple(_signature(child) for child in item
                 if not (isinstance(child, list) and child and str(child[0]) in _IGNORED))


def _fixed(root):
    return Counter(_signature(item) for item in root[1:] if isinstance(item, list) and item
                   and str(item[0]) not in {"footprint", "segment", "via", "generator", "generator_version"})


def _local(node):
    """Put the few board-coordinate fields of a native footprint back in its local frame."""
    placement = _placement(node)
    angle = placement["rotation"]
    node = deepcopy(node)
    node.remove(next(iter(_children(node, "at"))))
    for pad in _children(node, "pad"):
        at = next(iter(_children(pad, "at")))
        local = ((at[3] if len(at) == 4 else 0) + angle) % 360
        at[3:] = [local]
    for zone in _children(node, "zone"):
        for polygon in _children(zone, "polygon"):
            for pts in _children(polygon, "pts"):
                for point in _children(pts, "xy"):
                    x, y = point[1] - placement["x"], point[2] - placement["y"]
                    u, v = {0: (x, y), 90: (y, -x), 180: (-x, -y), 270: (-y, x)}[angle]
                    point[1:3] = [round(u, 6), round(v, 6)]
    return _signature(node)


def import_board(design: dict, base: list, edited: list) -> dict:
    if design["layers"] != 4:
        raise ValueError("KiCad placement and routing import requires four layers")
    before, after = _parts(base), _parts(edited)
    if before.keys() != after.keys() or set(after) != {c["ref"] for c in design["components"]}:
        raise ValueError("Footprint references changed")
    fixed, supplied = _fixed(base), _fixed(edited)
    if fixed != supplied:
        tags = sorted({str(item[0]) for item in (fixed - supplied) + (supplied - fixed)})
        raise ValueError("Unsupported board changes: " + ", ".join(tags[:12]))
    for component in design["components"]:
        ref = component["ref"]
        if _local(before[ref]) != _local(after[ref]):
            raise ValueError(f"{ref}: footprint, artwork or netlist changed")
        component.update(_placement(after[ref]))
    return copper(edited)


def verify(design: dict, regenerated: list, routing: dict) -> None:
    parts = _parts(regenerated)
    for component in design["components"]:
        if _placement(parts[component["ref"]]) != {k: component.get(k, 0) for k in ("x", "y", "rotation")}:
            raise ValueError(f"{component['ref']}: placement did not round trip")
    if copper(regenerated) != routing:
        raise ValueError("Copper did not round trip")


def _without_artwork_positions(node):
    node = deepcopy(node)
    node[1] = ""
    for item in node:
        if not isinstance(item, list) or not item:
            continue
        layer = list(_children(item, "layer"))
        if len(layer) != 1 or layer[0][1:] not in (["F.SilkS"], ["B.SilkS"]):
            continue
        if str(item[0]) == "fp_line":
            fields = ("start", "end")
        elif str(item[0]) == "fp_text" and len(item) > 1 and str(item[1]) == "user":
            fields = ("at",)
        else:
            continue
        for field in fields:
            for coordinate in _children(item, field):
                coordinate[1:3] = [0, 0]
    return node


def verify_geometry(base: list, regenerated: list, edited_refs: set[str]) -> None:
    """Check that regeneration preserves fixed board and footprint geometry."""
    if any(not isinstance(item, list) or not item for root in (base, regenerated) for item in root[1:]):
        raise ValueError("Unsupported board feature")
    if _fixed(base) != _fixed(regenerated):
        raise ValueError("Board geometry changed")
    before, after = _parts(base), _parts(regenerated)
    if before.keys() != after.keys() or not edited_refs <= before.keys():
        raise ValueError("Footprint references changed")
    for ref in before:
        original, candidate = before[ref], after[ref]
        if ref in edited_refs:
            original, candidate = _without_artwork_positions(original), _without_artwork_positions(candidate)
        if _local(original) != _local(candidate):
            raise ValueError(f"{ref}: footprint geometry changed")
