"""Compare the design with its native PCB."""

import math
import re
from collections import Counter
from pathlib import Path
from typing import Literal

import sexpdata

SHOWN_DIFFERENCES = 5
SHOWN_PADS = 30
UNLISTED_PADS = "unlisted_pads"
_REVIEWED_C6 = "RF_Module:ESP32-C6-MINI-1"


def _children(node, tag):
    return [item for item in node if isinstance(item, list) and item and str(item[0]) == tag]


def _design_pins(design: dict) -> dict[str, dict[str, str]]:
    pins = {}
    for component in design["components"]:
        ref = component["ref"]
        if ref in pins or not isinstance(component["pins"], dict):
            raise ValueError("invalid components")
        pins[ref] = component["pins"]
    return pins


def _net_table(root: list) -> dict:
    nets = {}
    for net in _children(root, "net"):
        if len(net) != 3 or net[1] in nets or not isinstance(net[2], str):
            raise ValueError("invalid net table")
        nets[net[1]] = net[2]
    return nets


def _reference(footprint: list) -> str | None:
    refs = [item[2] for item in _children(footprint, "property")
            if len(item) >= 3 and item[1] == "Reference"]
    if not refs:
        refs = [item[2] for item in _children(footprint, "fp_text")
                if len(item) >= 3 and str(item[1]) == "reference"]
    if not refs and len(footprint) > 1 and isinstance(footprint[1], str):
        prefix = "SCHEMATIC-REVIEW-ONLY:"
        if footprint[1].startswith(prefix):
            refs = [footprint[1][len(prefix):]]
    return refs[0] if len(refs) == 1 else None


def _pad_net(pad: list, nets: dict) -> str:
    """The pad's net, or an empty string. KiCad writes a net's number and name, or its name alone."""
    assignments = _children(pad, "net")
    if not assignments:
        return ""
    if len(assignments) == 1:
        assignment = assignments[0]
        if len(assignment) == 2 and isinstance(assignment[1], str) and assignment[1]:
            if not nets or assignment[1] in nets.values():
                return assignment[1]
        elif (len(assignment) == 3 and isinstance(assignment[2], str) and assignment[2]
              and assignment[1] in nets and nets[assignment[1]] == assignment[2]):
            return assignment[2]
    raise ValueError("invalid pad net")


def _connection(net: str) -> str:
    return f"on {net}" if net else "unconnected"


def _shorten(items: list[str], limit: int) -> list[str]:
    return items if len(items) <= limit else [*items[:limit], f"and {len(items) - limit} more"]


def _natural(name: str) -> tuple[list, str]:
    """Sort key that puts 9 before 10, and always 04 before 4."""
    return [int(part) if part.isdecimal() else part for part in re.split(r"(\d+)", name)], name


def _pad_names(pads) -> str:
    return ", ".join(_shorten(sorted(pads, key=_natural), SHOWN_PADS))


def _unlisted_pads(ref: str, pads: list[str]) -> dict:
    return {"severity": "warning", "code": UNLISTED_PADS, "ref": ref,
            "message": f"{ref} has pads that the design does not list: {_pad_names(pads)}. They are unconnected; "
                       "give each an empty net if that is intended."}


def _placement_differences(component: dict, footprint: list) -> list[str]:
    ref = component["ref"]
    differences = []
    if footprint[1] != component["footprint"]:
        differences.append(f"{ref} has a different footprint")
    positions = _children(footprint, "at")
    if len(positions) != 1 or len(positions[0]) not in {3, 4}:
        return [*differences, f"{ref} has no valid footprint position"]
    _, x, y, *angles = positions[0]
    angle = angles[0] if angles else 0
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (x, y, angle)):
        return [*differences, f"{ref} has no valid footprint position"]
    if not (math.isclose(x, component["x"], rel_tol=0, abs_tol=1e-6)
            and math.isclose(y, component["y"], rel_tol=0, abs_tol=1e-6)):
        differences.append(f"{ref} is not at the design's XY position")
    # Trace's counterclockwise rotation is stored with the opposite sign in KiCad.
    if abs(math.remainder(angle + component.get("rotation", 0), 360)) > 1e-6:
        differences.append(f"{ref} is not at the design's rotation")
    return differences


def _geometry_value(value):
    if isinstance(value, list):
        return tuple(_geometry_value(item) for item in value)
    if isinstance(value, (int, float)):
        return round(float(value), 6)
    return str(value)


def _land_signature(pad: list, rotation: float) -> tuple:
    if len(pad) < 4:
        raise ValueError("invalid pad")
    metadata = {"net", "uuid", "tstamp", "property", "pinfunction", "pintype", "zone_connect",
                "solder_mask_margin", "solder_paste_margin", "solder_paste_margin_ratio"}
    geometry = []
    for item in pad[4:]:
        if not isinstance(item, list) or not item:
            raise ValueError("invalid pad geometry")
        tag = str(item[0])
        if tag not in metadata:
            if tag == "at":
                if len(item) not in (3, 4):
                    raise ValueError("invalid pad position")
                angle = float(item[3]) if len(item) == 4 else 0
                geometry.append((tag, round(float(item[1]), 6), round(float(item[2]), 6),
                                 round((angle + rotation) % 360, 6)))
            elif tag == "layers":
                geometry.append((tag, tuple(sorted(map(str, item[1:])))))
            else:
                geometry.append((tag, _geometry_value(item[1:])))
    return (str(pad[2]), str(pad[3]), tuple(sorted(geometry)))


def _reviewed_c6_lands() -> Counter:
    # KiCad 10.0.9, SHA-256 b5f77eb87600c5b65a437d079beb3cf13b373769beb41f0cb8304ea0bd341e15.
    lands = []
    for x in (-1.975, 0, 1.975):
        for y in (-1.975, 0, 1.975):
            chamfered = x == y == -1.975
            pad = ["pad", "49", "smd", "roundrect" if chamfered else "rect",
                   ["at", x, y], ["size", 1.45, 1.45], ["layers", "F.Cu", "F.Mask", "F.Paste"],
                   *([["roundrect_rratio", 0], ["chamfer_ratio", 0.41],
                      ["chamfer", "top_left"]] if chamfered else [])]
            lands.append(_land_signature(pad, 0))
    return Counter(lands)


def _shared_land_differences(design: dict, root: list) -> list[str]:
    from tracecad.project_footprints import footprint_node

    definitions = design.get("project_footprints") or {}
    components = {part["ref"]: part for part in design["components"]}
    differences = []
    for footprint in _children(root, "footprint"):
        ref = _reference(footprint)
        component = components.get(ref, {})
        identifier = component.get("footprint", "")
        if identifier == _REVIEWED_C6:
            rotation = float(component.get("rotation", 0))
            actual = Counter(_land_signature(pad, rotation) for pad in _children(footprint, "pad")
                             if len(pad) > 1 and pad[1] == "49")
            if actual != _reviewed_c6_lands():
                differences.append(f"{ref}.49 has different physical lands")
            continue
        if not identifier.startswith("Project:"):
            continue
        name = identifier.removeprefix("Project:")
        if name not in definitions:
            continue
        source = footprint_node(name, definitions[name])
        pads = _children(source, "pad")
        actual = _children(footprint, "pad")
        counts = Counter(pad[1] for pad in pads)
        counts |= Counter(pad[1] for pad in actual if len(pad) > 1 and pad[1])
        shared = {number for number, count in counts.items() if count > 1}
        if not shared:
            continue
        rotation = float(component.get("rotation", 0))
        for number in shared:
            wanted = Counter(_land_signature(pad, 0) for pad in pads if pad[1] == number)
            found = Counter(_land_signature(pad, rotation) for pad in actual if pad[1] == number)
            if wanted != found:
                differences.append(f"{ref}.{number} has different physical lands")
    return differences


def _compare(expected: dict[str, dict[str, str]], root: list, board_only: dict[str, dict]) -> tuple[list[str], list[dict]]:
    """Compare connections, and compare placement for features that have no position-file row."""
    nets = _net_table(root)
    differences, unlisted, seen, pads_on, no_connects = [], {}, {}, {}, []
    for footprint in _children(root, "footprint"):
        ref = _reference(footprint)
        if ref is None:
            differences.append("a footprint has no clear reference")
            continue
        if ref in seen or ref not in expected:
            differences.append(f"{ref} is on the board twice" if ref in seen else f"{ref} is not in the design")
            continue
        seen[ref] = set()
        if ref in board_only:
            differences.extend(_placement_differences(board_only[ref], footprint))
        for pad in _children(footprint, "pad"):
            if len(pad) < 2 or not isinstance(pad[1], str):
                raise ValueError("invalid pad")
            number, actual = pad[1], _pad_net(pad, nets)
            pads_on[actual] = pads_on.get(actual, 0) + 1
            if not number:
                if actual:
                    differences.append(f"{ref} has an unnumbered pad on {actual}")
                continue
            if number not in expected[ref]:
                unlisted.setdefault(ref, {}).setdefault(number, set()).add(actual)
                continue
            seen[ref].add(number)
            wanted = expected[ref][number]
            open_net = f"unconnected-({ref}-Pad{number})"
            if actual == open_net or re.fullmatch(re.escape(open_net) + r"_[1-9][0-9]*", actual):
                no_connects.append((actual, ref, number))
                actual = ""
            if actual != wanted:
                differences.append(f"{ref}.{number} is {_connection(actual)}, not {_connection(wanted)}")
    for ref, pins in expected.items():
        missing = [pin for pin in pins if pin not in seen.get(ref, set())]
        if ref not in seen:
            differences.append(f"{ref} is missing")
        elif missing:
            differences.append(f"{ref} has no pad {_pad_names(missing)}")
    differences.extend(f"{ref}.{number} is not the only pad on {net}"
                       for net, ref, number in no_connects if pads_on[net] != 1)
    findings = []
    for ref in sorted(unlisted, key=_natural):
        pads = unlisted[ref]
        differences.extend(f"{ref}.{number} is on {net}, but the design does not list it"
                           for number, found in pads.items() for net in found if net)
        if unconnected := [number for number, found in pads.items() if found == {""}]:
            if ref in board_only:
                differences.append(f"{ref} has unlisted numbered pads: {_pad_names(unconnected)}")
            else:
                findings.append(_unlisted_pads(ref, unconnected))
    return sorted(set(differences)), findings


def board_parity(design: dict, board: Path) -> list[dict]:
    """Verify the board's connectivity against the simulation design."""
    return _board_parity(design, board, "simulation")


def c6_antenna_findings(design: dict, board: Path) -> list[dict]:
    """Check the saved board's C6 rule areas, including after KiCad rewrites."""
    from tracecad.project_footprints import is_c6_mini_1

    definitions = design.get("project_footprints") or {}
    parts = []
    for component in design.get("components", []):
        identifier = component.get("footprint", "")
        name = identifier.removeprefix("Project:")
        definition = definitions.get(name, {}) if identifier.startswith("Project:") else {}
        if (identifier == _REVIEWED_C6 or definition.get("antenna_keepout") == "esp32-c6-mini-1"
                or any(is_c6_mini_1(value) for value in (component.get("value"), component.get("mpn"), name))):
            parts.append((component, definition))
    if not parts:
        return []
    from shapely import affinity
    from shapely.geometry import Polygon, box

    from tracecad.artwork import adjusted_footprint, edits_by_ref
    from tracecad.pcb import _placed_keepout
    from tracecad.project_footprints import ProjectFootprint, _c6_antenna_zone

    try:
        root = sexpdata.loads(board.read_text())
        footprints = _children(root, "footprint")
        artwork = edits_by_ref(design)
        for component, definition in parts:
            ref = component["ref"]
            matches = [item for item in footprints if _reference(item) == ref]
            if len(matches) != 1:
                raise ValueError("missing footprint")
            footprint = matches[0]
            placed = component
            if ref in artwork:
                identifier, _ = adjusted_footprint(component, artwork[ref], definitions)
                placed = {**component, "footprint": identifier}
            if _placement_differences(placed, footprint):
                raise ValueError("changed placement")
            zones = _children(footprint, "zone")
            if len(zones) != 1:
                raise ValueError("missing rule area")
            zone = zones[0]
            layer_nodes = _children(zone, "layers")
            layers = set(map(str, layer_nodes[0][1:])) if len(layer_nodes) == 1 else set()
            required = {"F.Cu", "B.Cu", *(f"In{i}.Cu" for i in range(1, int(design.get("layers", 2)) - 1))}
            if "*.Cu" not in layers and not required <= layers:
                raise ValueError("incomplete copper layers")
            rules = _children(zone, "keepout")
            if len(rules) != 1 or any(
                len(rows := _children(rules[0], kind)) != 1 or list(map(str, rows[0][1:])) != ["not_allowed"]
                for kind in ("tracks", "vias", "pads", "copperpour", "footprints")
            ):
                raise ValueError("incomplete keepout rules")
            polygons = _children(zone, "polygon")
            if len(polygons) != 1 or len(points := _children(polygons[0], "pts")) != 1:
                raise ValueError("unsupported polygon")
            vertices = _children(points[0], "xy")
            if len(vertices) != 4 or any(len(point) != 3 for point in vertices):
                raise ValueError("unsupported polygon")
            actual = Polygon([(float(point[1]), float(point[2])) for point in vertices])
            if component["footprint"] == _REVIEWED_C6:
                expected = affinity.translate(affinity.rotate(box(-21.6, -26, 21.6, -5.6),
                                                               float(component.get("rotation", 0)), origin=(0, 0)),
                                              float(component["x"]), float(component["y"]))
            else:
                expected = _placed_keepout(_c6_antenna_zone(ProjectFootprint.model_validate(definition)), component)
            if not actual.is_valid or actual.hausdorff_distance(expected) > 2e-6:
                raise ValueError("changed antenna geometry")
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, IndexError,
            sexpdata.ExpectClosingBracket, sexpdata.ExpectNothing):
        return [{"severity": "error", "code": "c6_antenna_unverified",
                 "message": "C6 antenna protection could not be verified; save a new revision and rerun checks."}]
    return []


def manufacturing_parity(design: dict, board: Path) -> list[dict]:
    """Verify connectivity and placement of board-only features against the design."""
    return _board_parity(design, board, "manufacturing")


def _board_parity(design: dict, board: Path, purpose: Literal["simulation", "manufacturing"]) -> list[dict]:
    try:
        root = sexpdata.loads(board.read_text())
        if not isinstance(root, list) or not root or str(root[0]) != "kicad_pcb":
            raise ValueError("invalid board")
        board_only = {part["ref"]: part for part in design["components"]
                      if part.get("assembly") == "board-only"} if purpose == "manufacturing" else {}
        differences, unlisted = _compare(_design_pins(design), root, board_only)
        differences.extend(_shared_land_differences(design, root))
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, IndexError,
            sexpdata.ExpectClosingBracket, sexpdata.ExpectNothing):
        return [{"severity": "error", "code": f"{purpose}_parity_unavailable",
                 "message": f"PCB connectivity could not be verified against the {purpose} design."}]
    if not differences:
        return unlisted
    return [{"severity": "error", "code": f"{purpose}_parity_mismatch",
             "message": f"The PCB does not match the {purpose} design: {'; '.join(_shorten(differences, SHOWN_DIFFERENCES))}."},
            *unlisted]
