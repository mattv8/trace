"""Generate a self-contained KiCad schematic from the canonical design."""

import json
import math
import uuid
from pathlib import Path


def _id(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"trace:{name}"))


def _text(value: object) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _pins(component: dict) -> list[tuple[str, str, int, float]]:
    pins = list(component.get("pins", {}).items())
    left_count = math.ceil(len(pins) / 2)
    positions = []
    for index, (number, net) in enumerate(pins):
        side = -1 if index < left_count else 1
        side_index = index if side == -1 else index - left_count
        count = left_count if side == -1 else len(pins) - left_count
        y = (side_index - (count - 1) / 2) * 2.54
        positions.append((str(number), net, side, y))
    return positions


def _library_symbol(component: dict) -> str:
    ref = component["ref"]
    pins = _pins(component)
    half_height = max(2.54, math.ceil(len(pins) / 4) * 2.54)
    lines = [
        f'    (symbol {_text("Trace:" + ref)}',
        '      (pin_names (offset 1.016)) (exclude_from_sim no) (in_bom yes) (on_board yes)',
        f'      (property "Reference" {_text(ref)} (at 0 {-half_height - 2.54:g} 0) (effects (font (size 1.27 1.27))))',
        f'      (property "Value" {_text(component.get("value", ""))} (at 0 {half_height + 2.54:g} 0) (effects (font (size 1.27 1.27))))',
        f'      (property "Footprint" {_text(component.get("footprint", ""))} (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))',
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


def _placed_symbol(component: dict, x: float, y: float, project: str) -> str:
    ref = component["ref"]
    half_height = max(2.54, math.ceil(len(_pins(component)) / 4) * 2.54)
    lines = [
        f'  (symbol (lib_id {_text("Trace:" + ref)}) (at {x:g} {y:g} 0) (unit 1)',
        '    (in_bom yes) (on_board yes) (dnp no)',
        f'    (uuid {_text(_id(ref))})',
        f'    (property "Reference" {_text(ref)} (at {x:g} {y - half_height - 2.54:g} 0) (effects (font (size 1.27 1.27))))',
        f'    (property "Value" {_text(component.get("value", ""))} (at {x:g} {y + half_height + 2.54:g} 0) (effects (font (size 1.27 1.27))))',
        f'    (property "Footprint" {_text(component.get("footprint", ""))} (at {x:g} {y:g} 0) (effects (font (size 1.27 1.27)) (hide yes)))',
    ]
    for number, _net, _side, _offset in _pins(component):
        lines.append(f'    (pin {_text(number)} (uuid {_text(_id(f"{ref}:pin:{number}"))}))')
    lines.extend([
        f'    (instances (project {_text(project)} (path {_text("/" + _id("root"))} (reference {_text(ref)}) (unit 1))))',
        '  )',
    ])
    return "\n".join(lines)


def _connections(component: dict, x: float, y: float) -> list[str]:
    lines = []
    ref = component["ref"]
    for number, net, side, offset in _pins(component):
        pin_x, pin_y = x + side * 7.62, y - offset
        key = f"{ref}:{number}"
        if not net:
            lines.append(f'  (no_connect (at {pin_x:g} {pin_y:g}) (uuid {_text(_id(key + ":nc"))}))')
            continue
        label_x = pin_x + side * 5.08
        lines.append(
            f'  (wire (pts (xy {pin_x:g} {pin_y:g}) (xy {label_x:g} {pin_y:g})) '
            f'(stroke (width 0) (type default)) (uuid {_text(_id(key + ":wire"))}))'
        )
        lines.append(
            f'  (global_label {_text(net)} (shape passive) (at {label_x:g} {pin_y:g} {0 if side == -1 else 180}) '
            f'(effects (font (size 1.27 1.27)) (justify left bottom)) '
            f'(uuid {_text(_id(key + ":label"))}))'
        )
    return lines


def generate_schematic(design: dict, dest: Path) -> None:
    """Write deterministic standalone symbols and named electrical connections."""
    components = design.get("components", [])
    max_pins = max((len(component.get("pins", {})) for component in components), default=0)
    row_spacing = max(30.48, (math.ceil(max_pins / 2) + 5) * 2.54)
    top = max(30.48, (math.ceil(max_pins / 4) + 6) * 2.54)
    rows = max(1, math.ceil(len(components) / 3))
    paper_height = max(210, top + (rows - 1) * row_spacing + max(35, row_spacing / 2))
    lines = [
        '(kicad_sch (version 20231120) (generator "trace")',
        f'  (uuid {_text(_id("root"))})',
        f'  (paper "User" 297 {paper_height:g})',
        '  (lib_symbols',
    ]
    lines.extend(_library_symbol(component) for component in components)
    lines.append('  )')
    for index, component in enumerate(components):
        x = 45.72 + (index % 3) * 66.04
        y = top + (index // 3) * row_spacing
        lines.extend(_connections(component, x, y))
        lines.append(_placed_symbol(component, x, y, dest.stem))
    lines.append(')')
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
