"""Bounded KiCad CLI jobs operating on isolated copies of revision files."""

import csv
import json
import logging
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

import sexpdata
from pypdf import PdfWriter
from pypdf.errors import PyPdfError
from shapely.geometry import Polygon, box

from . import routed_paths
from .assembly_checks import assembly_findings
from .engineering import PAD_SPACING_CODE
from .fabrication import target_of
from .kicad_libraries import prepare_libraries
from .manufacturing import qualify
from .pad_spacing import pad_spacing_findings
from .sim import host
from .sim.parasitics.board_check import board_findings
from .sim.parity import board_parity, c6_antenna_findings, manufacturing_parity

logger = logging.getLogger(__name__)
KICAD_LOCK = "kicad.lock"

TIMEOUT_SECONDS = 45
ASK_SECONDS = 1.0  # How often a longer limit is asked for again.
MAX_FILE_BYTES = 100 * 1024 * 1024
MAX_REPORT_BYTES = 10 * 1024 * 1024
MAX_FILES = 100
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
SVG_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
SVG_TOKEN = re.compile(rf"[MLZ]|{SVG_NUMBER}")
WIRE_SEGMENT = re.compile(
    rf"\(wire\s+\(pts\s+\(xy\s+({SVG_NUMBER})\s+({SVG_NUMBER})\)"
    rf"\s+\(xy\s+({SVG_NUMBER})\s+({SVG_NUMBER})\)\)"
)
SVG_LINE = re.compile(rf"\s*M\s*({SVG_NUMBER})[,\s]+({SVG_NUMBER})\s*L\s*({SVG_NUMBER})[,\s]+({SVG_NUMBER})\s*")
SVG_STROKE_WIDTH = re.compile(rf"\s*({SVG_NUMBER})(?:mm|px)?\s*", re.IGNORECASE)
SVG_COLOR = re.compile(r"#[0-9a-f]{3}(?:[0-9a-f]|[0-9a-f]{3}(?:[0-9a-f]{2})?)?\Z", re.IGNORECASE)
# kicad-cli exports schematics using the default colour theme.
SCHEMATIC_WIRE_COLOR = "#009600"
# Jobs that measure routed paths on the verified refilled board. Only checks and manufacturing turn them into findings.
ROUTED_PATH_KINDS = frozenset({"checks", "manufacturing", "preview", "route_candidate"})
ROUTED_PATH_FINDING_KINDS = frozenset({"checks", "manufacturing"})


def _schematic_wire_counts(schematic: Path, svg: Path) -> tuple[int, int]:
    def segment(values):
        points = [(round(float(values[i]), 2), round(float(values[i + 1]), 2)) for i in (0, 2)]
        return tuple(sorted(points))

    text = schematic.read_text()
    matches = list(WIRE_SEGMENT.finditer(text))
    wire_count = len(re.findall(r"\(wire\b", text))
    if wire_count:
        try:
            sexpdata.loads(text)
        except (sexpdata.ExpectClosingBracket, sexpdata.ExpectNothing) as exc:
            raise ValueError("malformed schematic") from exc
    if len(matches) != wire_count:
        raise ValueError("malformed schematic wire")
    wires = [segment(match.groups()) for match in matches]
    if not wires:
        return 0, 0
    visible = set()
    allowed_attributes = {
        "svg": {"version", "width", "height", "viewBox"},
        "g": {"style", "class", "transform"},
        "path": {"d", "style", "class"},
    }
    colors = {"none", "black", "white", "red", "green", "blue", "yellow", "gray", "grey"}
    stack = [(ET.parse(svg).getroot(), {}, True)]
    while stack:
        element, inherited, valid = stack.pop()
        tag = element.tag.rsplit("}", 1)[-1]
        valid &= tag in allowed_attributes and set(element.attrib) <= allowed_attributes.get(tag, set())
        if "transform" in element.attrib:
            valid &= element.get("transform") == "translate(0 0) scale(1 1)"
        properties = {}
        for declaration in element.get("style", "").split(";"):
            if not declaration.strip():
                continue
            if ":" not in declaration:
                valid = False
                continue
            key, value = (part.strip().lower() for part in declaration.split(":", 1))
            if key in {"fill", "stroke"}:
                valid &= bool(SVG_COLOR.fullmatch(value)) or value in colors
            elif key in {"fill-opacity", "stroke-opacity"}:
                valid &= bool(re.fullmatch(SVG_NUMBER, value)) and 0 <= float(value) <= 1
            elif key == "stroke-width":
                valid &= bool(SVG_STROKE_WIDTH.fullmatch(value))
            elif key == "stroke-linecap":
                valid &= value in {"round", "butt", "square"}
            elif key == "stroke-linejoin":
                valid &= value in {"round", "miter", "bevel"}
            else:
                valid = False
            properties[key] = value
        style = dict(inherited)
        style.update({key: properties[key] for key in ("stroke", "stroke-width", "stroke-opacity") if key in properties})
        if tag == "path":
            match = SVG_LINE.fullmatch(element.get("d", ""))
            if valid and match and segment(match.groups()) in wires:
                width = SVG_STROKE_WIDTH.fullmatch(style.get("stroke-width", "0"))
                if (width and float(style.get("stroke-opacity", "1")) > 0 and float(width[1]) > 0
                        and style.get("stroke", "").lower() == SCHEMATIC_WIRE_COLOR):
                    visible.add(segment(match.groups()))
        stack.extend((child, style, valid) for child in element)
    return len(wires), sum(wire in visible for wire in wires)


def _crop_schematic(path: Path) -> None:
    tree = ET.parse(path)
    root = tree.getroot()
    xs, ys = [], []
    for element in root.iter():
        kind = element.tag.rsplit("}", 1)[-1]
        if kind == "path":
            data = element.get("d", "")
            tokens = SVG_TOKEN.findall(data)
            if re.sub(r"[\s,]+", "", SVG_TOKEN.sub("", data)):
                raise ValueError("unsupported schematic SVG path")
            coordinates = [token for token in tokens if token not in {"M", "L", "Z"}]
            if len(coordinates) % 2:
                raise ValueError("invalid schematic SVG path")
            xs.extend(float(value) for value in coordinates[::2])
            ys.extend(float(value) for value in coordinates[1::2])
        elif kind == "circle":
            cx, cy, radius = (float(element.get(attr, "nan")) for attr in ("cx", "cy", "r"))
            if radius < 0 or not all(math.isfinite(value) for value in (cx, cy, radius)):
                raise ValueError("invalid schematic junction")
            xs.extend((cx - radius, cx + radius))
            ys.extend((cy - radius, cy + radius))
        elif kind == "rect":
            x, y = float(element.get("x", "0")), float(element.get("y", "0"))
            xs.extend((x, x + float(element.get("width", "0"))))
            ys.extend((y, y + float(element.get("height", "0"))))
        elif kind not in {"svg", "g", "title", "desc", "text"}:
            raise ValueError(f"unsupported schematic SVG element: {kind}")
        transform = element.get("transform")
        if transform and transform != "translate(0 0) scale(1 1)":
            raise ValueError("unsupported schematic SVG transform")
    if not xs or not ys or not all(math.isfinite(value) for value in (*xs, *ys)):
        return
    margin = 2
    x, y = min(xs) - margin, min(ys) - margin
    width, height = max(xs) - x + margin, max(ys) - y + margin
    root.set("viewBox", f"{x:g} {y:g} {width:g} {height:g}")
    root.set("width", f"{width:g}mm")
    root.set("height", f"{height:g}mm")
    tree.write(path, encoding="utf-8", xml_declaration=True)


def _finding(severity: str, code: str, message: str) -> dict:
    return {"severity": severity, "code": code, "message": message}


def _cgroup_oom_kills() -> tuple[Path, int] | None:
    try:
        chains = [chain for chain in host._cgroup_chains("memory") if chain.kind == "v2" and chain.resolved]
        if len(chains) != 1:
            return None
        directory = chains[0].directories[-1]
        try:
            path = directory / "memory.events.local"
            text = path.read_text()
        except OSError:
            path = directory / "memory.events"
            text = path.read_text()
        for line in text.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == "oom_kill" and parts[1].isascii() and parts[1].isdecimal():
                return path, int(parts[1])
    except (OSError, ValueError):
        return None
    return None


def _cgroup_cpu_throttled() -> dict[Path, int] | None:
    try:
        chains = [chain for chain in host._cgroup_chains("cpu") if chain.kind == "v2" and chain.resolved]
        if len(chains) != 1:
            return None
        result = {}
        for directory in chains[0].directories:
            path = directory / "cpu.stat"
            try:
                values = dict(line.split() for line in path.read_text().splitlines() if len(line.split()) == 2)
                result[path] = int(values["throttled_usec"])
            except (OSError, ValueError, KeyError):
                continue
        return result or None
    except (OSError, ValueError, IndexError):
        return None


def _violation_message(violation: dict) -> str:
    message = str(violation.get("description", violation.get("message", "KiCad violation")))
    items = violation.get("items", [])
    if not isinstance(items, list):
        return message
    details = []
    for item in items:
        if not isinstance(item, dict):
            continue
        detail = str(item.get("description", "KiCad item"))
        position = item.get("pos")
        if isinstance(position, dict) and "x" in position and "y" in position:
            detail += f" at ({position['x']}, {position['y']}) mm"
        if item.get("uuid"):
            detail += f" [{item['uuid']}]"
        details.append(detail)
    return message + (": " + "; ".join(details) if details else "")


def report_findings(report: dict):
    """Yield the findings in a KiCad report in report order."""
    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {"violations", "unconnected_items", "schematic_parity"}:
                    if not isinstance(child, list) or any(not isinstance(item, dict) for item in child):
                        raise ValueError(f"invalid {key} list")
                    for item in child:
                        severity = item.get("severity", "error")
                        if severity not in {"error", "warning", "info"}:
                            severity = "info" if severity == "exclusion" else "error"
                        yield _finding(severity, str(item.get("type", "kicad_violation")), _violation_message(item))
                else:
                    yield from visit(child)
        elif isinstance(value, list):
            for child in value:
                yield from visit(child)
    yield from visit(report)


def _ground_plane_findings(board: Path, design: dict) -> list[dict]:
    if design.get("layers", 2) != 4 or not any(
        "GND" in component.get("pins", {}).values() for component in design.get("components", [])
    ):
        return []
    root = sexpdata.loads(board.read_text())
    regions = 0
    overlaps = False
    cutouts = [box(c["x"], c["y"], c["x"] + c["width"], c["y"] + c["height"])
               for c in design.get("constraints", {}).get("plane_cutouts", [])]
    for zone in root:
        if not isinstance(zone, list) or not zone or str(zone[0]) != "zone":
            continue
        parts = [part for part in zone if isinstance(part, list) and part]
        if not any(str(p[0]) in {"net", "net_name"} and p[1:] == ["GND"] for p in parts):
            continue
        if not any(str(p[0]) == "layer" and p[1:] == ["In1.Cu"] for p in parts):
            continue
        for polygon in (p for p in parts if str(p[0]) == "filled_polygon"):
            regions += 1
            if cutouts:
                pts = next(p for p in polygon if isinstance(p, list) and p and str(p[0]) == "pts")
                shape = Polygon([(float(p[1]), float(p[2])) for p in pts[1:]])
                overlaps |= any(shape.intersection(cutout).area > 0.01 for cutout in cutouts)
    findings = []
    if regions != 1:
        message = ("In1.Cu GND plane has no filled regions." if not regions
                   else f"In1.Cu GND plane is split into {regions} regions.")
        findings.append(_finding("warning", "ground_plane", message))
    if overlaps:
        findings.append(_finding("warning", "plane_cutout", "In1.Cu GND copper overlaps a plane cutout."))
    return findings


class KicadKilled(RuntimeError):
    """KiCad was ended from outside, usually by the kernel for lack of memory, which says nothing about the board."""

    def __init__(self, *args, memory: bool = False):
        super().__init__(*args)
        self.memory = memory


class KicadTooSlow(RuntimeError):
    """KiCad did not end within its time, which says nothing about the board either."""


class _Job:
    def __init__(self, cli: str, work: Path, artifacts: Path, seconds_left: Callable[[], float] = lambda: 0.0):
        """Each command gets TIMEOUT_SECONDS, or the seconds that are left if these are more."""
        self.cli = cli
        self.work = work
        self.artifacts = artifacts
        self.seconds_left = seconds_left
        self.findings: list[dict] = []
        self.failed = False
        self.board_filled = False
        self.kicad_killed = False
        self.kicad_too_slow = False
        self.termination: dict | None = None

    def _wait(self, process: subprocess.Popen) -> int:
        deadline = time.monotonic() + TIMEOUT_SECONDS
        while (left := max(deadline - time.monotonic(), self.seconds_left())) > 0:
            try:
                return process.wait(timeout=min(left, ASK_SECONDS))
            except subprocess.TimeoutExpired:
                continue
        raise subprocess.TimeoutExpired(process.args, TIMEOUT_SECONDS)

    def command(self, args: list[str], label: str) -> bool:
        output = bytearray()
        oom_before = _cgroup_oom_kills()

        def drain(stream) -> None:
            while chunk := stream.read(4096):
                output.extend(chunk[:max(0, 65536 - len(output))])

        try:
            process = subprocess.Popen(
                [self.cli, *args], cwd=self.work, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env={
                    "PATH": os.defpath,
                    "HOME": str(self.work),
                    **{key: os.environ[key] for key in ("KICAD10_FOOTPRINT_DIR", "KICAD10_3DMODEL_DIR") if key in os.environ},
                },
            )
            try:
                reader = threading.Thread(target=drain, args=(process.stdout,), daemon=True)
                reader.start()
                try:
                    returncode = self._wait(process)
                except subprocess.TimeoutExpired:
                    self.kicad_too_slow = True
                    process.kill()
                    process.wait()
                    raise
                finally:
                    reader.join(timeout=1)
            except (KeyboardInterrupt, SystemExit) as exc:
                process.kill()
                process.wait()
                self.termination = {"kind": "cancelled", "step": label, "transient": True}
                self.findings.append(_finding("error", "kicad_command_failed", f"{label}: KiCad stopped (cancelled)"))
                self.failed = True
                exc.kicad_cancellation = {"findings": self.findings, "termination": self.termination}
                raise
        except subprocess.TimeoutExpired:
            if self.termination is None or self.termination.get("transient"):
                self.termination = {"kind": "timeout", "step": label, "transient": False}
            self.findings.append(_finding("error", "kicad_command_failed", f"{label}: KiCad stopped (time limit)"))
            self.failed = True
            return False
        except OSError as exc:
            if self.termination is None or self.termination.get("transient"):
                self.termination = {"kind": "unknown", "step": label, "transient": False}
            self.findings.append(_finding("error", "kicad_command_failed", f"{label}: {type(exc).__name__}"))
            self.failed = True
            return False
        if returncode != 0:
            oom_after = _cgroup_oom_kills()
            if returncode == -signal.SIGKILL:
                self.kicad_killed = True
                memory = (oom_before is not None and oom_after is not None
                          and oom_before[0] == oom_after[0] and oom_after[1] > oom_before[1])
                kind = "memory" if memory else "signal"
                message = f"{label}: KiCad stopped (memory limit)" if memory else f"{label}: KiCad stopped (signal {int(signal.SIGKILL)})"
                term = {"kind": kind, "step": label, "signal": int(signal.SIGKILL), "transient": True}
            elif returncode < 0:
                sig = -returncode
                message = f"{label}: KiCad stopped (signal {sig})"
                term = {"kind": "signal", "step": label, "signal": sig,
                        "transient": sig in (int(signal.SIGKILL), int(signal.SIGTERM))}
            else:
                message = f"{label}: KiCad stopped (exited {returncode})"
                term = {"kind": "exit", "step": label, "exit_code": returncode, "transient": False}
            logger.debug("KiCad %s stopped: kind=%s returncode=%d", label, term["kind"], returncode)
            if self.termination is None or (self.termination.get("transient") and not term["transient"]):
                self.termination = term
            self.findings.append(_finding("error", "kicad_command_failed", message))
            self.failed = True
            return False
        if label == "parity.json" and b"failed to fetch schematic netlist" in bytes(output).lower():
            if self.termination is None or self.termination.get("transient"):
                self.termination = {"kind": "unknown", "step": label, "transient": False}
            self.findings.append(_finding("error", "parity_unavailable", "KiCad could not run schematic parity checks"))
            self.failed = True
        return True

    def export(self, args: list[str], name: str) -> None:
        target = self.artifacts / name
        if not self.command([*args, "-o", str(target)], name):
            if target.is_file() or target.is_symlink():
                target.unlink()
        else:
            if (not target.is_file() or target.is_symlink()
                    or not 0 < target.stat().st_size <= MAX_FILE_BYTES):
                self.findings.append(_finding("error", "missing_output", f"{name} was not produced"))
                self.failed = True
                if target.is_file() or target.is_symlink():
                    target.unlink()

    def export_optional(self, args: list[str], name: str) -> None:
        """Export a file that the board house does not need: a failure is a warning and does not fail the job."""
        failed_before = self.failed
        termination_before = self.termination
        findings_before = len(self.findings)
        self.export(args, name)
        self.failed = failed_before
        self.termination = termination_before
        for finding in self.findings[findings_before:]:
            finding["severity"] = "warning"

    def export_dir(self, args: list[str], name: str, expected_suffix: str) -> list[Path]:
        target = self.work / name
        target.mkdir()
        if not self.command([*args, "-o", str(target)], name):
            return []
        files = sorted(target.iterdir())
        if not files or len(files) > MAX_FILES or any(
            not path.is_file() or path.is_symlink() or not SAFE_NAME.fullmatch(path.name)
            or path.stat().st_size > MAX_FILE_BYTES for path in files
        ) or not any(path.suffix.lower() == expected_suffix for path in files):
            self.findings.append(_finding("error", "invalid_output", f"{name} export was empty or invalid"))
            self.failed = True
            return []
        return files

    def checks(self) -> None:
        self._check("erc.json", ["sch", "erc", "--format", "json", "board.kicad_sch"])
        self.fill_zones()

    def fill_zones(self) -> None:
        """Run the full design rule check, which also saves the board with filled zones."""
        self._check("parity.json", ["pcb", "drc", "--format", "json", "--schematic-parity", "--refill-zones",
                                    "--save-board", "board.kicad_pcb"])

    def _check(self, name: str, args: list[str]) -> None:
        board = self.work / "board.kicad_pcb"
        before = board.stat().st_mtime_ns if name == "parity.json" else None
        original = sexpdata.loads(board.read_text()) if name == "parity.json" else []
        original_zones = [
            item for item in original if isinstance(item, list) and item and str(item[0]) == "zone"
            and not any(isinstance(part, list) and part and str(part[0]) == "keepout" for part in item)
        ]
        self.export(args, name)
        path = self.artifacts / name
        if not path.is_file():
            return
        try:
            if path.stat().st_size > MAX_REPORT_BYTES:
                raise ValueError("report too large")
            report = json.loads(path.read_text())
            if not isinstance(report, dict):
                raise ValueError("report must be an object")  # noqa: TRY004 - malformed JSON report
            self._report_findings(report, name)
            if name == "parity.json":
                root = sexpdata.loads(board.read_text())
                zones = [item for item in root if isinstance(item, list) and item and str(item[0]) == "zone"
                         and not any(isinstance(part, list) and part and str(part[0]) == "keepout" for part in item)]
                if len(zones) != len(original_zones) or (zones and (board.stat().st_mtime_ns == before or any(
                    not any(isinstance(part, list) and part and str(part[0]) == "filled_polygon" for part in zone)
                    for zone in zones
                ))):
                    raise ValueError("refill did not save filled polygons")
                self.board_filled = True
                # Parity adds schematic checks to the full DRC. A second run can
                # choose different endpoints for the same disconnected islands.
                shutil.copyfile(path, self.artifacts / "drc.json")
        except (ValueError, OSError) as exc:
            self.findings.append(_finding("error", "invalid_report", f"{name}: {exc}"))
            self.failed = True

    def _report_findings(self, report: dict, name: str) -> None:
        required = ("sheets",) if name == "erc.json" else ("violations", "unconnected_items", "schematic_parity")
        if not all(isinstance(report.get(key), list) for key in required):
            self.findings.append(_finding("error", "invalid_report", f"{name}: unrecognized report"))
            self.failed = True
            return
        if name == "erc.json" and (
            not report["sheets"] or any(
                not isinstance(sheet, dict) or not isinstance(sheet.get("violations"), list)
                for sheet in report["sheets"]
            )
        ):
            raise ValueError("invalid sheets list")
        for finding in report_findings(report):
            self.findings.append(finding)
            if finding["severity"] == "error":
                self.failed = True

    def _preview_layers(self, board: str, layers: list[str], directory: str, suffix: str = "") -> None:
        args = ["pcb", "export", "svg", "--mode-multi", "--exclude-drawing-sheet",
                "--page-size-mode", "2", "--layers", ",".join(layers), board]
        files = {path.name: path for path in self.export_dir(args, directory, ".svg")}
        if not files:
            return  # export_dir already reported the failure
        for layer in layers:
            name = layer.replace(".", "_")
            source = files.get(f"board-{name}.svg")
            target = f"pcb-{name}{suffix}.svg"
            if source is None or not 0 < source.stat().st_size <= MAX_FILE_BYTES:
                self.findings.append(_finding("error", "missing_output", f"{target} was not produced"))
                self.failed = True
            else:
                shutil.copyfile(source, self.artifacts / target)

    def _preview_without_fills(self, copper: list[str]) -> None:
        root = sexpdata.loads((self.work / "board.kicad_pcb").read_text())
        filled_layers = set()
        for zone in root:
            if not isinstance(zone, list) or not zone or str(zone[0]) != "zone":
                continue
            for part in zone:
                if isinstance(part, list) and part and str(part[0]) == "filled_polygon":
                    filled_layers.update(str(item[1]) for item in part
                                         if isinstance(item, list) and len(item) > 1 and str(item[0]) == "layer")
            zone[:] = [part for part in zone
                       if not (isinstance(part, list) and part and str(part[0]) == "filled_polygon")]
        layers = [layer for layer in copper if layer in filled_layers]
        if layers:
            directory = self.work / "no-fill-board"
            directory.mkdir()
            (directory / "board.kicad_pcb").write_text(sexpdata.dumps(root))
            self._preview_layers("no-fill-board/board.kicad_pcb", layers, "no-fill-svg", "-nofill")

    def preview(self, layers: int) -> None:
        files = self.export_dir(["sch", "export", "svg", "--exclude-drawing-sheet", "--no-background-color", "board.kicad_sch"], "schematic-svg", ".svg")
        if len(files) == 1:
            try:
                total, drawn = _schematic_wire_counts(self.work / "board.kicad_sch", files[0])
            except (ET.ParseError, ValueError, OSError) as exc:
                self.findings.append(_finding("error", "schematic_render", f"schematic.svg: {exc}"))
                self.failed = True
            else:
                if drawn != total:
                    self.findings.append(_finding("error", "schematic_render",
                                                  f"{total - drawn} of {total} schematic wires are not drawn in the render."))
                    self.failed = True
                try:
                    _crop_schematic(files[0])
                    shutil.copyfile(files[0], self.artifacts / "schematic.svg")
                except (ET.ParseError, ValueError) as exc:
                    self.findings.append(_finding("error", "invalid_output", f"schematic.svg: {exc}"))
                    self.failed = True
        elif files:
            self.findings.append(_finding("error", "multiple_sheets", "Schematic preview requires a single sheet"))
            self.failed = True
        self.export(["pcb", "export", "svg", "--layers", "F.Cu,F.Paste,F.Mask,F.Silkscreen,Edge.Cuts", "--exclude-drawing-sheet", "--page-size-mode", "2", "--mode-single", "board.kicad_pcb"], "pcb.svg")
        copper = ["F.Cu", *(f"In{i}.Cu" for i in range(1, layers - 1)), "B.Cu"]
        other = [f"{side}.{layer}" for layer in ("Mask", "Paste", "Silkscreen", "Courtyard", "Fab")
                 for side in ("F", "B")]
        self._preview_layers("board.kicad_pcb", [*copper, *other, "Edge.Cuts"], "pcb-svg")
        self._preview_without_fills(copper)
        self.export(["pcb", "render", "--side", "top", "--width", "1024", "--height", "1024", "board.kicad_pcb"], "top.png")
        self.export_optional(["pcb", "render", "--width", "960", "--height", "640", "--background", "transparent",
                              "--quality", "high", "--rotate", "-45,0,45", "--zoom", "0.8", "board.kicad_pcb"], "iso.png")
        self.export(["pcb", "export", "glb", "--include-silkscreen", "board.kicad_pcb"], "board.glb")

    def _assembly_drawing(self, labels: list[dict]) -> None:
        command = ["pcb", "export", "pdf", "--mode-single", "--layers"]
        if not labels:
            self.export([*command, "F.Fab,B.Fab,Edge.Cuts", "board.kicad_pcb"], "assembly.pdf")
            return
        board = self._board_with_fab_labels()
        if all(label["side"] == "top" for label in labels):
            self.export([*command, "F.Fab,B.Fab,Edge.Cuts", board], "assembly.pdf")
            return
        self.export([*command, "F.Fab,Edge.Cuts", board], "assembly.pdf")
        self.export([*command, "B.Fab,Edge.Cuts", "--mirror", board], "assembly-bottom.pdf")
        self._append_page("assembly.pdf", "assembly-bottom.pdf")

    def _board_with_fab_labels(self) -> str:
        """Write a copy of the board whose labels are on the assembly drawing's layers, and return its relative path."""
        root = sexpdata.loads((self.work / "board.kicad_pcb").read_text())
        for text in root:
            if isinstance(text, list) and text and str(text[0]) == "gr_text":
                layer = next(part for part in text if isinstance(part, list) and part and str(part[0]) == "layer")
                layer[1] = {"F.SilkS": "F.Fab", "B.SilkS": "B.Fab"}[layer[1]]
        directory = self.work / "assembly-board"
        directory.mkdir()
        (directory / "board.kicad_pcb").write_text(sexpdata.dumps(root))
        return "assembly-board/board.kicad_pcb"

    def _append_page(self, name: str, extra: str) -> None:
        """Move the page of extra to the end of name. Without both pages there is no drawing."""
        target, page = self.artifacts / name, self.artifacts / extra
        try:
            if target.is_file() and page.is_file():
                with PdfWriter() as pages:
                    pages.append(target)
                    pages.append(page)
                    pages.write(target)
            else:
                target.unlink(missing_ok=True)
        except PyPdfError as exc:
            self.findings.append(_finding("error", "invalid_output", f"{name}: {exc}"))
            self.failed = True
            target.unlink(missing_ok=True)
        finally:
            page.unlink(missing_ok=True)

    def manufacturing(self, layers: int) -> None:
        design = json.loads((self.work / "design.json").read_text())
        is_assembly = ((design.get("fabrication") or {}).get("scope") or "assembly") == "assembly"
        shutil.copyfile(self.work / "design.json", self.artifacts / "design.json")
        copper = ["F.Cu", *(f"In{i}.Cu" for i in range(1, layers - 1)), "B.Cu"]
        paste = ["F.Paste", "B.Paste"] if is_assembly else []
        layers_arg = ",".join([*copper, "F.Mask", "B.Mask", "F.Silkscreen", "B.Silkscreen", *paste, "Edge.Cuts"])
        for name, args, suffix in [
            ("gerbers", ["pcb", "export", "gerbers", "--layers", layers_arg, "board.kicad_pcb"], ".gtl"),
            ("drills", ["pcb", "export", "drill", "board.kicad_pcb"], ".drl"),
        ]:
            for path in self.export_dir(args, name, suffix):
                shutil.copyfile(path, self.artifacts / path.name)
        if is_assembly:
            self.export(["pcb", "export", "pos", "--format", "csv", "--units", "mm", "board.kicad_pcb"], "position.csv")
            with (self.artifacts / "bom.csv").open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(["Reference", "Value", "Footprint", "MPN"])
                for component in design.get("components", []):
                    if component.get("assembly") == "board-only":
                        continue
                    cells = [str(component.get(key, "")) for key in ("ref", "value", "footprint", "mpn")]
                    writer.writerow(["'" + cell if cell.lstrip(" ").startswith(("=", "+", "-", "@", "\t", "\r", "\n")) else cell for cell in cells])
            self._assembly_drawing(design.get("silkscreen", []))
        self.export(["pcb", "export", "step", "board.kicad_pcb"], "board.step")


def fill_zones(source: Path, target: Path, seconds_left: Callable[[], float]) -> None:
    """Write the board of a revision with filled zones, by the same command as the checks job. KiCad gets the seconds that
    are left, at least as many as in that job.

    Raises KicadKilled when KiCad was killed, KicadTooSlow when its time ran out, and ValueError when it could not fill
    the board."""
    executable = shutil.which(os.environ.get("KICAD_CLI", "kicad-cli"))
    if not executable:
        raise ValueError("KiCad is not available, so the copper areas of the board could not be filled")
    with tempfile.TemporaryDirectory(prefix="trace-fill-") as temporary:
        root = Path(temporary)
        work, artifacts = root / "work", root / "artifacts"
        work.mkdir()
        artifacts.mkdir()
        _copy_source(source, work)
        prepare_libraries(work)
        job = _Job(str(Path(executable).resolve()), work, artifacts, seconds_left)
        job.fill_zones()
        if job.kicad_killed:
            raise KicadKilled(memory=bool(job.termination and job.termination.get("kind") == "memory"))
        if job.kicad_too_slow:
            raise KicadTooSlow
        if not job.board_filled:
            raise ValueError("KiCad could not fill the copper areas of the board. Run the board checks to see why")
        shutil.copyfile(work / "board.kicad_pcb", target)


def _copy_source(source: Path, work: Path) -> None:
    for name in ("design.json", "board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
        path = source / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError(f"invalid source file: {name}")
        shutil.copyfile(path, work / name)


def run_job(source: Path, out: Path, kind: str, generation_findings: list[dict] | None = None,
            *, revision: str = "", firmware: dict | None = None, first_article: dict | None = None,
            decisions: dict | None = None) -> dict:
    """Execute an isolated, finite set of commands and return truthful status."""
    if kind not in {"checks", "preview", "manufacturing", "route_candidate"}:
        return {"status": "failed", "findings": [_finding("error", "unknown_job", f"Unknown job kind: {kind}")]}
    cli = os.environ.get("KICAD_CLI", "kicad-cli")
    executable = shutil.which(cli)
    if not executable:
        return {"status": "failed", "findings": [_finding("error", "kicad_unavailable", "KiCad CLI is unavailable")]}
    try:
        source, out = Path(source).resolve(), Path(out).resolve()
        if source == out or source in out.parents or out in source.parents:
            raise ValueError("source and output must be separate directories")
        out.mkdir(parents=True, exist_ok=True)
        if any(out.iterdir()):
            raise ValueError("output directory must be empty")
        with tempfile.TemporaryDirectory(prefix="trace-job-") as temp:
            root = Path(temp)
            work, artifacts = root / "work", root / "artifacts"
            work.mkdir()
            artifacts.mkdir()
            _copy_source(source, work)
            design = json.loads((work / "design.json").read_text())
            layers = design.get("layers", 2)
            if not isinstance(layers, int) or isinstance(layers, bool) or layers < 2 or layers > 32 or layers % 2:
                raise ValueError("invalid copper layer count")
            job = _Job(str(Path(executable).resolve()), work, artifacts)
            job.findings.extend(generation_findings or [])
            if any(finding.get("severity") == "error" for finding in job.findings):
                job.failed = True
            has_board_only = kind == "manufacturing" and any(
                part.get("assembly") == "board-only" for part in design.get("components", [])
            )
            parity = manufacturing_parity if has_board_only else board_parity
            check_parity = has_board_only or design.get("simulation_spec") is not None
            board_path = work / "board.kicad_pcb"
            antenna_findings = c6_antenna_findings(design, board_path)
            job.findings.extend(antenna_findings)
            if antenna_findings:
                job.failed = True
            else:
                prepare_libraries(work)
            parity_findings = parity(design, board_path) if check_parity else []
            job.findings.extend(parity_findings)
            if any(finding["severity"] == "error" for finding in parity_findings):
                job.failed = True
            if not antenna_findings and not any(finding["code"].endswith("_parity_unavailable") for finding in parity_findings):
                job.checks()
            if job.board_filled:
                antenna_findings = c6_antenna_findings(design, board_path)
                job.findings.extend(antenna_findings)
                if antenna_findings:
                    job.failed = True
                    job.board_filled = False
            if check_parity and job.board_filled:
                for finding in parity(design, board_path):
                    if finding not in job.findings:
                        job.findings.append(finding)
                    if finding["severity"] == "error":
                        job.failed = True
            if job.board_filled:
                job.findings.extend(_ground_plane_findings(work / "board.kicad_pcb", design))
                shutil.copyfile(work / "board.kicad_pcb", artifacts / "board.kicad_pcb")
            routed = None
            # Only a verified refill is measured: an unverified rewrite of the board is never published.
            if job.board_filled and kind in ROUTED_PATH_KINDS and (design.get("rules") or {}).get("routed_paths"):
                routed = routed_paths.evaluate_file(work / "board.kicad_pcb", design, revision=revision or None)
                # A candidate stays ready while its routed paths are fixed, so pcb_route_apply can still save it.
                if kind in ROUTED_PATH_FINDING_KINDS:
                    job.findings.extend(routed_paths.findings_for_evaluation(routed))
            gate = None
            if kind == "preview" and job.board_filled:
                job.preview(layers)
            elif kind == "manufacturing" and job.board_filled:
                job.manufacturing(layers)
                job.findings.extend(assembly_findings(design, board_path, artifacts))
                # The findings stored with the revision came in with generation_findings.
                job.findings = [row for row in job.findings if row.get("code") != PAD_SPACING_CODE]
                job.findings.extend(pad_spacing_findings(design, board_path))
                if job.failed and not any(item.get("severity") == "error" for item in job.findings):
                    job.findings.append(_finding("error", "job_failed", "Native manufacturing job failed"))
                kwargs = {"firmware": firmware}
                if first_article is not None:
                    kwargs["first_article"] = first_article
                elif decisions is not None:
                    kwargs["decisions"] = decisions
                gate = qualify(artifacts, design, revision, job.findings, **kwargs)
            for path in artifacts.iterdir():
                if path.is_symlink() or not path.is_file() or not SAFE_NAME.fullmatch(path.name) or path.stat().st_size > MAX_FILE_BYTES:
                    raise ValueError("invalid or oversized job artifact")
                shutil.copyfile(path, out / path.name)
            status = "failed" if job.failed else "partial" if job.findings else "ready"
            # Optional: advisory warnings about assembly and simulated copper change neither the status nor any file.
            advisory = assembly_findings(design, board_path, None) if kind == "checks" and job.board_filled and not job.failed else []
            if kind == "checks" and job.board_filled:
                # This one does not depend on the DRC, so it also stands beside its errors.
                advisory.extend(pad_spacing_findings(design, board_path))
            copper = board_findings(design, work / "board.kicad_pcb") if job.board_filled and not job.failed else []
            result = {"status": status, "findings": [*job.findings, *advisory, *copper]}
            if kind in {"checks", "manufacturing"} and job.board_filled and target_of(design)["profile"] == "pcbway":
                result["pad_spacing_checked"] = True
            if job.termination is not None:
                result["termination"] = job.termination
            if routed is not None:
                result["routed_paths"] = routed
            if gate:
                result["gate"] = gate
                if gate["status"] == "eligible" and not job.failed:
                    result["status"] = "ready"
            return result
    except (OSError, ValueError, TypeError) as exc:
        return {"status": "failed", "findings": [_finding("error", "job_failed", str(exc))]}
