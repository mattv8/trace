"""Assembly-oriented checks of the native board, independent of routed vias."""

import csv
import re
from pathlib import Path

import sexpdata
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from shapely import affinity
from shapely.geometry import Point, Polygon
from shapely.strtree import STRtree

from .pcb import _courtyard
from .project_footprints import children, uses_legacy_fab_artwork
from .sim.parasitics.kicad import (
    PAD_SHAPES,
    pad_center,
    pad_shape,
    placement,
    rounded_box,
)
from .sim.parasitics.outlines import drawn, hole, pad_area

MASK_WEB_MM = 0.075
SETUP_ALIASES = {"solder_mask_margin": "pad_to_mask_clearance",
                 "solder_paste_margin": "pad_to_paste_clearance",
                 "solder_paste_margin_ratio": "pad_to_paste_clearance_ratio"}


def _value(node, name, default=0.0):
    items = children(node, name)
    return float(items[0][1]) if items else default


def _layers(pad):
    return {str(layer) for item in children(pad, "layers") for layer in item[1:]}


def _on_side(layers, side, kind):
    return f"{side}.{kind}" in layers or f"*.{kind}" in layers


def _reference(footprint):
    return next((str(item[2]) for item in children(footprint, "property")
                 if len(item) > 2 and item[1] == "Reference"), "")


def _finding(code, ref, evidence, message):
    return {"severity": "warning", "code": code, "ref": ref,
            "evidence": f"assembly-{evidence}-{ref.lower()}", "message": message}


def _pad_geometry(footprint, pad):
    center = pad_center(footprint, pad)
    return pad_shape(pad, center) if str(pad[3]) in PAD_SHAPES else pad_area(pad, center)


def _inherited(pad, footprint, setup, name):
    board = _value(setup, name, _value(setup, SETUP_ALIASES[name]))
    return _value(pad, name, _value(footprint, name, board))


def _paste_geometry(footprint, pad, setup):
    width, height = map(float, children(pad, "size")[0][1:3])
    margin = _inherited(pad, footprint, setup, "solder_paste_margin")
    ratio = _inherited(pad, footprint, setup, "solder_paste_margin_ratio")
    paste_width = max(0.0, width + 2 * margin + 2 * ratio * width)
    paste_height = max(0.0, height + 2 * margin + 2 * ratio * height)
    if not paste_width or not paste_height:
        return Polygon()
    center = pad_center(footprint, pad)
    angle = placement(pad)[2]
    kind = str(pad[3])
    if kind not in PAD_SHAPES:
        shape = affinity.rotate(_pad_geometry(footprint, pad), angle, origin=center)
        shape = affinity.scale(shape, paste_width / width, paste_height / height, origin=center)
        return affinity.rotate(shape, -angle, origin=center)
    corner_ratio = _value(pad, "roundrect_rratio", 0.5) if kind == "roundrect" else (
        0.5 if kind in {"circle", "oval"} else 0.0
    )
    return rounded_box(center, paste_width, paste_height, corner_ratio * min(paste_width, paste_height), angle)


def _mask_findings(footprint, pads, ref, default_margin):
    gaps = []
    for side in ("F", "B"):
        openings = []
        for pad in pads:
            try:
                if not _on_side(_layers(pad), side, "Mask"):
                    continue
                margin = _value(pad, "solder_mask_margin", _value(footprint, "solder_mask_margin", default_margin))
                shape = _pad_geometry(footprint, pad).buffer(margin) if margin else _pad_geometry(footprint, pad)
                if not shape.is_empty:
                    openings.append((pad, shape))
            except (ValueError, IndexError, TypeError):
                continue
        tree = STRtree([shape for _, shape in openings])
        for index, (pad, shape) in enumerate(openings):
            for other_index in tree.query(shape.buffer(MASK_WEB_MM)):
                if other_index <= index:
                    continue
                other, other_shape = openings[other_index]
                net = children(pad, "net")
                other_net = children(other, "net")
                try:
                    if (str(pad[1]) == str(other[1]) or
                            (net and other_net and net[0][1] not in (0, "") and net[0][1] == other_net[0][1])):
                        continue
                    gap = shape.distance(other_shape)
                    if gap < MASK_WEB_MM:
                        gaps.append(gap)
                except (ValueError, IndexError, TypeError):
                    continue
    if not gaps:
        return []
    message = (f"{ref}: {len(gaps)} narrow solder mask web pair(s); tightest gap is {min(gaps):.4f} mm "
               "(< 0.075 mm). Confirm mask registration with the board house.")
    return [_finding("mask_web_narrow", ref, "mask", message)]


def _hole_findings(footprint, pads, ref, setup):
    apertures = {}
    for side in ("F", "B"):
        apertures[side] = []
        for pad in pads:
            try:
                if _on_side(_layers(pad), side, "Paste"):
                    apertures[side].append(_paste_geometry(footprint, pad, setup))
            except (ValueError, IndexError, TypeError):
                continue
    count = 0
    for pad in pads:
        try:
            if str(pad[2]) != "thru_hole":
                continue
            drill = hole(pad, pad_center(footprint, pad))
            if any(_on_side(_layers(pad), side, "Mask") and
                   any(drill.intersects(aperture) for aperture in apertures[side]) for side in ("F", "B")):
                count += 1
        except (ValueError, IndexError, TypeError):
            continue
    if not count:
        return []
    message = (f"{ref}: {count} plated footprint hole(s) (distinct from tented routing vias) sit beneath paste "
               "with exposed mask openings. Confirm via-in-pad plugging/filling or paste adjustment with the vendor.")
    return [_finding("thermal_holes_under_paste", ref, "holes", message)]


def _pin_one_mark(footprint):
    try:
        pad = next((pad for pad in children(footprint, "pad") if len(pad) > 1 and str(pad[1]) == "1"), None)
        if pad is None:
            return False
        at = children(pad, "at")[0]
        center = Point(float(at[1]), float(at[2]))
        size = children(pad, "size")[0]
        reach = min(2.0, max(0.5, max(float(size[1]), float(size[2])) / 2 + 0.25))
        courtyard = _courtyard(footprint, {"x": 0, "y": 0})
        if courtyard is None:
            return False
        for item in footprint:
            if (not isinstance(item, list) or not item or str(item[0]) not in {"fp_circle", "fp_line", "fp_poly"}
                    or children(item, "layer") != [[sexpdata.Symbol("layer"), "F.Fab"]]):
                continue
            shape = drawn(item)
            if shape.length <= 2.0 and courtyard.covers(shape) and center.buffer(reach).covers(shape):
                return True
    except (ValueError, TypeError, IndexError):
        return False
    return False


def _artifact_findings(export_dir, footprints, is_assembly):
    problems = []
    pdf = export_dir / "assembly.pdf"
    if is_assembly and pdf.exists():
        try:
            if len(PdfReader(pdf, strict=True).pages) < 1:
                problems.append(pdf.name)
        except (PyPdfError, OSError, ValueError, EOFError):
            problems.append(pdf.name)
    layers = {"board-F_Mask.gts": ("F", "Mask"), "board-B_Mask.gbs": ("B", "Mask")}
    if is_assembly:
        layers.update({"board-F_Paste.gtp": ("F", "Paste"), "board-B_Paste.gbp": ("B", "Paste")})
    for name, (side, kind) in layers.items():
        path = export_dir / name
        if not path.exists():
            continue
        try:
            content = path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            problems.append(name)
            continue
        has_pads = any(_on_side(_layers(pad), side, kind)
                       for fp in footprints for pad in children(fp, "pad"))
        if not content.endswith("M02*") or (has_pads and not (
                "%ADD" in content or re.search(r"[XY][+-]?\d+.*D0?[123]\*", content))):
            problems.append(name)
    for name in ("board.drl", "board-PTH.drl"):
        path = export_dir / name
        if path.exists():
            try:
                if not path.read_text(encoding="ascii").strip().endswith("M30"):
                    problems.append(name)
            except (OSError, UnicodeError):
                problems.append(name)
    return [_finding("assembly_export_mismatch", "board", "export",
                     f"Assembly export {name} is unreadable, empty or incomplete.") for name in problems]


def _export_findings(design, footprints, export_dir, is_assembly):
    position = export_dir / "position.csv"
    refs = None
    problems = []
    if is_assembly and position.exists():
        try:
            with position.open(newline="", encoding="utf-8-sig") as stream:
                reader = csv.DictReader(stream, strict=True)
                column = next((name for name in reader.fieldnames or [] if name.strip().lower() in
                               {"ref", "designator"}), None)
                if column is None:
                    raise ValueError("missing reference column")
                refs = {row[column].strip() for row in reader if row[column] is not None}
        except (csv.Error, OSError, ValueError, UnicodeDecodeError):
            problems.append(position.name)
    exported_board = export_dir / "board.kicad_pcb"
    if exported_board.exists():
        try:
            footprints = children(sexpdata.loads(exported_board.read_text()), "footprint")
        except (OSError, ValueError, IndexError, TypeError,
                sexpdata.ExpectClosingBracket, sexpdata.ExpectNothing, sexpdata.ExpectSExp):
            problems.append(exported_board.name)
    findings = _artifact_findings(export_dir, footprints, is_assembly)
    findings.extend(_finding("assembly_export_mismatch", "board", "export",
                             f"Assembly export {name} is unreadable, empty or incomplete.") for name in problems)
    definitions = design.get("project_footprints") or {}
    for component in design.get("components", []):
        identifier = component.get("footprint", "")
        if not identifier.startswith("Project:") or identifier[8:] not in definitions:
            continue
        ref = component["ref"]
        footprint = next((item for item in footprints if _reference(item) == ref), None)
        properties = children(footprint, "property") if footprint else []
        visible = any(len(item) > 1 and item[1] == "Reference" and children(item, "layer") == [[sexpdata.Symbol("layer"), "F.Fab"]]
                      and not children(item, "hide") for item in properties)
        has_pin_one = any(str(pad["number"]) == "1" for pad in definitions[identifier[8:]].get("pads", []))
        mark = not has_pin_one or (footprint and _pin_one_mark(footprint))
        legacy = bool(footprint) and uses_legacy_fab_artwork([footprint], identifier[8:], {ref})
        unplaced = refs is not None and component.get("assembly") != "board-only" and ref not in refs
        if unplaced or not (legacy or (visible and mark)):
            findings.append(_finding("assembly_export_mismatch", ref, "export",
                                     f"{ref}: assembly export is missing the position, visible reference or pin-one mark."))
    return findings


def assembly_findings(design: dict, board_path: Path, export_dir: Path | None = None) -> list[dict]:
    """Report mask, plated-hole and assembly-export review findings."""
    is_assembly = ((design.get("fabrication") or {}).get("scope") or "assembly") == "assembly"
    board = sexpdata.loads(board_path.read_text())
    footprints = children(board, "footprint")
    setup = next(iter(children(board, "setup")), [])
    try:
        default_margin = _inherited([], [], setup, "solder_mask_margin")
    except (ValueError, IndexError, TypeError):
        default_margin = 0.0
    findings = []
    for footprint in footprints:
        try:
            ref = _reference(footprint)
            pads = children(footprint, "pad")
            findings.extend(_mask_findings(footprint, pads, ref, default_margin))
            if is_assembly:
                findings.extend(_hole_findings(footprint, pads, ref, setup))
        except (ValueError, IndexError, TypeError):
            continue
    if export_dir is not None and export_dir.exists():
        findings.extend(_export_findings(design, footprints, export_dir, is_assembly))
    return findings
