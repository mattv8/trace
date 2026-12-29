"""Generate a self-contained KiCad schematic from the canonical design."""

import json
import math
import uuid
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path


def _id(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"trace:{name}"))


def _text(value: object) -> str:
    return json.dumps(str(value), ensure_ascii=False)


@dataclass
class _Symbol:
    component: dict
    pins: list[tuple[str, str, int, float]]
    half_height: float


def _blocks(design):
    remaining = {part["ref"]: part for part in design.get("components", [])}
    for title, refs in (design.get("schematic_groups") or {}).items():
        parts = [remaining.pop(ref) for ref in refs if ref in remaining]
        if parts:
            yield title, parts
    # Prefer signal neighbours over unrelated components sharing only a supply.
    while remaining:
        parts = [remaining.pop(next(iter(remaining)))]
        nets = set(parts[0].get("pins", {}).values()) - {""}
        while remaining and len(parts) < 8:
            def affinity(part, connected=nets):
                shared = connected.intersection(part.get("pins", {}).values())
                return len(shared - {"GND", "3V3", "VCC"}), len(shared)

            neighbour = max(remaining.values(), key=affinity)
            parts.append(remaining.pop(neighbour["ref"]))
            nets.update(filter(None, neighbour.get("pins", {}).values()))
        yield "", parts


def _symbols(parts):
    # A net occupies a single side of the stack. Keep two-terminal parts
    # facing opposite rails whenever the topology permits it.
    sides = {"GND": 1}
    for part in parts:
        nets = list(part.get("pins", {}).values())
        if len(nets) == 2 and all(nets):
            first, second = nets
            sides.setdefault(first, -sides.get(second, 1))
            sides.setdefault(second, -sides[first])
    for part in parts:
        banks = {-1: [], 1: []}
        for number, net in part.get("pins", {}).items():
            side = -1 if len(banks[-1]) <= len(banks[1]) else 1
            if net:
                side = sides.setdefault(net, side)
            banks[side].append((str(number), net))
        pins = []
        for side, bank in banks.items():
            for index, (number, net) in enumerate(bank):
                pins.append((number, net, side, (len(bank) - 1 - 2 * index) * 1.27))
        yield _Symbol(part, pins, max(2.54, max(map(len, banks.values())) * 1.27 + 1.27))


def _library_symbol(symbol: _Symbol) -> str:
    component = symbol.component
    ref = component["ref"]
    pins = symbol.pins
    half_height = symbol.half_height
    board_only = component.get("assembly") == "board-only"
    lines = [
        f'    (symbol {_text("Trace:" + ref)}',
        (f'      (pin_names (offset 1.016)) (exclude_from_sim {"yes" if board_only else "no"}) '
         f'(in_bom {"no" if board_only else "yes"}) (on_board yes)'),
        f'      (property "Reference" {_text(ref)} (at 0 {-half_height - 2.54:g} 0) (effects (font (size 1.27 1.27))))',
        f'      (property "Value" {_text(component.get("value", ""))} (at 0 {half_height + 2.54:g} 0) (effects (font (size 1.27 1.27))))',
        f'      (property "Footprint" {_text(component.get("footprint", ""))} (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))',
        *([f'      (property "Datasheet" {_text(component["_package_datasheet"])} (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))']
          if component.get("_package_datasheet") else []),
        f'      (symbol {_text(ref + "_0_1")}',
        f'        (rectangle (start -5.08 {-half_height:g}) (end 5.08 {half_height:g}) (stroke (width 0) (type default)) (fill (type background)))',
        '      )',
        f'      (symbol {_text(ref + "_1_1")}',
    ]
    for number, _net, side, y in pins:
        lines.append(
            f'        (pin passive line (at {side * 7.62:g} {y:g} {0 if side == -1 else 180}) '
            f'(length 2.54) (name {_text(number)} (effects (font (size 1.27 1.27)))) '
            f'(number {_text(number)} (effects (font (size 1.27 1.27)))))'
        )
    lines.extend(['      )', '    )'])
    return "\n".join(lines)


def _placed_symbol(symbol: _Symbol, x: float, y: float, project: str) -> str:
    component = symbol.component
    ref = component["ref"]
    half_height = symbol.half_height
    board_only = component.get("assembly") == "board-only"
    simulation_flag = '(exclude_from_sim yes) ' if board_only else ''
    lines = [
        f'  (symbol (lib_id {_text("Trace:" + ref)}) (at {x:.3f} {y:.3f} 0) (unit 1)',
        f'    {simulation_flag}(in_bom {"no" if board_only else "yes"}) (on_board yes) (dnp no)',
        f'    (uuid {_text(_id(ref))})',
        f'    (property "Reference" {_text(ref)} (at {x:.3f} {y - half_height - 2.54:.3f} 0) (effects (font (size 1.27 1.27))))',
        f'    (property "Value" {_text(component.get("value", ""))} (at {x:.3f} {y + half_height + 2.54:.3f} 0) (effects (font (size 1.27 1.27))))',
        f'    (property "Footprint" {_text(component.get("footprint", ""))} (at {x:g} {y:g} 0) (effects (font (size 1.27 1.27)) (hide yes)))',
        *([f'    (property "Datasheet" {_text(component["_package_datasheet"])} (at {x:g} {y:g} 0) (effects (font (size 1.27 1.27)) (hide yes)))']
          if component.get("_package_datasheet") else []),
    ]
    for number, _net, _side, _offset in symbol.pins:
        lines.append(f'    (pin {_text(number)} (uuid {_text(_id(f"{ref}:pin:{number}"))}))')
    lines.extend([
        f'    (instances (project {_text(project)} (path {_text("/" + _id("root"))} (reference {_text(ref)}) (unit 1))))',
        '  )',
    ])
    return "\n".join(lines)


def _wire(start, end, key):
    return (f'  (wire (pts (xy {start[0]:.3f} {start[1]:.3f}) (xy {end[0]:.3f} {end[1]:.3f})) '
            f'(stroke (width 0) (type default)) (uuid {_text(_id(key))}))')


def _rails(taps, x, clearance):
    for side in (-1, 1):
        nets = [(net, points) for (bank, net), points in taps.items() if bank == side]
        # Long rails on the outside minimize crossings. Only a net's own taps
        # split its rail; perpendicular through-crossings are not junctions.
        nets.sort(key=lambda pair: pair[1][-1][0] - pair[1][0][0])
        lane = 0
        label_x = x + side * (clearance + 2.54 * sum(len(pts) > 1 for _, pts in nets))
        for net, points in nets:
            first_y, key = points[0]
            if len(points) > 1:
                rail_x = x + side * (clearance + lane * 2.54)
                lane += 1
                yield _wire((label_x, first_y), (rail_x, first_y), key + ":lead")
                for (y, pin), (next_y, _) in pairwise(points):
                    yield _wire((rail_x, y), (rail_x, next_y), pin + ":rail")
                    yield (f'  (junction (at {rail_x:.3f} {y:.3f}) (diameter 0) '
                           f'(color 0 0 0 0) (uuid {_text(_id(pin + ":junction"))}))')
            else:
                rail_x = label_x
            for y, pin in points:
                yield _wire((x + side * 7.62, y), (rail_x, y), pin + ":wire")
            yield (f'  (global_label {_text(net)} (shape passive) '
                   f'(at {label_x:.3f} {first_y:.3f} {180 if side == -1 else 0}) '
                   f'(effects (font (size 1.016 1.016)) (justify {"right" if side == -1 else "left"})) '
                   f'(uuid {_text(_id(key + ":label"))}))')


def _draw_block(title, symbols, origin, project):
    x, top = origin
    lines = []
    if title:
        lines.append(f'  (text {_text(title)} (exclude_from_sim no) (at {x:.3f} {top:.3f} 0) '
                     f'(effects (font (size 1.778 1.778) (bold yes))) (uuid {_text(_id("title:" + title))}))')
    taps = defaultdict(list)
    y = top + 7.62
    clearance = 12.7
    for symbol in symbols:
        ref = symbol.component["ref"]
        clearance = max(clearance, 2.54 + len(symbol.component.get("value", "")) * 0.635)
        y += symbol.half_height
        lines.append(_placed_symbol(symbol, x, y, project))
        for number, net, side, offset in symbol.pins:
            key = f"{ref}:{number}"
            if net:
                taps[side, net].append((y - offset, key))
            else:
                lines.append(f'  (no_connect (at {x + side * 7.62:.3f} {y - offset:.3f}) '
                             f'(uuid {_text(_id(key + ":nc"))}))')
        y += symbol.half_height + 10.16
    lines.extend(_rails(taps, x, math.ceil(clearance / 1.27) * 1.27))
    return lines, y + 5.08


def _block_width(title, symbols):
    nets = defaultdict(int)
    for symbol in symbols:
        for _, net, _, _ in symbol.pins:
            if net:
                nets[net] += 1
    longest = max(map(len, nets), default=0)
    value = max(len(symbol.component.get("value", "")) for symbol in symbols)
    half = max(12.7, 2.54 + value * 0.635) + sum(n > 1 for n in nets.values()) * 2.54
    half_width = max(half + longest * 1.27, len(title) * 1.27)
    return 2.54 * math.ceil((half_width + 7.62) / 1.27)


def generate_schematic(design: dict, dest: Path) -> None:
    """Write deterministic standalone symbols and named electrical connections."""
    from .artwork import adjusted_node, edits_by_ref, package_datasheet
    from .pcb import UNUSABLE_FOOTPRINT, _footprint

    artwork = edits_by_ref(design)
    components = []
    for original in design.get("components", []):
        component = dict(original)
        try:
            if not component.get("footprint"):
                raise ValueError("No footprint")
            node = _footprint(component, design.get("project_footprints"))
        except UNUSABLE_FOOTPRINT:
            if component["ref"] in artwork:
                raise ValueError("Cannot apply artwork to an unavailable footprint") from None
        else:
            component["_package_datasheet"] = package_datasheet(node)
            if component["ref"] in artwork:
                component["footprint"], _ = adjusted_node(node, artwork[component["ref"]])
        components.append(component)
    design = {**design, "components": components}
    blocks = [(title, list(_symbols(parts))) for title, parts in _blocks(design)]
    columns = max(1, math.ceil(math.sqrt(2 * len(blocks))))
    heights = [15.24] * columns
    width = max((_block_width(title, symbols) for title, symbols in blocks), default=0)
    drawing = []
    for title, symbols in blocks:
        column = heights.index(min(heights))
        origin = (12.7 + width * (column + 0.5), heights[column])
        block, heights[column] = _draw_block(title, symbols, origin, dest.stem)
        drawing.extend(block)
    paper_width = max(297, 25.4 + columns * width)
    paper_height = max(210, max(heights) + 35)
    lines = [
        '(kicad_sch (version 20231120) (generator "trace")',
        f'  (uuid {_text(_id("root"))})',
        f'  (paper "User" {paper_width:.3f} {paper_height:.3f})',
        '  (lib_symbols',
    ]
    lines.extend(_library_symbol(symbol) for _, symbols in blocks for symbol in symbols)
    lines.append('  )')
    lines.extend(drawing)
    lines.append(')')
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
