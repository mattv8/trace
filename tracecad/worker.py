"""Bounded KiCad CLI jobs operating on isolated copies of revision files."""

import csv
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

from .kicad_libraries import prepare_libraries
from .manufacturing import qualify

TIMEOUT_SECONDS = 45
MAX_FILE_BYTES = 100 * 1024 * 1024
MAX_REPORT_BYTES = 10 * 1024 * 1024
MAX_FILES = 100
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
SVG_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
SVG_TOKEN = re.compile(rf"[MLZ]|{SVG_NUMBER}")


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


class _Job:
    def __init__(self, cli: str, work: Path, artifacts: Path):
        self.cli = cli
        self.work = work
        self.artifacts = artifacts
        self.findings: list[dict] = []
        self.failed = False

    def command(self, args: list[str], label: str) -> bool:
        output = bytearray()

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
            reader = threading.Thread(target=drain, args=(process.stdout,), daemon=True)
            reader.start()
            try:
                returncode = process.wait(timeout=TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise
            finally:
                reader.join(timeout=1)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.findings.append(_finding("error", "kicad_command_failed", f"{label}: {type(exc).__name__}"))
            self.failed = True
            return False
        if returncode != 0:
            detail = bytes(output).decode("utf-8", errors="replace").strip()
            self.findings.append(_finding("error", "kicad_command_failed", f"{label}: KiCad exited {returncode}" + (f": {detail}" if detail else "")))
            self.failed = True
            return False
        if label == "parity.json" and b"failed to fetch schematic netlist" in bytes(output).lower():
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
        commands = [
            ("erc.json", ["sch", "erc", "--format", "json", "board.kicad_sch"]),
            ("parity.json", ["pcb", "drc", "--format", "json", "--schematic-parity", "board.kicad_pcb"]),
        ]
        for name, args in commands:
            self.export(args, name)
            path = self.artifacts / name
            if not path.is_file():
                continue
            try:
                if path.stat().st_size > MAX_REPORT_BYTES:
                    raise ValueError("report too large")
                report = json.loads(path.read_text())
                if not isinstance(report, dict):
                    raise ValueError("report must be an object")  # noqa: TRY004 - malformed JSON report
                self._report_findings(report, name)
                if name == "parity.json":
                    # Parity adds schematic checks to the full DRC. A second run can
                    # choose different endpoints for the same disconnected islands.
                    shutil.copyfile(path, self.artifacts / "drc.json")
            except (ValueError, OSError) as exc:
                self.findings.append(_finding("error", "invalid_report", f"{name}: {exc}"))
                self.failed = True

    def _report_findings(self, report: dict, name: str) -> None:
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
                            self.findings.append(_finding(severity, str(item.get("type", "kicad_violation")), _violation_message(item)))
                            if severity == "error":
                                self.failed = True
                    else:
                        visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)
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
        visit(report)

    def preview(self, layers: int) -> None:
        files = self.export_dir(["sch", "export", "svg", "--exclude-drawing-sheet", "--no-background-color", "board.kicad_sch"], "schematic-svg", ".svg")
        if len(files) == 1:
            try:
                _crop_schematic(files[0])
                shutil.copyfile(files[0], self.artifacts / "schematic.svg")
            except (ET.ParseError, ValueError) as exc:
                self.findings.append(_finding("error", "invalid_output", f"schematic.svg: {exc}"))
                self.failed = True
        elif files:
            self.findings.append(_finding("error", "multiple_sheets", "Schematic preview requires a single sheet"))
            self.failed = True
        self.export(["pcb", "export", "svg", "--layers", "F.Cu,F.Paste,F.Mask,F.Silkscreen,Edge.Cuts", "--page-size-mode", "2", "--mode-single", "board.kicad_pcb"], "pcb.svg")
        for layer in ["F.Cu", "B.Cu", *(f"In{i}.Cu" for i in range(1, layers - 1)), "F.Silkscreen", "B.Silkscreen"]:
            self.export(["pcb", "export", "svg", "--layers", f"{layer},Edge.Cuts", "--page-size-mode", "2", "--mode-single", "board.kicad_pcb"], f"pcb-{layer.replace('.', '_')}.svg")
        self.export(["pcb", "render", "--side", "top", "--width", "1024", "--height", "1024", "board.kicad_pcb"], "top.png")
        self.export(["pcb", "export", "glb", "board.kicad_pcb"], "board.glb")

    def manufacturing(self, layers: int) -> None:
        copper = ["F.Cu", *(f"In{i}.Cu" for i in range(1, layers - 1)), "B.Cu"]
        layers_arg = ",".join([*copper, "F.Mask", "B.Mask", "F.Silkscreen", "B.Silkscreen", "F.Paste", "B.Paste", "Edge.Cuts"])
        for name, args, suffix in [
            ("gerbers", ["pcb", "export", "gerbers", "--layers", layers_arg, "board.kicad_pcb"], ".gtl"),
            ("drills", ["pcb", "export", "drill", "board.kicad_pcb"], ".drl"),
        ]:
            for path in self.export_dir(args, name, suffix):
                shutil.copyfile(path, self.artifacts / path.name)
        self.export(["pcb", "export", "pos", "--format", "csv", "--units", "mm", "board.kicad_pcb"], "position.csv")
        design = json.loads((self.work / "design.json").read_text())
        shutil.copyfile(self.work / "design.json", self.artifacts / "design.json")
        with (self.artifacts / "bom.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["Reference", "Value", "Footprint", "MPN"])
            for component in design.get("components", []):
                cells = [str(component.get(key, "")) for key in ("ref", "value", "footprint", "mpn")]
                writer.writerow(["'" + cell if cell.lstrip(" ").startswith(("=", "+", "-", "@", "\t", "\r", "\n")) else cell for cell in cells])
        self.export(["pcb", "export", "pdf", "--layers", "F.Fab,B.Fab,Edge.Cuts", "--mode-single", "board.kicad_pcb"], "assembly.pdf")
        self.export(["pcb", "export", "step", "board.kicad_pcb"], "board.step")


def run_job(source: Path, out: Path, kind: str, generation_findings: list[dict] | None = None,
            *, revision: str = "") -> dict:
    """Execute an isolated, finite set of commands and return truthful status."""
    if kind not in {"checks", "preview", "manufacturing"}:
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
            for name in ("design.json", "board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
                path = source / name
                if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
                    raise ValueError(f"invalid source file: {name}")
                shutil.copyfile(path, work / name)
            design = json.loads((work / "design.json").read_text())
            layers = design.get("layers", 2)
            if not isinstance(layers, int) or isinstance(layers, bool) or layers < 2 or layers > 32 or layers % 2:
                raise ValueError("invalid copper layer count")
            prepare_libraries(work)
            job = _Job(str(Path(executable).resolve()), work, artifacts)
            job.findings.extend(generation_findings or [])
            if any(finding.get("severity") == "error" for finding in job.findings):
                job.failed = True
            job.checks()
            gate = None
            if kind == "preview":
                job.preview(layers)
            elif kind == "manufacturing":
                job.manufacturing(layers)
                gate = qualify(artifacts, design, revision, job.findings)
            for path in artifacts.iterdir():
                if path.is_symlink() or not path.is_file() or not SAFE_NAME.fullmatch(path.name) or path.stat().st_size > MAX_FILE_BYTES:
                    raise ValueError("invalid or oversized job artifact")
                shutil.copyfile(path, out / path.name)
            status = "failed" if job.failed else "partial" if job.findings else "ready"
            result = {"status": status, "findings": job.findings}
            if gate:
                result["gate"] = gate
                if gate["status"] == "eligible" and not job.failed:
                    result["status"] = "ready"
            return result
    except (OSError, ValueError, TypeError) as exc:
        return {"status": "failed", "findings": [_finding("error", "job_failed", str(exc))]}
