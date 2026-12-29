"""What stands between a design and its PCBWay package, the checklist and the archive itself."""

import csv
import hashlib
import io
import json
import math
import re
import string
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from . import engineering, evidence, lab
from .qualification import design_digest
from .sim.qualification import NOMINAL, NOT_RUN
from .sim.qualification import RELEASE as RELEASE_PURPOSE

SIMULATION = "simulation.json"
CHECKLIST = "pcbway-checklist.md"
SUBMISSION = "pcbway-submission.zip"
# Design findings that the Simulation step shows, rather than the engineering checks.
SIMULATION_FINDINGS = frozenset({"release_coverage"})
ReleaseCase = tuple[str, str, frozenset[str]]
REQUIRED_EVIDENCE = {
    "pcbway-stackup": "Board stackup",
    "pcbway-assembly": "Assembly process",
    "pcbway-pinout": "Pad numbering and pin 1",
    "pcbway-footprints": "Land patterns",
    "pcbway-placement-origin": "Placement origin",
}
SIMULATED_STATUS = "simulated"
NGSPICE_ENGINE = "ngspice"
UNSUPPORTED_PROFILE = "unsupported"
GERBER_END = "M02*"
DRILL_START = "M48"
DRILL_END = "M30"
PLACEMENT_TOLERANCE_MM = 0.01
ROTATION_TOLERANCE_DEG = 0.01
BOARD_TOLERANCE_MM = 0.01
BOM_COLUMNS = ("Reference", "Value", "Footprint", "MPN")
CPL_COLUMNS = ("Ref", "PosX", "PosY", "Rot", "Side")
BOM_FIELDS = ["Designator", "Quantity", "Value", "Footprint", "MPN"]
CPL_FIELDS = ["Designator", "Mid X", "Mid Y", "Layer", "Rotation"]
GERBER_FORMAT = re.compile(r"%FSLAX\d(\d)Y\d\d\*%")
COORDINATE = re.compile(r"([XY])(-?\d+(?:\.\d+)?)")
WAITS_FOR_OWNER = "waits for the owner's sign-off"
POINT_LABELS = {
    "broken": "Did not run or is broken", "error": "Failed", "record": "Open record", "built_board": "Built board",
    "simulation": "Simulation", "firmware": "Firmware", "warning": "Warning",
}
LINKS = (
    (
        "PCBWay: files requested for assembly production",
        "https://www.pcbway.com/helpcenter/pcb_assembly_ordering/What_files_are_requested_for_assembly_production_.html",
    ),
    (
        "PCBWay: export Gerber, BOM and pick-and-place files in KiCad",
        "https://www.pcbway.com/helpcenter/generate_gerber/How_to_Export_Gerber__BOM__and_Pick_and_Place_Files_in_KiCad_9_0.html",
    ),
)
COORDINATE_NOTES = (
    "- Origin: the board's top-left corner, shared by the Gerber, drill and placement (CPL) files (design 0,0).",
    "- Units: mm. X increases to the right; Y increases upward (Y = -design y).",
    "- Rotation: degrees as KiCad's position export writes it (Rotation = -design rotation, modulo 360).",
    "- Mid X and Mid Y are KiCad footprint anchor coordinates, not necessarily component centers; off-center anchors can cause misplacement. Resolving the sourced pcbway-placement-origin decision affirms the assembler accepts these anchors, including off-center anchors, as its placement datum for every footprint.",
)
FIXED_GERBER_EXTENSIONS = {
    "F_Mask": "gts",
    "B_Mask": "gbs",
    "F_Silkscreen": "gto",
    "B_Silkscreen": "gbo",
    "F_Paste": "gtp",
    "B_Paste": "gbp",
    "Edge_Cuts": "gm1",
}


@dataclass(frozen=True)
class DesignFact:
    """A fact of the design that a file shows, so its owner may accept it. Every other reason about a file is broken."""

    code: str
    message: str
    ref: str | None = None

    def blocker(self) -> dict:
        return {"code": self.code, "message": self.message, "step": "pcbway_rules", "kind": "warning",
                **({"ref": self.ref} if self.ref else {})}


def simulation_blockers(directory: Path, design: dict, revision: str, report: dict) -> list[dict]:
    """What the fresh simulation of this run left open. A report that contradicts itself is broken."""
    def blocker(kind: str, message: str, names: Sequence[str] = ()) -> dict:
        return {"code": "simulation", "message": message, "step": "simulation", "kind": kind, "names": list(names)}

    reasons = _simulation_reasons(directory, design, revision, report)
    if design.get("simulation_spec") is None:
        kind = "error" if report["runs"] else "simulation"
        entries = [blocker(kind, message) for message in report["blockers"]]
        if entries and _nonempty_text(revision):  # The reasons only repeat that this report has blockers.
            return entries
    elif not isinstance(report.get("open"), list):
        entries, reasons = [], [*reasons, "simulation: the report does not say what is open"]
    else:
        entries = [blocker("error" if entry["failed"] else "simulation", entry["message"], entry["names"])
                   for entry in report["open"]]
        result = simulation_result(report)
        if not entries and (report.get("passed") is not True or not 0 < result["cases"] == result["passed"]):
            reasons = [*reasons, "simulation: not passed, but the report does not say why"]
    return [*entries, *(blocker("broken", reason) for reason in reasons)]


def finding_step(finding: dict) -> str:
    """The sign-off step that shows a design finding."""
    return "simulation" if finding.get("code") in SIMULATION_FINDINGS else "checks"


def simulation_result(report: dict) -> dict:
    """How many of the declared cases passed."""
    cases = report["inventory"] if "inventory" in report else report["runs"]
    return {"passed": sum(run.get("passed") is True for run in report["runs"]), "cases": len(cases)}


def firmware_blockers(design: dict, revision: str, firmware: dict | None) -> list[dict]:
    """Every firmware test that did not pass. Results that this run cannot rely on are broken."""
    from .firmware.inventory import chips_to_qualify
    from .firmware.qualification import digest

    def blocker(kind: str, message: str, **details) -> dict:
        return {"code": "firmware", "message": message, "step": "firmware", "kind": kind, **details}

    is_needed = bool(chips_to_qualify(design))
    if firmware is None and not is_needed:
        return []
    if (not isinstance(firmware, dict) or firmware.get("revision") != revision
            or firmware.get("design_sha256") != digest(design)
            or not isinstance(firmware.get("evaluation"), dict)):
        return [blocker("broken", "The firmware results do not belong to this revision. Run the package again.")]
    evaluation = firmware["evaluation"]
    rows = evaluation.get("rows")
    unusable = [blocker("broken", "The firmware results are incomplete. Run the package again.")]
    if (not re.fullmatch(r"[0-9a-f]{64}", str(evaluation.get("fingerprint", ""))) or not isinstance(rows, list)
            or (is_needed and not rows) or any(not isinstance(row, dict) for row in rows)):
        return unusable
    entries = [blocker("error" if row.get("status") == "fail" else "firmware",
                       f'{row.get("ref")}: {row.get("scenario")}: {row.get("detail")}', ref=row.get("ref"))
               for row in rows if row.get("status") != "pass"]
    expected = "blocked" if entries else "pass" if is_needed else "not-applicable"
    if evaluation.get("status") != expected or bool(evaluation.get("blockers")) is not bool(entries):
        return [*entries, *unusable]
    return entries


def evidence_blockers(design: dict) -> list[dict]:
    """The records that every package needs and this design does not have."""
    return [{"code": "pcbway_blocked", "message": f"{item['about']}: still open ({item['id']}).",
             "step": "pcbway_rules", "kind": "record", "evidence": item["id"]}
            for item in required_evidence(design) if not item["satisfied"]]


def file_blockers(directory: Path, design: dict) -> list[dict]:
    """What is wrong with the exported files."""
    return [reason.blocker() if isinstance(reason, DesignFact)
            else {"code": "pcbway_blocked", "message": reason, "step": "pcbway_rules", "kind": "broken"}
            for reason in _artifact_reasons(directory, design)]


def _nonempty_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _nonempty_file(path: Path) -> bool:
    return path.is_file() and not path.is_symlink() and path.stat().st_size > 0


def _unique_members(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON member")
        result[key] = value
    return result


def _read_json(path: Path, *, reject_duplicates: bool = False) -> dict | None:
    if not _nonempty_file(path):
        return None
    try:
        data = json.loads(path.read_text(), object_pairs_hook=_unique_members if reject_duplicates else None)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _read_text(path: Path) -> str | None:
    if not _nonempty_file(path):
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def _read_bytes(path: Path) -> bytes:
    return path.read_bytes() if _nonempty_file(path) else b""


def _read_csv(path: Path, columns: tuple[str, ...]) -> list[dict] | None:
    if not _nonempty_file(path):
        return None
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            if not set(columns) <= set(reader.fieldnames or []):
                return None
            return list(reader)
    except (OSError, ValueError, csv.Error):
        return None


def _cell(row: dict, column: str) -> str:
    value = str(row.get(column) or "").strip()
    if len(value) > 1 and value[0] == "'" and value[1] in "=+-@\t\r\n":
        return value[1:]
    return value


def _gerber_names(layers: int) -> list[str]:
    copper = {
        "F_Cu": "gtl",
        "B_Cu": "gbl",
        **{f"In{i}_Cu": f"g{i}" for i in range(1, layers - 1)},
    }
    return [
        f"board-{layer}.{extension}"
        for layer, extension in {**copper, **FIXED_GERBER_EXTENSIONS}.items()
    ]


def _drill_names(directory: Path) -> list[str]:
    if (directory / "board.drl").is_file():
        return ["board.drl"]
    return ["board-PTH.drl", "board-NPTH.drl"]


def _angle_delta(first: float, second: float) -> float:
    difference = (first - second) % 360
    return min(difference, 360 - difference)


def _axis_values(text: str, scale: float) -> dict[str, list[float]]:
    """Collect every X and Y coordinate on coordinate lines, ignoring headers and format lines."""
    values: dict[str, list[float]] = {"X": [], "Y": []}
    for line in text.splitlines():
        if line.startswith(("X", "Y")):
            for axis, digits in COORDINATE.findall(line):
                values[axis].append(float(digits) / scale)
    return values


def _resolved_evidence(design: dict) -> set[str]:
    resolved = engineering.accepted_records(design)
    if "pcbway-placement-origin" in resolved and not any(
        entry.get("id") == "pcbway-placement-origin" and entry.get("status") == "resolved"
        and _nonempty_text(entry.get("source")) and entry.get("category") == "decision"
        and _nonempty_text(entry.get("text")) for entry in design.get("evidence", [])
    ):
        resolved.discard("pcbway-placement-origin")
    return resolved


def _simulation_reasons(
    directory: Path, design: dict, revision: str, trusted: dict | None = None
) -> list[str]:
    if not _nonempty_text(revision):
        return ["revision: missing"]
    general = design.get("simulation_spec") is not None
    if trusted is not None:
        if _read_json(directory / SIMULATION, reject_duplicates=True) != trusted:
            return ["simulation: archived report does not match the fresh qualification run"]
        result = trusted
    elif general:
        # Orphan reports cannot qualify a general design; only this attempt's run can.
        return ["simulation: fresh qualification report required"]
    else:
        result = _read_json(directory / SIMULATION, reject_duplicates=True)
    if result is None:
        return ["simulation: simulation.json missing or unreadable"]
    if general:
        return _release_reasons(design, result)
    reasons = []
    if result.get("revision") != revision:
        reasons.append("simulation: revision does not match the current revision")
    if result.get("design_sha256") != design_digest(design):
        reasons.append("simulation: design digest does not match the current design")
    if result.get("passed") is not True:
        reasons.append("simulation: not passed")
    profile = result.get("profile")
    if not _nonempty_text(profile) or profile == UNSUPPORTED_PROFILE:
        reasons.append("simulation: profile missing or unsupported")
    try:
        design_model = lab.model_for(design)
    except (KeyError, TypeError, ValueError):
        design_model = None
    if design_model is not None and design_model.export is not None:
        reasons.extend(design_model.export.design_reasons(design, profile))
    if not isinstance(result.get("blockers"), list) or result["blockers"]:
        reasons.append("simulation: blockers present")
    capture_sha256 = None
    model = lab.model_named(profile) if isinstance(profile, str) else None
    if model is not None and model.capture_sha256 is not None:
        try:
            capture_sha256 = model.capture_sha256()
        except Exception:  # noqa: BLE001 - unreadable capture must block export
            reasons.append("simulation: pinned capture unreadable")
    runs = result.get("runs")
    if model is not None and model.export is not None:
        reasons.extend(model.export.run_reasons(runs))
    if not isinstance(runs, list) or not runs:
        reasons.append("simulation: no runs")
    else:
        for index, run in enumerate(runs, start=1):
            reasons.extend(f"simulation: run {index} {problem}" for problem in _run_problems(run))
            if capture_sha256 is not None and isinstance(run, dict):
                if "stimulus" not in run:
                    reasons.append(f"simulation: run {index} is stale: no stimulus recorded; rerun qualification")
                    continue
                stimulus = run["stimulus"]
                canonical = {"kind": "capture", "method": "calculation", "sha256": capture_sha256}
                try:
                    accepted = type(stimulus) is dict and stimulus == canonical and evidence.evaluate_stimulus(
                        "export-stimulus",
                        [{"method": stimulus["method"], "sha256": stimulus["sha256"], "interventions": []}],
                        capture_sha256=capture_sha256,
                    ).passed
                except Exception:  # noqa: BLE001 - gate errors must block export
                    accepted = False
                if not accepted:
                    reasons.append(f"simulation: run {index} was not driven by the pinned calculation")
    return reasons


def _release_cases(design: dict) -> list[ReleaseCase] | None:
    """Every release case in the order its run takes, with the checks its bench reports. Only release benches count."""
    spec = design.get("simulation_spec")
    benches = spec.get("testbenches") if isinstance(spec, dict) else None
    if not isinstance(benches, list):
        return None
    try:
        return [(bench["id"], corner, frozenset(assertion["id"] for assertion in bench.get("assertions", [])))
                for bench in benches
                for corner in [corner["id"] for corner in bench.get("corners") or []] or [NOMINAL]]
    except (KeyError, TypeError):
        return None


def _release_reasons(design: dict, report: dict) -> list[str]:
    """Whether the report holds exactly the release cases of this design, each as a release run. No other run counts."""
    cases = _release_cases(design)
    if cases is None:
        return ["simulation: the release benches of this design can't be read"]
    reasons = []
    if report.get("inventory") != [{"bench": bench, "corner": corner} for bench, corner, _ in cases]:
        reasons.append("simulation: the declared cases are not the release cases of this design")
    runs = report.get("runs")
    if not isinstance(runs, list):
        return [*reasons, "simulation: runs are malformed"]
    for index, run in enumerate(runs, start=1):
        case = cases[index - 1] if index <= len(cases) else None
        reasons.extend(f"simulation: run {index} {problem}" for problem in _release_run_problems(run, case))
    return [*reasons, *_unaccounted_cases(cases[len(runs):], report.get("open"))]


def _unaccounted_cases(missing: list[ReleaseCase], open_entries: object) -> list[str]:
    """Each release case without a run must be listed as not run; no other open point stands in for it."""
    listed = [entry for entry in open_entries if isinstance(entry, dict)] if isinstance(open_entries, list) else []
    reasons = []
    for bench, corner, _ in missing:
        name = f"{bench}/{corner}"
        if not any(isinstance(entry.get("message"), str) and NOT_RUN in entry["message"]
                   and isinstance(entry.get("names"), list) and name in entry["names"] for entry in listed):
            reasons.append(f"simulation: case {name} is missing from the runs and is not listed as not run")
    return reasons


def _release_run_problems(run: object, case: ReleaseCase | None) -> list[str]:
    """What stops one run from being release evidence for the case at its position."""
    if not isinstance(run, dict):
        return ["is malformed"]
    if run.get("purpose") == "diagnostic" or run.get("diagnostic_suite_digest"):
        return ["is a diagnostic run, which is never release evidence"]
    if run.get("purpose") != RELEASE_PURPOSE:
        return ["is not stamped as a release run"]
    if case is None:
        return ["is not a release case"]
    bench, corner, assertions = case
    settings = run.get("settings")
    if not isinstance(settings, dict) or (settings.get("bench"), settings.get("corner")) != (bench, corner):
        return [f"is not the release case {bench}/{corner}"]
    return _verdict_problems(run, bench, assertions)


def _verdict_problems(run: dict, bench: str, assertions: frozenset[str]) -> list[str]:
    """Whether the status, the pass flag and the checks of one run agree with the checks that its bench declares."""
    status = run.get("status")
    if not isinstance(status, str) or not status:
        return ["has no valid status"]
    raw_checks = run.get("checks") if isinstance(run.get("checks"), list) else []
    checks = [check for check in raw_checks if isinstance(check, dict) and isinstance(check.get("name"), str)]
    names = [check["name"] for check in checks]
    problems = []
    if undeclared := sorted(set(names) - assertions):
        problems.append(f"reports checks that bench {bench} does not declare: {', '.join(undeclared)}")
    if status == SIMULATED_STATUS:
        if missing := sorted(assertions - set(names)):
            problems.append(f"does not report the checks of {bench}: {', '.join(missing)}")
        if repeated := sorted({name for name in names if names.count(name) > 1}):
            problems.append(f"reports the checks twice: {', '.join(repeated)}")
    # Mirrors how the simulation sets the pass flag: honest failures stay signable, only a contradicting flag is broken.
    supported = status == SIMULATED_STATUS and bool(checks) and all(check.get("status") == "pass" for check in checks)
    if run.get("passed") is not supported:
        problems.append("is marked passed, but its status and checks do not support that" if run.get("passed") is True
                        else "is not marked passed, but its status and checks support it")
    return problems


def _run_problems(run: object) -> list[str]:
    if not isinstance(run, dict):
        return ["is malformed"]
    problems = []
    if run.get("passed") is not True:
        problems.append("did not pass")
    if run.get("status") != SIMULATED_STATUS:
        problems.append(f"is stale or incomplete (status is not {SIMULATED_STATUS})")
    if run.get("engine") != NGSPICE_ENGINE:
        problems.append("is not from the ngspice solver")
    if not isinstance(run.get("settings"), dict):
        problems.append("has malformed settings")
    if run.get("blockers") != []:
        problems.append("has blockers")
    checks = run.get("checks")
    if not isinstance(checks, list) or not checks:
        problems.append("has no checks")
    elif any(
        not isinstance(check, dict) or check.get("status") != "pass" for check in checks
    ):
        problems.append("has failed or unknown checks")
    return problems


def required_evidence(design: dict) -> list[dict]:
    """Describe the package's required records and whether each is satisfied."""
    resolved = _resolved_evidence(design)
    return [{"id": identifier, "about": about,
             "categories": ["decision"] if identifier == "pcbway-placement-origin" else None,
             "satisfied": identifier in resolved} for identifier, about in REQUIRED_EVIDENCE.items()]


def unsettled_findings(findings: list[dict], design: dict) -> list[dict]:
    """The findings that no accepted record settles."""
    resolved = _resolved_evidence(design)
    return [finding for finding in findings if not engineering.accepts(finding, resolved)]


def _artifact_reasons(directory: Path, design: dict) -> list[str | DesignFact]:
    layers = design.get("layers")
    if layers not in (2, 4):
        return ["design: layers must be 2 or 4"]
    reasons = []
    for name in _gerber_names(layers):
        reasons.extend(_gerber_reasons(directory, name, layers))
    reasons.extend(_drill_reasons(directory, design))
    reasons.extend(_outline_reasons(directory, design))
    if not _valid_assembly_pdf(directory / "assembly.pdf"):
        reasons.append("assembly: assembly.pdf missing or not a PDF")
    reasons.extend(_bom_reasons(directory, design))
    reasons.extend(_placement_reasons(directory, design))
    return reasons


def _valid_assembly_pdf(path: Path) -> bool:
    data = _read_bytes(path)
    if not data.startswith(b"%PDF-"):
        return False
    try:
        return len(PdfReader(io.BytesIO(data), strict=True).pages) > 0
    except (
        PdfReadError,
        ValueError,
        OSError,
        IndexError,
        KeyError,
        TypeError,
        RecursionError,
    ):
        return False


def _gerber_reasons(directory: Path, name: str, layers: int) -> list[str | DesignFact]:
    reasons = _end_marker_reasons(directory, name, GERBER_END)
    text = _read_text(directory / name)
    if text is None:
        return reasons
    layer = name.removeprefix("board-").split(".")[0]
    roles = {
        "F_Cu": "Copper,L1,Top",
        "B_Cu": f"Copper,L{layers},Bot",
        **{f"In{i}_Cu": f"Copper,L{i + 1},Inr" for i in range(1, layers - 1)},
        "F_Mask": "Soldermask,Top",
        "B_Mask": "Soldermask,Bot",
        "F_Silkscreen": "Legend,Top",
        "B_Silkscreen": "Legend,Bot",
        "F_Paste": "Paste,Top",
        "B_Paste": "Paste,Bot",
        "Edge_Cuts": "Profile,NP",
    }
    if re.findall(r"%TF\.FileFunction,([^*]+)\*%", text) != [roles[layer]]:
        reasons.append(f"file: {name} has missing or incorrect layer function")
    if not GERBER_FORMAT.search(text) or "%MOMM*%" not in text:
        reasons.append(f"file: {name} missing coordinate format or millimeter units")
    macros = set(re.findall(r"%AM([A-Za-z][A-Za-z0-9_]*)\*", text))
    apertures = set()
    for number, shape, parameters in re.findall(
        r"%ADD(\d+)([A-Za-z][A-Za-z0-9_]*),(-?\d+(?:\.\d+)?(?:X-?\d+(?:\.\d+)?)*)\*%",
        text,
    ):
        dimensions = [float(value) for value in parameters.split("X")]
        if shape in ("C", "R", "O", "P"):
            count = {"C": 1, "R": 2, "O": 2, "P": 2}[shape]
            if len(dimensions) >= count and all(
                value > 0 for value in dimensions[:count]
            ):
                apertures.add(number)
        elif shape in macros:
            apertures.add(number)
    selected = None
    artwork = False
    invalid_aperture = False
    for line in text.splitlines():
        selection = re.fullmatch(r"D(\d+)\*", line.strip())
        if selection and int(selection.group(1)) >= 10:
            selected = selection.group(1)
        if re.search(r"[XY]-?\d+(?:[XY]-?\d+)*D0[13]\*", line):
            artwork = True
            if selected not in apertures:
                invalid_aperture = True
    if invalid_aperture or (artwork and not apertures):
        reasons.append(f"file: {name} artwork uses an undefined aperture")
    if not artwork and layer.endswith("_Cu"):
        reasons.append(DesignFact("empty_copper_layer", f"Copper layer {layer.replace('_', '.')} is empty."))
    elif not artwork and layer == "Edge_Cuts":
        reasons.append(f"file: {name} has no artwork")
    return reasons


def _end_marker_reasons(directory: Path, name: str, marker: str) -> list[str]:
    text = _read_text(directory / name)
    if text is None:
        return [f"file: {name} missing or empty"]
    lines = text.strip().splitlines()
    if not lines or lines[-1].strip() != marker:
        return [f"file: {name} does not end with {marker}"]
    return []


def _drill_reasons(directory: Path, design: dict) -> list[str | DesignFact]:
    names = _drill_names(directory)
    reasons = []
    for name in names:
        reasons.extend(_end_marker_reasons(directory, name, DRILL_END))
        lines = (_read_text(directory / name) or "").split()
        if lines and lines[0] != DRILL_START:
            reasons.append(f"file: {name} does not start with {DRILL_START}")
    if (
        names == ["board.drl"]
        and not reasons
        and "Plated" not in _read_text(directory / "board.drl")
    ):
        reasons.append(DesignFact("no_plated_holes", "The board has no plated holes."))
    for name in names:
        text = _read_text(directory / name)
        if text is None:
            continue
        values = _axis_values(text, scale=1.0)
        if not _within_board(values, design):
            reasons.append(DesignFact("holes_off_board", f"Some holes are outside the board ({name})."))
    return reasons


def _outline_reasons(directory: Path, design: dict) -> list[str]:
    text = _read_text(directory / "board-Edge_Cuts.gm1")
    match = GERBER_FORMAT.search(text or "")
    if text is None or match is None:
        return ["outline: board-Edge_Cuts.gm1 missing or has no coordinate format"]
    values = _axis_values(text, scale=10 ** int(match.group(1)))
    if not values["X"] or not values["Y"]:
        return ["outline: board-Edge_Cuts.gm1 has no coordinates"]
    expected = (
        math.isclose(min(values["X"]), 0, abs_tol=BOARD_TOLERANCE_MM)
        and math.isclose(max(values["X"]), design["width"], abs_tol=BOARD_TOLERANCE_MM)
        and math.isclose(
            min(values["Y"]), -design["height"], abs_tol=BOARD_TOLERANCE_MM
        )
        and math.isclose(max(values["Y"]), 0, abs_tol=BOARD_TOLERANCE_MM)
    )
    if not expected:
        return [
            "outline: Edge_Cuts does not span 0..width and -height..0 from the top-left origin"
        ]
    return []


def _within_board(values: dict[str, list[float]], design: dict) -> bool:
    if not values["X"] or not values["Y"]:
        return True
    return (
        min(values["X"]) >= -BOARD_TOLERANCE_MM
        and max(values["X"]) <= design["width"] + BOARD_TOLERANCE_MM
        and min(values["Y"]) >= -design["height"] - BOARD_TOLERANCE_MM
        and max(values["Y"]) <= BOARD_TOLERANCE_MM
    )


def _bom_reasons(directory: Path, design: dict) -> list[str | DesignFact]:
    rows = _read_csv(directory / "bom.csv", BOM_COLUMNS)
    if rows is None:
        return ["bom: bom.csv missing or invalid"]
    by_ref: dict[str, dict] = {}
    reasons = []
    for row in rows:
        reference = _cell(row, "Reference")
        if reference in by_ref:
            reasons.append(f"bom: duplicate reference {reference}")
        by_ref[reference] = row
    design_refs = {component["ref"] for component in design["components"]}
    reasons.extend(
        f"bom: unexpected reference {ref}" for ref in sorted(set(by_ref) - design_refs)
    )
    for component in design["components"]:
        ref = component["ref"]
        row = by_ref.get(ref)
        if row is None:
            reasons.append(f"bom: {ref} missing")
            continue
        if not component.get("mpn"):
            reasons.append(DesignFact("missing_mpn", f"{ref} has no manufacturer part number.", ref))
        for column, key in (
            ("Value", "value"),
            ("Footprint", "footprint"),
            ("MPN", "mpn"),
        ):
            if _cell(row, column) != (component.get(key) or ""):
                reasons.append(f"bom: {ref} {column} differs from design")
    return reasons


def _placement_reasons(directory: Path, design: dict) -> list[str | DesignFact]:
    rows = _read_csv(directory / "position.csv", CPL_COLUMNS)
    if rows is None:
        return ["placement: position.csv missing or invalid"]
    by_ref: dict[str, dict] = {}
    reasons = []
    for row in rows:
        reference = _cell(row, "Ref")
        if reference in by_ref:
            reasons.append(f"placement: duplicate reference {reference}")
        by_ref[reference] = row
    design_refs = {component["ref"] for component in design["components"]}
    reasons.extend(
        DesignFact("not_in_placement_file",
                   f"{ref} is not in KiCad's placement file, so the assembler will not place it.", ref)
        for ref in sorted(design_refs - set(by_ref))
    )
    reasons.extend(
        f"placement: unexpected reference {ref}"
        for ref in sorted(set(by_ref) - design_refs)
    )
    for component in design["components"]:
        reasons.extend(
            _component_placement_reasons(
                component, by_ref.get(component["ref"]), design
            )
        )
    return reasons


def _component_placement_reasons(
    component: dict, row: dict | None, design: dict
) -> list[str | DesignFact]:
    ref, x, y = component["ref"], component["x"], component["y"]
    reasons = []
    if not (0 <= x <= design["width"] and 0 <= y <= design["height"]):
        reasons.append(DesignFact("part_off_board", f"{ref} is outside the board.", ref))
    if row is None:
        return reasons
    try:
        pos_x, pos_y, rotation = (
            float(_cell(row, column)) for column in ("PosX", "PosY", "Rot")
        )
    except ValueError:
        return [*reasons, f"placement: {ref} has invalid coordinates"]
    if not all(math.isfinite(value) for value in (pos_x, pos_y, rotation)):
        return [*reasons, f"placement: {ref} has non-finite coordinates"]
    if (
        abs(pos_x - x) > PLACEMENT_TOLERANCE_MM
        or abs(pos_y + y) > PLACEMENT_TOLERANCE_MM
    ):
        reasons.append(
            f"placement: {ref} XY differs from design (expected X={x}, Y={-y})"
        )
    if _angle_delta(rotation, -component["rotation"]) > ROTATION_TOLERANCE_DEG:
        reasons.append(f"placement: {ref} rotation differs from design")
    if _cell(row, "Side").lower() != "top":
        reasons.append(f"placement: {ref} must be on the top side")
    return reasons


def _bom_rows(design: dict) -> list[dict]:
    groups: dict[tuple[str, str, str], list[str]] = {}
    for component in design["components"]:
        key = (component["value"], component["footprint"], component.get("mpn") or "")
        groups.setdefault(key, []).append(component["ref"])
    return [
        {
            "Designator": ", ".join(sorted(refs)),
            "Quantity": len(refs),
            "Value": value,
            "Footprint": footprint,
            "MPN": mpn,
        }
        for (value, footprint, mpn), refs in groups.items()
    ]


def _cpl_rows(directory: Path, design: dict) -> list[dict]:
    """Native KiCad placement coordinates: X=x, Y=-y, the same frame as the Gerber and drill files.

    KiCad leaves out what nobody places, such as mounting holes."""
    placed = {_cell(row, "Ref") for row in _read_csv(directory / "position.csv", CPL_COLUMNS) or []}
    return [
        {
            "Designator": component["ref"],
            "Mid X": f"{component['x']:.3f}",
            "Mid Y": f"{-component['y'] + 0.0:.3f}",
            "Layer": "Top",
            "Rotation": f"{(-component['rotation']) % 360:g}",
        }
        for component in design["components"] if component["ref"] in placed
    ]


def _csv_bytes(fieldnames: list[str], rows: list[dict]) -> bytes:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode()


def checklist(design: dict, revision: str, points: list[dict], simulation: dict) -> str:
    """The text that goes with the files. Whoever reads it later must see what the owner accepted."""
    from .firmware.inventory import accepted_chips, non_programmable

    declarations = [
        f'- {_markdown_text(part["ref"])}: design states {_markdown_text(part["mpn"])} is non-programmable: '
        f'{_markdown_text(part["reason"])}. Source: {_markdown_text(part["source"])} (not checked by Trace).'
        for part in non_programmable(design)
    ]
    accepted = accepted_chips(design)
    catalog_lines = []
    if accepted:
        catalog_lines = ["## Chips accepted from KiCad's library", ""]
        for part in accepted:
            version = f' {_markdown_text(part["version"])}' if part["version"] else ""
            catalog_lines.append(
                f'- {_markdown_text(part["ref"])}: KiCad{version} files {_markdown_text(part["mpn"])} '
                f'under {_markdown_text(part["category"])} (entry {_markdown_text(part["entry"])}). '
                f'Accepted without a statement. Source: {_markdown_text(part["source"])} (not checked by Trace).'
            )
        catalog_lines.append("")
    can_be_signed = all(point["signable"] for point in points)
    lines = [
        "# PCBWay readiness checklist",
        "",
        f"- Revision: `{revision or 'missing'}`",
        f"- Design digest: `{design_digest(design)}`",
        f"- Status when this list was made: **{WAITS_FOR_OWNER if can_be_signed else 'blocked'}**",
        f"- Submission archive: `{SUBMISSION}`. It can be downloaded only after the project owner's sign-off."
        if can_be_signed
        else "- Submission archive: not created",
        "",
        "Trace places no order.",
        "",
        *_first_article_lines(points),
        "## Open points",
        "",
        *([_point_line(point) for point in points] or ["- None."]),
        "",
        "## Simulation",
        "",
        f"- {simulation['passed']} of {simulation['cases']} declared cases passed.",
        "",
        "## Settled records",
        "",
        *(_settled_lines(design, points) or ["- None."]),
        "",
        "## Non-programmable declarations",
        "",
        *(declarations or ["- None."]),
        "",
        *catalog_lines,
        "## Coordinates",
        "",
        "Gerber, drill and placement (CPL) files share one frame.",
        "",
        *COORDINATE_NOTES,
        "",
        "## Service choices",
        "",
        "- Fabrication only: Gerber and drill files.",
        "- Fabrication and assembly: adds BOM, placement (CPL) and assembly PDF.",
        "- Choose the service on PCBWay yourself; Trace does not order.",
        "",
        "## Links",
        "",
        *[f"- [{label}]({url})" for label, url in LINKS],
        "",
    ]
    return "\n".join(lines)


def _first_article_lines(points: list[dict]) -> list[str]:
    built_board = [point for point in points if point["kind"] == "built_board"]
    if not built_board:
        return []
    return ["## First article", "",
            "This package is for a small prototype run. Measure these on the first board before you order more.", "",
            *(_point_line(point) for point in built_board), ""]


def _point_line(point: dict) -> str:
    if "record" not in point:
        names = f" ({_markdown_text(', '.join(map(str, point['names'])))})" if point["names"] else ""
        times = f" ({point['count']} times)" if point["count"] > 1 else ""
        return f"- {POINT_LABELS[point['kind']]}: {_markdown_text(point['message'])}{names}{times}"
    lines = [f"- {POINT_LABELS[point['kind']]}: {_markdown_text(point['title'])} ({_markdown_text(point['record'])})"]
    lines.extend(f"  - {label}: {_markdown_text(text)}" for label, text in (
        ("Who", point["responsible"]), ("What", point["action"]),
        ("Risk", point["risk"] or "not written down"), ("Limit", point["limit"]),
        *(("Finding", message) for message in point["findings"]),
    ) if text)
    return "\n".join(lines)


def _settled_lines(design: dict, points: list[dict]) -> list[str]:
    still_open = {point.get("record") for point in points}
    return [f"- {_markdown_text(entry['id'])}: {_markdown_text(entry.get('source') or '')}"
            for entry in design.get("evidence", [])
            if entry.get("status") == "resolved" and entry["id"] not in still_open]


def _markdown_text(text: str) -> str:
    """The text as one line without any Markdown of its own."""
    return "".join(f"&#{ord(char)};" if char in string.punctuation else char for char in " ".join(text.split()))


def write_submission(directory: Path, design: dict) -> None:
    sources = [
        *_gerber_names(design["layers"]),
        *_drill_names(directory),
        "assembly.pdf",
    ]
    files = {name: (directory / name).read_bytes() for name in sources}
    files["pcbway-bom.csv"] = _csv_bytes(BOM_FIELDS, _bom_rows(design))
    files["pcbway-cpl.csv"] = _csv_bytes(CPL_FIELDS, _cpl_rows(directory, design))
    files[CHECKLIST] = (directory / CHECKLIST).read_bytes()
    firmware = directory / "firmware-qualification.json"
    if firmware.is_file():
        files[firmware.name] = firmware.read_bytes()
    files["SHA256SUMS.txt"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in files.items()
    ).encode()
    with zipfile.ZipFile(directory / SUBMISSION, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
