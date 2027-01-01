"""A four-layer board as a Specctra DSN file, for routers outside Trace."""

import json
import math
from dataclasses import dataclass, field

from shapely.geometry import box

from . import multilayer, routing
from .multilayer import LAYERS
from .pcb import UNUSABLE_FOOTPRINT, place_part

ROUNDING_GUARD_UM = 1.0
# Pads on the same component can be closer than the normal copper clearance.
SMD_CLEARANCE_UM = 50.0
ROUTED_LAYERS = tuple(layer for index, layer in enumerate(LAYERS) if index != multilayer.GROUND_PLANE)


def _quote(value):
    return json.dumps(str(value), ensure_ascii=True)


def _coordinate(value):
    return f"{value * 1000:.1f}"


def _points(polygon, origin=(0, 0)):
    return " ".join(f"{_coordinate(x - origin[0])} {_coordinate(origin[1] - y)}"
                    for x, y in polygon.exterior.coords)


def _rectangle(rectangle):
    x, y, width, height = (float(rectangle[key]) for key in ("x", "y", "width", "height"))
    return box(x, y, x + width, y + height)


def _polygon(layer, shape, origin=(0, 0)):
    return f"(polygon {layer} 0 {_points(shape, origin)})"


@dataclass
class _Board:
    parts: list = field(default_factory=list)
    nets: dict = field(default_factory=dict)
    keepouts: list = field(default_factory=list)
    plane_keepouts: list = field(default_factory=list)
    via_keepouts: list = field(default_factory=list)
    hole_keepouts: list = field(default_factory=list)
    images: list = field(default_factory=list)
    stacks: dict = field(default_factory=dict)


def _placed_parts(design):
    parts = []
    unavailable = []
    for component in design["components"]:
        try:
            parts.append((component, place_part(component, design.get("project_footprints"))))
        except UNUSABLE_FOOTPRINT:
            unavailable.append(component["ref"])
    if unavailable:
        raise ValueError(_unusable_message(unavailable))
    return parts


def _unusable_message(unavailable):
    names = ", ".join(unavailable[:-1]) + " and " + unavailable[-1] if len(unavailable) > 1 else unavailable[0]
    return f"Trace cannot use the footprints of {names}; see their findings."


def _part_pins(board, component, part):
    pins = []
    for index, pad in enumerate(part.pads):
        copper = routing.pad_copper(pad)
        hole = pad.get("hole")
        drill_keepout = None
        if hole:
            extra = max(0, routing.HOLE_CLEARANCE_MM - multilayer.CLEARANCE_MM) + ROUNDING_GUARD_UM / 1000
            drill_keepout = hole.envelope.buffer(extra, join_style="mitre")
            if copper is None or not hole.plated:
                if copper is not None and pad["net"]:
                    raise ValueError(f"Cannot safely export non-plated copper of {component['ref']}.{pad['number']}.")
                board.keepouts.append(drill_keepout)
                board.hole_keepouts.append(hole.envelope.buffer(
                    routing.HOLE_CLEARANCE_MM + ROUNDING_GUARD_UM / 1000, join_style="mitre"))
            # The polygonal buffer's sides must enclose, not inscribe, the clearance.
            elif not copper.buffer(multilayer.CLEARANCE_MM).covers(
                    hole.placement_outline().buffer(routing.HOLE_CLEARANCE_MM / math.cos(math.pi / 64))):
                raise ValueError(f"Cannot safely export drill geometry of {component['ref']}.{pad['number']}.")
        if drill_keepout is not None:
            via_keepout = (drill_keepout.union(copper).convex_hull
                           if copper is not None and pad["net"] and not pad["stencil_only"] else drill_keepout)
            board.via_keepouts.append(via_keepout)
        if copper is None:
            continue
        if pad["stencil_only"]:
            board.via_keepouts.append(copper)
            continue
        if not pad["net"]:
            board.keepouts.append(copper)
            continue
        if not hole:
            board.via_keepouts.append(copper)
        layers = LAYERS if pad["through"] else (LAYERS[multilayer.FRONT if pad["front"] else multilayer.BACK],)
        if copper.geom_type != "Polygon" or copper.interiors:
            raise ValueError(f"Cannot safely export copper geometry of {component['ref']}.{pad['number']}.")
        shape = tuple(_polygon(layer, copper, pad["center"]) for layer in layers)
        stack = board.stacks.setdefault(shape, f"P{len(board.stacks)}")
        number = f'{pad["number"]}@{index}'
        x, y = pad["center"]
        pins.append(f"   (pin {stack} {number} {_coordinate(x)} {_coordinate(-y)})")
        if not pad["no_connect"]:
            board.nets.setdefault(pad["net"], []).append(f'{component["ref"]}-{number}')
    return pins


def _collect(design):
    board = _Board()
    board.plane_keepouts.extend(_rectangle(area) for area in design.get("constraints", {}).get("keepouts", []))
    board.keepouts.extend(board.plane_keepouts)
    for component, part in _placed_parts(design):
        board.keepouts.extend(part.keepouts)
        board.plane_keepouts.extend(part.keepouts)
        pins = _part_pins(board, component, part)
        if pins:
            board.parts.append(component)
            board.images.append(f'  (image I_{component["ref"]}\n' + "\n".join(pins) + ")")
    return board


def _structure(design, board):
    margin = multilayer.EDGE_CLEARANCE_MM - multilayer.CLEARANCE_MM
    boundary = box(margin, margin, design["width"] - margin, design["height"] - margin)
    constraints = design.get("constraints", {})
    ground_layer = LAYERS[multilayer.GROUND_PLANE]
    lines = [" (structure"]
    lines.extend(f'  (layer {layer} (type {"power" if layer == ground_layer else "signal"}) (property (index {index})))'
                 for index, layer in enumerate(LAYERS))
    lines.append(f"  (boundary (path pcb 0 {_points(boundary)}))")
    if len(board.nets.get("GND", ())) >= 2:
        areas = ([_rectangle(area) for area in constraints.get("plane_cutouts", [])] + board.hole_keepouts
                 + [area.buffer(ROUNDING_GUARD_UM / 1000, join_style="mitre") for area in board.plane_keepouts])
        windows = " ".join(f'(window {_polygon(ground_layer, area)})' for area in areas)
        lines.append(f"  (plane GND {_polygon(ground_layer, boundary)} {windows})")
    lines.append("  (via Via)")
    for area in board.keepouts:
        lines.extend(f'  (keepout "" {_polygon(layer, area)})' for layer in ROUTED_LAYERS)
    for area in board.via_keepouts:
        lines.append(f'  (via_keepout "" {_polygon(LAYERS[multilayer.FRONT], area)})')
    clearance = multilayer.CLEARANCE_MM * 1000 + ROUNDING_GUARD_UM
    lines.append(f"  (rule (width {_coordinate(multilayer.SIGNAL_WIDTH_MM)}) (clearance {clearance:.1f}) "
                 f"(clearance {clearance:.1f} (type default_smd)) (clearance {SMD_CLEARANCE_UM:.1f} (type smd_smd)))")
    return [*lines, " )"]


def _placement(board):
    return [" (placement", *(f'  (component I_{component["ref"]} (place {component["ref"]} 0 0 front 0))'
                              for component in board.parts), " )"]


def _library(board):
    lines = [" (library", *board.images]
    for shape, name in board.stacks.items():
        lines.append(f"  (padstack {name} " + " ".join(f"(shape {item})" for item in shape) + " (attach off))")
    diameter = _coordinate(2 * multilayer.VIA_RADIUS_MM)
    lines.append("  (padstack Via " + " ".join(f"(shape (circle {layer} {diameter}))" for layer in LAYERS)
                 + " (attach off))")
    return [*lines, " )"]


def _network(board, widths):
    lines = [" (network"]
    nets = {name: pins for name, pins in board.nets.items() if len(pins) >= 2}
    layers = "" if "GND" in nets else f' (use_layer {" ".join(ROUTED_LAYERS)})'
    for name, pins in nets.items():
        lines.append(f'  (net {_quote(name)} (pins {" ".join(pins)}))')
    for name, power in (("power", True), ("signal", False)):
        members = [_quote(net) for net in nets if net not in widths and multilayer._is_power(net) == power]
        if members:
            width = multilayer.POWER_WIDTH_MM if power else multilayer.SIGNAL_WIDTH_MM
            lines.append(f'  (class {name} {" ".join(members)} (circuit (use_via Via){layers}) '
                         f'(rule (width {_coordinate(width)})))')
    for index, (net, width) in enumerate((net, widths[net]) for net in nets if net in widths):
        lines.append(f'  (class net_width_{index} {_quote(net)} (circuit (use_via Via){layers}) '
                     f'(rule (width {_coordinate(width)})))')
    return [*lines, " )"]


def dsn(design: dict) -> str:
    """The board with Trace's copper rules, without its present copper."""
    if design.get("layers", 2) != 4:
        raise ValueError("Only a four-layer board takes copper back; change this one with pcb_board first.")
    board = _collect(design)
    lines = [f'(pcb {_quote(design["name"])}',
             ' (parser (string_quote ") (space_in_quoted_tokens on) (host_cad "Trace") (host_version "1"))',
             " (resolution um 10)", " (unit um)", *_structure(design, board), *_placement(board),
             *_library(board), *_network(board, (design.get("routing") or {}).get("net_widths_mm") or {}), " (wiring)", ")"]
    return "\n".join(lines) + "\n"
