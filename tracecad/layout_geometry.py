"""JSON descriptions of routing rules and placed footprint geometry."""

from collections import Counter

from . import multilayer, routing
from .pcb import UNUSABLE_FOOTPRINT, footprint_problem, place_part
from .routed import MAX_REPORTED


def _stackup(stack, edge, ground, own):
    return {
        "layers": [multilayer.LAYERS[layer] for layer in stack.layers],
        "signal_track_mm": stack.signal_width,
        "power_track_mm": multilayer.POWER_WIDTH_MM,
        "clearance_mm": stack.clearance,
        "edge_clearance_mm": edge,
        "ground_plane": ground,
        "own_copper": own,
    }


def rules(pending_jobs: dict) -> dict:
    """Describe the routing rules and current job limits."""
    from . import board_import, engine, fabrication, repair

    return {
        "coordinates": "mm from the board's top-left corner, y down; rotation turns a part clockwise, seen from the front",
        "four_layers": _stackup(multilayer.FOUR_LAYERS, multilayer.EDGE_CLEARANCE_MM,
                                multilayer.LAYERS[multilayer.GROUND_PLANE], True),
        "two_layers": {**_stackup(multilayer.TWO_LAYERS, routing.EDGE_CLEARANCE, None, False),
                       "note": f"The simple router first attempts nets with exactly two front pads at {routing.TRACE_WIDTH:g} mm, including power nets."},
        "via": {"diameter_mm": 2 * multilayer.VIA_RADIUS_MM, "drill_mm": multilayer.VIA_DRILL_MM,
                "layers": "all", "note": "Vias keep clearance from every pad and via, including their own net."},
        "hole_clearance_mm": routing.HOLE_CLEARANCE_MM,
        "power_nets": {"pattern": multilayer.POWER_NET.pattern, "case_sensitive": False,
                       "note": "Only track width depends on whether a net matches this pattern."},
        "pads": "For copper you submit, a pad blocks its side, a paste opening only vias, and a through-hole or unlisted pad every layer; list an unused pad with an empty net to free the other layers.",
        "automatic_router": {"max_board_mm": multilayer.MAX_BOARD_MM, "max_pads": multilayer.MAX_PADS,
                             "note": "On a two-layer board beyond these limits a simple router still tries the nets with exactly two front pads."},
        "checked_edits": {
            "tool": "pcb_edit_check", "apply": "pcb_route_apply", "artwork": "pcb_artwork", "fit": "pcb_fit",
            "repair": {"layers": 4, "max_board_mm": multilayer.MAX_BOARD_MM, "max_pads": repair.MAX_REPAIR_PADS,
                       "max_nets": repair.MAX_SELECTED_NETS, "max_selected_pads": repair.MAX_SELECTED_PADS,
                       "note": "Select complete nets. An optional area must contain their pads and existing copper."},
            "import": {"layers": 4, "max_board_bytes": board_import.MAX_BOARD_BYTES,
                       "note": "Start from the checked board of the same revision. Keep track widths, via sizes and nets."},
        },
        "own_copper": {"tool": "pcb_route_check", "max_segments": engine.MAX_ROUTING_SEGMENTS,
                       "max_vias": engine.MAX_ROUTING_VIAS, "max_reported_problems": MAX_REPORTED,
                       "widths": "Set net_widths_mm per net or add a seventh width_mm field to a segment; segment width overrides the net default. Widths must be 0.20..10.0 mm.",
                       "note": "Every net with two or more pads needs copper except GND when all its pads are through-hole and connected by the plane; only GND may use In1.Cu, and only four layers are supported."},
        "pending_jobs": pending_jobs,
        "manufacturing_profiles": fabrication.capabilities_summary(),
    }


def _box(shape):
    return [round(value, 4) for value in shape.bounds] if shape is not None else None


def _pad(pad):
    shape = routing.pad_copper(pad)
    left, top, right, bottom = (shape if shape is not None else pad["hole"].placement_outline()).bounds
    x, y = pad["center"]
    if shape is not None and "copper_shape" in pad:
        original_center = pad["shape"].centroid
        x += shape.centroid.x - original_center.x
        y += shape.centroid.y - original_center.y
    result = {"number": pad["number"], "kind": "aperture" if pad["stencil_only"] else "through" if pad["through"] else "smd",
            "x": round(x, 4), "y": round(y, 4), "width": round(right - left, 4), "height": round(bottom - top, 4)}
    if hole := pad.get("hole"):
        result["drill"] = {"axis_mm": [[round(x, 4), round(y, 4)] for x, y in hole.axis.coords],
                           "radius_mm": round(hole.radius, 4), "plated": hole.plated}
    return result


def _board_pad(pad):
    layers = multilayer._pad_layers(pad)
    blocks = ("all" if pad.get("hole") else "vias") if not layers else (
        "all" if len(layers) > 1 else multilayer.LAYERS[layers[0]])
    return {**_pad(pad), "net": "" if pad["no_connect"] else pad["net"], "blocks": blocks}


def footprint(identifier: str) -> dict:
    """Describe a footprint at its origin without rotation."""
    try:
        placed = place_part({"ref": "X1", "footprint": identifier, "x": 0, "y": 0, "rotation": 0, "pins": {}})
    except UNUSABLE_FOOTPRINT as error:
        return {"footprint": identifier, "usable": False, "reason": footprint_problem(error)}
    result = {"footprint": identifier, "usable": True, "courtyard": _box(placed.courtyard),
              "pads": [_pad(pad) for pad in placed.pads]}
    if placed.keepouts:
        result["keepouts"] = [_box(shape) for shape in placed.keepouts]
    return result


def _part(component, include_pads, project_footprints):
    item = {"ref": component["ref"], "footprint": component["footprint"],
            "x": round(component["x"], 4), "y": round(component["y"], 4),
            "rotation": round(component.get("rotation", 0), 4)}
    try:
        placed = place_part(component, project_footprints)
    except UNUSABLE_FOOTPRINT as error:
        item.update(usable=False, reason=footprint_problem(error))
        return item, None
    item.update(courtyard=_box(placed.courtyard), pad_count=len(placed.pads))
    if include_pads:
        item["pads"] = [_board_pad(pad) for pad in placed.pads]
    return item, placed


def _nets(pads):
    counts = Counter(pad["net"] for pad in pads if pad["net"] and not pad["no_connect"])
    return {
        "power": sorted(net for net, count in counts.items() if count >= 2 and multilayer.POWER_NET.match(net)),
        "signal": sorted(net for net, count in counts.items() if count >= 2 and not multilayer.POWER_NET.match(net)),
        "single_pad": sorted(net for net, count in counts.items() if count == 1),
    }


def _router(design, pads, unavailable):
    reason = (f"Unusable footprints for: {', '.join(unavailable)}." if unavailable
              else multilayer.beyond_limits(len(pads), design["width"], design["height"]))
    if reason and not unavailable and design["layers"] == 2:
        reason += " Switch this one to four layers with pcb_board first."
    return {"within_limits": reason is None, "reason": reason}


def board(design: dict, refs: list[str] | None = None) -> dict:
    """Describe the board and, when requested, selected parts' pads."""
    known_refs = {component["ref"] for component in design["components"]}
    for ref in refs or []:
        if ref not in known_refs:
            raise ValueError(f"Unknown reference: {ref}")
    components, pads, unavailable = [], [], []
    keepouts = [[round(value, 4) for value in (item["x"], item["y"], item["x"] + item["width"], item["y"] + item["height"])]
                for item in design.get("constraints", {}).get("keepouts", [])]
    for component in design["components"]:
        item, placed = _part(component, refs is not None and component["ref"] in refs,
                             design.get("project_footprints"))
        if placed is None:
            unavailable.append(component["ref"])
        else:
            pads.extend(placed.pads)
            keepouts.extend(_box(shape) for shape in placed.keepouts)
        if refs is None or component["ref"] in refs:
            components.append(item)
    return {"width": round(design["width"], 4), "height": round(design["height"], 4), "layers": design["layers"],
            "pad_count": len(pads), "automatic_router": _router(design, pads, unavailable), "nets": _nets(pads),
            "keepouts": keepouts, "components": components}


def copper(path) -> dict:
    """Read effective tracks and vias from the exact saved native board bytes."""
    import hashlib

    import sexpdata

    from .sim.parasitics import kicad
    from .sim.parasitics.stack import number
    from .sim.parity import _children, _net_table

    data = path.read_bytes()
    root = sexpdata.loads(data.decode("utf-8"))
    table = _net_table(root)
    items = {kind: _children(root, kind) for kind in ("segment", "via")}
    names = table or {net[1]: net[1] for group in items.values() for item in group
                      for net in _children(item, "net") if isinstance(net[1], str)}

    def identity(item, kind, index):
        ids = _children(item, "uuid") or _children(item, "tstamp")
        return str(ids[0][1]) if ids else f"{kind}-{index}"

    tracks = [{"id": identity(item, "track", index), "net": kicad.routed_net(item, names),
               "from_mm": kicad.coordinate(item, "start"), "to_mm": kicad.coordinate(item, "end"),
               "layer": kicad.layer(item), "width_mm": number(kicad.only(item, "width")[1])}
              for index, item in enumerate(items["segment"])]
    vias = [{"id": identity(item, "via", index), "net": kicad.routed_net(item, names),
             "at_mm": kicad.coordinate(item, "at"), "diameter_mm": number(kicad.only(item, "size")[1]),
             "drill_mm": number(kicad.only(item, "drill")[1])}
            for index, item in enumerate(items["via"])]
    return {"tracks": tracks, "vias": vias, "board_sha256": hashlib.sha256(data).hexdigest()}
