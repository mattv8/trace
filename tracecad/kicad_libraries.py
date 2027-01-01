"""Prepare isolated project libraries from trusted footprints and schematic symbols."""

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

import sexpdata

from .project_footprints import (
    C6AntennaError,
    children,
    footprint_node,
    uses_legacy_fab_artwork,
)

_NAME = re.compile(r"^[A-Za-z0-9_+-][A-Za-z0-9_.+-]*$")
_S = sexpdata.Symbol
PCB_FORMAT_VERSION = 20240108
EDGE_ESP = "TraceEdge:ESP32-MINI-1-Edge"
EDGE_USB = "TraceEdge:USB-C-HRO-Edge"
_EDGE_SOURCES = {
    EDGE_ESP: ("Espressif.pretty/ESP32-MINI-1.kicad_mod",
               "23d304e946fa0d840b5ecaaeee38a87cb4957ecf677bb13b9e8ae83aee30aeda"),
    EDGE_USB: ("Connector_USB.pretty/USB_C_Receptacle_HRO_TYPE-C-31-M-12.kicad_mod",
               "c562a7f9713a8b754c4d2305a2ea15453469a1c8c48a9b17973383e8993fc750"),
}


def edge_footprint(identifier: str) -> list:
    """Derive only the pinned source's board-edge silkscreen variant."""
    source, digest = _EDGE_SOURCES[identifier]
    if identifier == EDGE_ESP:
        root = Path(__file__).parent / "footprints"
    else:
        stock = os.environ.get("KICAD10_FOOTPRINT_DIR")
        if not stock:
            raise ValueError("KICAD10_FOOTPRINT_DIR is unset")
        root = Path(stock)
    content = (root / source).read_bytes()
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError(f"Unrecognized upstream footprint for {identifier}")
    node = sexpdata.loads(content.decode())
    node[1] = identifier.split(":")[1]
    result = []
    for part in node:
        if not isinstance(part, list) or not part:
            result.append(part)
            continue
        tag = str(part[0])
        layer = next((item for item in part if isinstance(item, list) and item
                      and str(item[0]) == "layer"), None)
        if layer and layer[1] == "F.SilkS":
            if identifier == EDGE_ESP and tag == "fp_text":
                if part[1] == _S("user"):
                    continue
                if part[1] == _S("reference"):
                    at = next(item for item in part if isinstance(item, list) and item and str(item[0]) == "at")
                    at[1:3] = [0, 4.2]
            if tag == "fp_line":
                start = next(item for item in part if isinstance(item, list) and item and str(item[0]) == "start")
                end = next(item for item in part if isinstance(item, list) and item and str(item[0]) == "end")
                limit = -6.7 if identifier == EDGE_ESP else 3.3
                start_outside = start[2] < limit if identifier == EDGE_ESP else start[2] > limit
                end_outside = end[2] < limit if identifier == EDGE_ESP else end[2] > limit
                if start_outside and end_outside:
                    continue
                if start_outside:
                    start[2] = limit
                if end_outside:
                    end[2] = limit
        result.append(part)
    return result


def _library_entry(name: str, uri: str, kind: str) -> list:
    return [_S("lib"), [_S("name"), name], [_S("type"), kind],
            [_S("uri"), uri], [_S("options"), ""], [_S("descr"), ""]]


def _board_footprints(board: Path) -> list:
    """The footprints of a stored board, or none if it is missing or cannot be read."""
    try:
        root = sexpdata.loads(board.read_text())
    except (OSError, ValueError, TypeError, AssertionError, AttributeError,  # sexpdata's own on some broken input
            sexpdata.ExpectClosingBracket, sexpdata.ExpectNothing, sexpdata.ExpectSExp):
        return []
    return children(root, "footprint") if isinstance(root, list) else []


def _referenced_footprints(design: dict, board: list, schematic: list) -> dict[str, set[str]]:
    referenced: dict[str, set[str]] = {}

    def _tag(node):
        if isinstance(node[0], _S):
            return node[0].value()
        return node[0] if isinstance(node[0], str) else None

    def add(identifier):
        if isinstance(identifier, str) and ":" in identifier:
            library, _, name = identifier.partition(":")
            if library and name:
                referenced.setdefault(library, set()).add(name)

    for component in design.get("components") or []:
        if isinstance(component, dict):
            add(component.get("footprint"))
    for node in board:
        if isinstance(node, list) and len(node) > 1:
            add(node[1])

    stack = [schematic]
    while stack:
        node = stack.pop()
        if not isinstance(node, list) or not node:
            continue
        if _tag(node) == "symbol":
            for prop in node[1:]:
                if (isinstance(prop, list) and len(prop) > 2
                        and _tag(prop) == "property" and prop[1] == "Footprint"):
                    add(prop[2])
        stack.extend(node)
    return referenced


def prepare_libraries(work: Path) -> None:
    """Write project-local tables without interpreting design data as paths."""
    design_path = work / "design.json"
    design = json.loads(design_path.read_text()) if design_path.is_file() else {}
    definitions = design.get("project_footprints") or {}
    board_footprints = _board_footprints(work / "board.kicad_pcb")
    schematic = sexpdata.loads((work / "board.kicad_sch").read_text())
    referenced = _referenced_footprints(design, board_footprints, schematic)
    edits = {}
    if design:
        from .artwork import adjusted_footprint, adjusted_node, edits_by_ref

        edits = edits_by_ref(design)
    overrides = {"Espressif", "TraceEdge", "Project"}
    if edits:
        overrides.add("TraceArtwork")
    entries = []
    root = os.environ.get("KICAD10_FOOTPRINT_DIR")
    if root and Path(root).is_dir():
        stock = Path(root).resolve()
        for path in sorted(stock.glob("*.pretty")):
            name = path.name[:-7]
            if (name not in referenced or name in overrides or not _NAME.fullmatch(name)
                    or path.is_symlink() or not path.is_dir() or not path.resolve().is_relative_to(stock)):
                continue
            resolved_lib = path.resolve()
            dest = work / "StockFootprints" / f"{name}.pretty"
            dest.mkdir(parents=True, exist_ok=True)
            wanted = referenced[name]
            for mod in sorted(resolved_lib.glob("*.kicad_mod")):
                if (mod.stem in wanted and not mod.is_symlink() and mod.is_file()
                        and mod.resolve().is_relative_to(resolved_lib)):
                    shutil.copyfile(mod, dest / mod.name)
            entries.append(_library_entry(name, f"${{KIPRJMOD}}/StockFootprints/{name}.pretty", "KiCad"))
    bundled = Path(__file__).parent / "footprints" / "Espressif.pretty" / "ESP32-MINI-1.kicad_mod"
    destination = work / "Espressif.pretty"
    destination.mkdir()
    shutil.copyfile(bundled, destination / bundled.name)
    entries.append(_library_entry("Espressif", "${KIPRJMOD}/Espressif.pretty", "KiCad"))
    edge = work / "TraceEdge.pretty"
    edge.mkdir()
    for identifier in _EDGE_SOURCES:
        try:
            footprint = edge_footprint(identifier)
        except (OSError, ValueError):
            continue
        (edge / (identifier.split(":")[1] + ".kicad_mod")).write_text(sexpdata.dumps(footprint) + "\n")
    entries.append(_library_entry("TraceEdge", "${KIPRJMOD}/TraceEdge.pretty", "KiCad"))
    if edits:
        derived = work / "TraceArtwork.pretty"
        derived.mkdir()
        for component in design["components"]:
            if component["ref"] in edits:
                library, _, name = component["footprint"].partition(":")
                if library == "Project" and uses_legacy_fab_artwork(board_footprints, name, {component["ref"]}):
                    source = footprint_node(name, definitions[name], fab_artwork=False)
                    identifier, footprint = adjusted_node(source, edits[component["ref"]])
                else:
                    identifier, footprint = adjusted_footprint(component, edits[component["ref"]], definitions)
                if library == "Project":
                    footprint.insert(2, [_S("version"), PCB_FORMAT_VERSION])
                (derived / (identifier.split(":")[1] + ".kicad_mod")).write_text(
                    sexpdata.dumps(footprint) + "\n")
        entries.append(_library_entry("TraceArtwork", "${KIPRJMOD}/TraceArtwork.pretty", "KiCad"))
    if definitions:
        project = work / "Project.pretty"
        project.mkdir()
        for identifier, definition in definitions.items():
            legacy = uses_legacy_fab_artwork(board_footprints, identifier)
            try:
                node = footprint_node(identifier, definition, fab_artwork=not legacy)
            except C6AntennaError:
                if identifier in referenced.get("Project", set()):
                    raise
                continue
            node[1] = identifier
            # Without a version, KiCad applies legacy through-hole defaults to the library copy.
            node.insert(2, [_S("version"), PCB_FORMAT_VERSION])
            (project / f"{identifier}.kicad_mod").write_text(sexpdata.dumps(node) + "\n")
        entries.append(_library_entry("Project", "${KIPRJMOD}/Project.pretty", "KiCad"))
    (work / "fp-lib-table").write_text(sexpdata.dumps([_S("fp_lib_table"), *entries]) + "\n")

    embedded = next((node for node in schematic if isinstance(node, list) and node
                     and str(node[0]) == "lib_symbols"), [])
    symbols = []
    for node in embedded[1:]:
        if (isinstance(node, list) and len(node) > 1 and str(node[0]) == "symbol"
                and isinstance(node[1], str) and node[1].startswith("Trace:")
                and _NAME.fullmatch(node[1][6:])):
            node[1] = node[1][6:]
            symbols.append(node)
    library = [_S("kicad_symbol_lib"), [_S("version"), 20231120],
               [_S("generator"), "trace"], *symbols]
    (work / "Trace.kicad_sym").write_text(sexpdata.dumps(library) + "\n")
    table = [_S("sym_lib_table"), _library_entry("Trace", "${KIPRJMOD}/Trace.kicad_sym", "KiCad")]
    (work / "sym-lib-table").write_text(sexpdata.dumps(table) + "\n")
