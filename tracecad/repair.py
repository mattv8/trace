"""Bounded rerouting of selected nets while keeping all other copper fixed."""

import math

from shapely.geometry import LineString, MultiPoint, Point, box
from shapely.ops import nearest_points

from . import multilayer as ml
from .pcb import UNUSABLE_FOOTPRINT, place_part
from .routing import pad_copper

MAX_REPAIR_PADS = 4096
MAX_REPAIR_COPPER = 12000
MAX_RASTER_CELLS = 2_000_000
MAX_SELECTED_NETS = 64
MAX_SELECTED_PADS = 128
MAX_NEARBY_OBSTACLES = 12
_ROUNDOFF_MM = 2 * math.ulp(ml.MAX_BOARD_MM)


def _error(code, message):
    return {"findings": [{"severity": "error", "code": code, "message": message}]}


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _inputs(design, routing, nets, area):
    if not isinstance(design, dict) or not isinstance(routing, dict):
        raise TypeError("Design and routing must be objects.")
    width, height = design.get("width"), design.get("height")
    if not all(_number(n) and 0 < n <= ml.MAX_BOARD_MM for n in (width, height)):
        raise ValueError(f"Board dimensions must be positive and at most {ml.MAX_BOARD_MM:g} mm.")
    if design.get("layers") != 4 or not isinstance(design.get("components"), list):
        raise ValueError("Repair requires a four-layer board with components.")
    if len(design["components"]) > MAX_REPAIR_PADS:
        raise ValueError("Too many components for repair.")
    if (not isinstance(nets, list) or not nets or len(nets) > MAX_SELECTED_NETS
            or any(not isinstance(net, str) or not net for net in nets) or len(set(nets)) != len(nets)):
        raise ValueError("Select between 1 and 64 distinct named nets.")
    if set(routing) != {"segments", "vias"} or not all(isinstance(routing[k], list) for k in routing):
        raise ValueError("Routing must contain explicit segments and vias.")
    if sum(map(len, routing.values())) > MAX_REPAIR_COPPER:
        raise ValueError("Too much copper for repair.")
    for segment in routing["segments"]:
        if (not isinstance(segment, (list, tuple)) or len(segment) != 6
                or not isinstance(segment[0], str) or not segment[0]
                or not all(_number(n) for n in segment[1:5]) or segment[5] not in ml.LAYERS):
            raise ValueError("Invalid segment.")
        _, x1, y1, x2, y2, _ = segment
        if not (0 <= x1 <= width and 0 <= x2 <= width and 0 <= y1 <= height and 0 <= y2 <= height):
            raise ValueError("Segment is outside the board.")
        if (x1, y1) == (x2, y2):
            raise ValueError("Segment has zero length.")
    for via in routing["vias"]:
        if (not isinstance(via, (list, tuple)) or len(via) != 3
                or not isinstance(via[0], str) or not via[0]
                or not all(_number(n) for n in via[1:])
                or not (0 <= via[1] <= width and 0 <= via[2] <= height)):
            raise ValueError("Invalid via.")
    if area is not None and (not isinstance(area, list) or len(area) != 4 or not all(_number(n) for n in area)
                             or not (0 <= area[0] < area[2] <= width and 0 <= area[1] < area[3] <= height)):
        raise ValueError("Area must be [left, top, right, bottom] within the board.")
    return width, height


def _collect(design):
    pads, keepouts = [], []
    for component in design["components"]:
        part = place_part(component, design.get("project_footprints"))
        pads.extend(part.pads)
        keepouts.extend(part.keepouts)
        if len(pads) > MAX_REPAIR_PADS:
            raise ValueError(f"Repair supports at most {MAX_REPAIR_PADS} pads.")
    for item in design.get("constraints", {}).get("keepouts", []):
        keepouts.append(box(item["x"], item["y"], item["x"] + item["width"], item["y"] + item["height"]))
    return pads, keepouts


def _fixed_shapes(routing, selected):
    for net, x1, y1, x2, y2, layer in routing["segments"]:
        if net not in selected:
            yield net, LineString([(x1, y1), (x2, y2)]).buffer(ml.FOUR_LAYERS.track_width(net) / 2), (ml.LAYERS.index(layer),)
    for net, x, y in routing["vias"]:
        if net not in selected:
            yield net, Point(x, y).buffer(ml.VIA_RADIUS_MM), ml.ALL_LAYERS


def _block_fixed(router, routing, selected):
    raster_budget = 0
    for net, shape, layers in _fixed_shapes(routing, selected):
        min_x, min_y, max_x, max_y = shape.bounds
        raster_budget += (math.ceil((max_x - min_x + 2) / ml.GRID_MM)
                          * math.ceil((max_y - min_y + 2) / ml.GRID_MM))
        if raster_budget > MAX_RASTER_CELLS:
            raise ValueError("Fixed copper exceeds the repair raster budget.")
        signal = ml._cells_within(shape, router.stackup.margin(router.stackup.signal_width / 2))
        power = ml._cells_within(shape, router.stackup.margin(ml.POWER_WIDTH_MM / 2))
        for layer in layers:
            router._block(layer, signal, net)
            for cell in power:
                router.power_halo[layer].setdefault(cell, set()).add(net)
        router.via_blocked.update(ml._cells_within(shape, router.stackup.margin(ml.VIA_RADIUS_MM)))


def _pad_shapes(pad):
    if (copper := pad_copper(pad)) is not None:
        yield copper
    if hole := pad.get("hole"):
        yield hole.envelope


def _check_geometry_budget(shapes):
    cells = 0
    for shape in shapes:
        min_x, min_y, max_x, max_y = shape.bounds
        cells += (max(0, math.ceil((min(ml.MAX_BOARD_MM, max_x + 1) - max(0, min_x - 1)) / ml.GRID_MM + 1))
                  * max(0, math.ceil((min(ml.MAX_BOARD_MM, max_y + 1) - max(0, min_y - 1)) / ml.GRID_MM + 1)))
        if cells > MAX_RASTER_CELLS:
            raise ValueError("Pad and keepout geometry exceeds the repair raster budget.")


def _restrict_area(router, area):
    if area is None:
        return
    left, top, right, bottom = area

    def limited(current, low, high, margin):
        return (max(current[0], math.ceil((low + margin - _ROUNDOFF_MM) / ml.GRID_MM)),
                min(current[1], math.floor((high - margin + _ROUNDOFF_MM) / ml.GRID_MM)))

    router.x_range = limited(router.x_range, left, right, ml.POWER_WIDTH_MM / 2)
    router.y_range = limited(router.y_range, top, bottom, ml.POWER_WIDTH_MM / 2)
    router.via_x_range = limited(router.via_x_range, left, right, ml.VIA_RADIUS_MM)
    router.via_y_range = limited(router.via_y_range, top, bottom, ml.VIA_RADIUS_MM)


def _inside_area(area, points, radius):
    left, top, right, bottom = area
    return all(left + radius - _ROUNDOFF_MM <= x <= right - radius + _ROUNDOFF_MM
               and top + radius - _ROUNDOFF_MM <= y <= bottom - radius + _ROUNDOFF_MM
               for x, y in points)


def _copper_inside_area(area, segments, vias, selected):
    for net, x1, y1, x2, y2, _ in segments:
        if net in selected and not _inside_area(area, ((x1, y1), (x2, y2)),
                                                ml.FOUR_LAYERS.track_width(net) / 2):
            return False
    return all(net not in selected or _inside_area(area, ((x, y),), ml.VIA_RADIUS_MM)
               for net, x, y in vias)


def _blockers(routing, selected, net, terminals, pads, keepouts):
    span = MultiPoint([pad["center"] for pad in terminals]).convex_hull
    candidates = []

    def add(kind, owner, layer, shape):
        location = nearest_points(shape, span)[0]
        row = {"net": owner, "layer": layer, "x": round(location.x, 4),
               "y": round(location.y, 4), "kind": kind}
        candidates.append((shape.distance(span), row))

    for owner, x1, y1, x2, y2, layer in routing["segments"]:
        if owner not in selected:
            add("segment", owner, layer, LineString([(x1, y1), (x2, y2)]))
    for owner, x, y in routing["vias"]:
        if owner not in selected:
            add("via", owner, "all", Point(x, y))
    for pad in pads:
        if pad["net"] != net and not pad.get("stencil_only"):
            layer = "all" if pad["through"] or not pad["net"] else ("F.Cu" if pad["front"] else "B.Cu")
            add("pad", pad["net"] or None, layer, pad["shape"])
    for shape in keepouts:
        add("keepout", None, "all", shape)
    return [row for _, row in sorted(candidates, key=lambda item: item[0])[:MAX_NEARBY_OBSTACLES]]


def repair(design: dict, routing: dict, nets: list[str], area: list[float] | None = None) -> dict:
    """Propose complete copper for selected nets; the caller must perform native checks."""
    try:
        width, height = _inputs(design, routing, nets, area)
        pads, keepouts = _collect(design)
        selected = set(nets)
        pad_nets = {pad["net"] for pad in pads if pad["net"] and not pad.get("no_connect")}
        for segment in routing["segments"]:
            if segment[0] not in pad_nets or (segment[5] == "In1.Cu" and segment[0].upper() != "GND"):
                raise ValueError(f"Invalid net or layer for segment of {segment[0]}.")
        for via in routing["vias"]:
            if via[0] not in pad_nets:
                raise ValueError(f"Via names unknown net {via[0]}.")
        terminals = {net: [pad for pad in pads if pad["net"] == net and not pad.get("no_connect")
                           and not pad.get("stencil_only")] for net in nets}
        if sum(map(len, terminals.values())) > MAX_SELECTED_PADS:
            raise ValueError(f"Repair supports at most {MAX_SELECTED_PADS} selected pads.")
        for net, group in terminals.items():
            if len(group) < 2:
                raise ValueError(f"Net {net} needs at least two connected pads.")
        if area is not None:
            region = box(*area)
            if any(not region.covers(shape) for group in terminals.values() for pad in group for shape in _pad_shapes(pad)):
                raise ValueError("All selected net pads must be inside the repair area.")
            if not _copper_inside_area(area, routing["segments"], routing["vias"], selected):
                raise ValueError("Selected copper extends outside the repair area.")
        _check_geometry_budget([shape for pad in pads for shape in _pad_shapes(pad)] + keepouts)
        router = ml._Router(pads, keepouts, width, height)
        _restrict_area(router, area)
        _block_fixed(router, routing, selected)
        segments = [segment for segment in routing["segments"] if segment[0] not in selected]
        vias = [via for via in routing["vias"] if via[0] not in selected]
        for net, group in terminals.items():
            new_segments, new_vias, unconnected = router.route_net(net, group)
            if unconnected:
                obstacles = _blockers(routing, selected, net, group, pads, keepouts)
                nearby = ", ".join(f'{row["net"] or row["kind"]} ({row["x"]:g}, {row["y"]:g})'
                                   for row in obstacles)
                message = f"Net {net}: {unconnected} pad(s) could not be connected."
                if nearby:
                    message += f" Nearby obstacles (not confirmed blockers): {nearby}."
                result = _error("route_blocked", message)
                result["findings"][0]["obstacles"] = obstacles
                return result
            segments.extend([name, start[0], start[1], end[0], end[1], layer]
                            for name, start, end, _, layer in new_segments)
            vias.extend([name, x, y] for name, x, y in new_vias)
        if area is not None and not _copper_inside_area(area, segments, vias, selected):
            raise ValueError("Proposed copper extends outside the repair area.")
        return {"routing": {"segments": segments, "vias": vias}, "findings": []}
    except ml._BudgetExceeded:
        return _error("route_budget", f"Routing stopped after {ml.MAX_EXPANSIONS} search expansions.")
    except (*UNUSABLE_FOOTPRINT, KeyError, AttributeError, OverflowError) as exc:
        return _error("invalid_repair", str(exc))
