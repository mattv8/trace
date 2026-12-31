"""Manufacturing readiness gate and submission archive."""

import csv
import hashlib
import io
import json
import math
import re
import string
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import get_args

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from . import engineering, evidence, lab
from .engine import FabricationTarget, PcbwayChoices
from .pcbway_mask import (
    PROCESS_LABELS,
    SOURCE_URL,
    VERIFIED_ON,
    Choices,
    CopperWeight,
    MaskColor,
    Process,
    published_limits,
)
from .qualification import design_digest
from .sim.qualification import NOMINAL, NOT_RUN, PREREQUISITE_NOT_RUN
from .sim.qualification import RELEASE as RELEASE_PURPOSE
from .store import RevisionConflict

SIMULATION = "simulation.json"
CHECKLIST = "manufacturing-checklist.md"
SUBMISSION = "manufacturing-submission.zip"
# Design findings that the Simulation step shows, rather than the engineering checks.
SIMULATION_FINDINGS = frozenset({"release_coverage", "excluded_study"})
ReleaseCase = tuple[str, str, frozenset[str]]
FIRST_ARTICLE_SUBMISSION = "manufacturing-first-article.zip"
REVIEW_ARCHIVE = "manufacturing-review.zip"
STEP_ID = "manufacturing_rules"
REQUIRED_STEPS = ("checks", "simulation", "firmware", STEP_ID, "review_package", "submission_package")
FABRICATION_EVIDENCE = {
    "board-stackup": "Board stackup",
    "land-patterns": "Land patterns",
    "pinout-polarity": "Pad numbering and pin 1",
}
ASSEMBLY_EVIDENCE = {"assembly-process": "Assembly process", "placement-origin": "Placement origin"}
ALL_REQUIRED_EVIDENCE = {**FABRICATION_EVIDENCE, **ASSEMBLY_EVIDENCE}
PROJECT_FOOTPRINT = "Project:"


@dataclass(frozen=True)
class ProfileSpec:
    label: str
    scopes: tuple[str, ...]
    min_board_mm: float
    min_assembly_board_mm: float
    min_drill_mm: float
    bom_fields: tuple[str, ...]
    links: tuple[tuple[str, str], ...]


PROFILES = {
    "generic": ProfileSpec("Generic", ("assembly", "bare_board"), 5.0, 5.0, 0.20,
                           ("Designator", "Quantity", "Value", "Footprint", "MPN"), ()),
    "jlcpcb": ProfileSpec("JLCPCB", ("assembly", "bare_board"), 5.0, 10.0, 0.20,
                          ("Comment", "Designator", "Footprint", "MPN"),
                          (("JLCPCB: PCB & PCBA capabilities", "https://jlcpcb.com/capabilities/pcb-capabilities"),)),
    "pcbway": ProfileSpec("PCBWay", ("assembly", "bare_board"), 5.0, 10.0, 0.15,
                          ("Designator", "Quantity", "Value", "Footprint", "MPN"),
                          (("PCBWay: PCB capabilities", "https://www.pcbway.com/capabilities.html"),
                           ("PCBWay: assembly file requirements",
                            "https://www.pcbway.com/helpcenter/pcb_assembly_ordering/What_files_are_requested_for_assembly_production_.html"))),
    "oshpark": ProfileSpec("OSH Park", ("bare_board",), 6.35, 6.35, 0.254, (),
                           (("OSH Park: 2 and 4 layer design rules", "https://docs.oshpark.com/services/"),)),
}


def target_of(design: dict) -> dict:
    target = design.get("fabrication")
    result = {"profile": (target or {}).get("profile", "generic"),
              "scope": (target or {}).get("scope", "assembly"),
              "vendor": (target or {}).get("vendor"), "is_default": target is None}
    if (target or {}).get("pcbway"):
        result["pcbway"] = target["pcbway"]
    return result


def capabilities_summary() -> dict:
    profiles = {name: asdict(spec) for name, spec in PROFILES.items()}
    profiles["pcbway"]["pad_spacing"] = {
        "limits": [asdict(limit) for limit in published_limits(Choices())],
        "processes": list(get_args(Process)),
        "outer_copper_oz": list(get_args(CopperWeight)),
        "solder_mask_colors": list(get_args(MaskColor)),
        "source": SOURCE_URL,
        "verified_on": VERIFIED_ON,
    }
    return profiles


def excluded_components(design: dict) -> list[str]:
    if target_of(design)["scope"] == "bare_board":
        return []
    return sorted(c["ref"] for c in design.get("components", []) if c.get("assembly") == "board-only")


def waived_on_bare_board(design: dict, identifier: str) -> bool:
    """Assembly records do not gate a bare board unless an evidence rule names them."""
    if identifier not in ASSEMBLY_EVIDENCE or target_of(design)["scope"] != "bare_board":
        return False
    return identifier not in {rule["id"] for rule in engineering.evidence_rules(design)}


def save_target(store, jobs, name: str, expected: str, profile: str, scope: str, vendor: str | None = None,
                pcbway: PcbwayChoices | None = None) -> dict:
    target = FabricationTarget(profile=profile, scope=scope, pcbway=pcbway,
                               vendor=(vendor.strip() or None) if isinstance(vendor, str) else vendor)
    head = store.inspect(name)
    if head["revision"] != expected:
        raise RevisionConflict("revision conflict")
    design = dict(head["design"])
    current = target_of(design)
    saved = target.model_dump(exclude_none=True)
    if target.profile == current["profile"] == "pcbway":
        choices = {**current.get("pcbway", {}), **(pcbway.model_dump(exclude_unset=True) if pcbway else {})}
        saved = target.model_copy(update={"pcbway": PcbwayChoices(**choices).chosen()}).model_dump(exclude_none=True)
    if (target.profile, target.scope, target.vendor, saved.get("pcbway")) == (
        current["profile"], current["scope"], current["vendor"], current.get("pcbway")
    ):
        raise ValueError("Manufacturing target is unchanged")
    design["fabrication"] = saved
    return jobs.refreshed(store.save(design, expected))
WARNING_ONLY_CODE = "review_required"
SIMULATED_STATUS = "simulated"
NGSPICE_ENGINE = "ngspice"
UNSUPPORTED_PROFILE = "unsupported"
GERBER_END = "M02*"
DRILL_END = "M30"
PLACEMENT_TOLERANCE_MM = 0.01
ROTATION_TOLERANCE_DEG = 0.01
BOARD_TOLERANCE_MM = 0.01
BOM_COLUMNS = ("Reference", "Value", "Footprint", "MPN")
CPL_COLUMNS = ("Ref", "PosX", "PosY", "Rot", "Side")
CPL_FIELDS = ["Designator", "Mid X", "Mid Y", "Layer", "Rotation"]
GERBER_FORMAT = re.compile(r"%FSLAX\d(\d)Y\d\d\*%")
COORDINATE = re.compile(r"([XY])(-?\d+(?:\.\d+)?)")
FIRMWARE_NOTES = {
    "pass": "Passed in emulation. This is not a measurement on hardware.",
    "exception": "Passed with reviewer exceptions. The excepted coverage was not verified.",
    "fail": "These firmware qualification runs failed. Release exceptions, if any, are listed separately:",
    "skipped": "Optional: not run or not complete, so the firmware is not verified. No failed firmware runs.",
    "invalid": "Blocked: the firmware qualification is not trusted or not current.",
}
UNITS_NOTE = "- Units: mm. X increases to the right; Y increases upward (Y = -design y)."
ASSEMBLY_COORDINATE_NOTES = (
    "- Origin: the board's top-left corner, shared by the Gerber, drill and placement (CPL) files (design 0,0).",
    UNITS_NOTE,
    "- Rotation: degrees as KiCad's position export writes it (Rotation = -design rotation, modulo 360).",
    "- Mid X and Mid Y are KiCad footprint anchor coordinates, not necessarily component centers; off-center anchors can cause misplacement. Resolving the sourced placement-origin decision affirms the assembler accepts these anchors, including off-center anchors, as its placement datum for every footprint.",
)
BARE_BOARD_COORDINATE_NOTES = (
    "- Origin: the board's top-left corner, shared by the Gerber and drill files (design 0,0).",
    UNITS_NOTE,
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


def prepare(
    directory: Path, design: dict, revision: str, findings: list[dict],
    report: dict | None = None, firmware: dict | None = None,
    *, first_article: dict | None = None, exploratory: list[str] | None = None,
    approval_reasons: list[str] | None = None,
    decisions: dict | None = None,
) -> list[str]:
    """Write the checklist; return blocking reasons and archive only when eligible.

    `report` is the fresh qualification run from this manufacturing attempt. It is the
    trusted linkage: the archived simulation.json must equal it exactly.
    """
    if first_article is not None and approval_reasons is None:
        from .manufacturing import _approval_reasons
        approval_reasons = _approval_reasons(design, revision, first_article)
    if first_article is None and decisions is None:
        from .sim.qualification import release_warnings
        decisions = {"revision": revision, "items": [
            {**warning, "decision": None} for warning in release_warnings(design)
        ], "history": []}
    resolved = _resolved_evidence(design)
    reasons = [
        *_simulation_reasons(directory, design, revision, report, first_article=first_article is not None),
        *_firmware_reasons(design, revision, firmware, decisions=decisions),
        *(_evidence_reasons(design, resolved) if first_article is not None else []),
        *_finding_reasons([finding for finding in findings if not _waived_finding(design, finding)], resolved,
                          automatic=first_article is None),
        *_artifact_reasons(directory, design),
        *(approval_reasons or []),
    ]
    if first_article is None:
        from .manufacturing import decision_reasons
        reasons.extend(decision_reasons(decisions))
    checklist = _checklist(design, revision, reasons, firmware)
    if first_article is None:
        advisory = [f"{item['code']}: {item['message']}" for item in findings
                    if isinstance(item, dict) and item.get("severity") == "warning"
                    and "message" in item and "code" in item
                    and f"finding {item['code']}: {item['message']}" not in reasons]
        advisory.extend(f"{identifier}: {label} has no verified record in this design."
                        for identifier, label in (
                            FABRICATION_EVIDENCE if target_of(design)["scope"] == "bare_board" else ALL_REQUIRED_EVIDENCE
                        ).items() if identifier not in resolved)
        checklist += "\n## Advisory evidence and findings\n\n"
        checklist += "\n".join(f"- {_markdown_text(item)}" for item in advisory) or "- None."
        checklist += "\n\n## Release decisions\n\n"
        checklist += _decision_lines(decisions) + "\n"
    if first_article is not None:
        checklist = ("# First article only — not for production\n\n"
                     + checklist.replace(SUBMISSION, FIRST_ARTICLE_SUBMISSION))
        checklist += "\n## First article approval\n\n"
        for key in ("approved_by", "approved_at", "fingerprint"):
            value = first_article.get(key)
            if isinstance(value, str):
                checklist += f"- {key}: {_markdown_text(value)}\n"
        checklist += "\n## First article: deferred measurements\n\n"
        checklist += "\n".join(
            f'- {_markdown_text(item["id"])}: {_markdown_text(item["responsible"])}; '
            f'{_markdown_text(item["action"])}; limit: {_markdown_text(item["limit"])}'
            + (f'; risk: {_markdown_text(item["risk"])}' if item.get("risk") else "")
            for item in first_article.get("deferred", []) if isinstance(item, dict)
            and all(isinstance(item.get(key), str) for key in ("id", "responsible", "action", "limit"))
        ) or "- None."
        checklist += "\n\n## Exploratory simulations (not physical validation)\n\n"
        checklist += "\n".join(f"- {_markdown_text(item)}" for item in (exploratory or [])) or "- None."
        checklist += "\n"
    (directory / CHECKLIST).write_text(checklist)
    if firmware is not None:
        (directory / "firmware-qualification.json").write_text(json.dumps(firmware, indent=2) + "\n")
    else:
        (directory / "firmware-qualification.json").unlink(missing_ok=True)
    (directory / SUBMISSION).unlink(missing_ok=True)
    (directory / FIRST_ARTICLE_SUBMISSION).unlink(missing_ok=True)
    if not reasons:
        _write_submission(directory, design, first_article, exploratory, decisions)
    return reasons


def finding_step(finding: dict) -> str:
    """The sign-off step that shows a design finding."""
    return "simulation" if finding.get("code") in SIMULATION_FINDINGS else "checks"


def _firmware_summary(design: dict, revision: str, firmware: dict | None) -> dict:
    """The release summary of a firmware binding; one made for another revision or design is invalid."""
    from .firmware.qualification import digest, release_firmware_summary

    if firmware is None:
        return {"valid": True, "status": "skipped", "failed_rows": [], "reasons": []}
    is_current = (isinstance(firmware, dict) and firmware.get("revision") == revision
                  and firmware.get("design_sha256") == digest(design))
    return release_firmware_summary(firmware.get("evaluation") if is_current else None)


def _firmware_reasons(design: dict, revision: str, firmware: dict | None, *,
                      decisions: dict | None = None) -> list[str]:
    summary = _firmware_summary(design, revision, firmware)
    items = decisions.get("items") if isinstance(decisions, dict) else None
    if (summary["status"] == "fail" and isinstance(items, list)
            and any(isinstance(item, dict) and item.get("kind") == "firmware" and item.get("decision")
                    for item in items)):
        from .release_decisions import firmware_overridden
        if firmware_overridden(firmware, decisions):
            return []
    return summary["reasons"]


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


def _gerber_names(layers: int, scope: str = "assembly") -> list[str]:
    copper = {
        "F_Cu": "gtl",
        "B_Cu": "gbl",
        **{f"In{i}_Cu": f"g{i}" for i in range(1, layers - 1)},
    }
    return [
        f"board-{layer}.{extension}"
        for layer, extension in {**copper, **FIXED_GERBER_EXTENSIONS}.items()
        if scope != "bare_board" or layer not in ("F_Paste", "B_Paste")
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
    if "placement-origin" in resolved and not any(
        entry.get("id") == "placement-origin" and entry.get("status") == "resolved"
        and _nonempty_text(entry.get("source")) and entry.get("category") == "decision"
        and _nonempty_text(entry.get("text")) for entry in design.get("evidence", [])
    ):
        resolved.discard("placement-origin")
    return resolved


def _simulation_reasons(
    directory: Path, design: dict, revision: str, trusted: dict | None = None, *, first_article: bool = False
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
    runs = result.get("runs", [])
    if isinstance(runs, list) and any(
        isinstance(run, dict) and (run.get("purpose", RELEASE_PURPOSE) != RELEASE_PURPOSE
                                   or run.get("diagnostic_suite_digest") is not None)
        for run in runs
    ):
        return ["simulation: report contains a diagnostic run"]
    if general:
        if first_article:
            try:
                from .sim.qualification import first_article_reasons
                return first_article_reasons(result, design, revision)
            except Exception:  # noqa: BLE001 - policy failures must block release
                return ["simulation: first-article evaluation unavailable"]
        from .sim.qualification import reasons as general_reasons

        return [*_release_reasons(design, result), *general_reasons(result, design, revision)]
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
                for bench in benches if bench.get("purpose", RELEASE_PURPOSE) == RELEASE_PURPOSE
                for corner in [corner["id"] for corner in bench.get("corners") or []] or [NOMINAL]]
    except (KeyError, TypeError):
        return None


def _release_reasons(design: dict, report: dict) -> list[str]:
    """Whether the report holds exactly the release cases of this design, each as a release run. No other run counts."""
    cases = _release_cases(design)
    if cases is None:
        return ["simulation: the release benches of this design can't be read"]
    reasons = []
    if report.get("qualification_state") not in (None, "ran"):
        reasons.append("simulation: qualification did not run")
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
        if not any(isinstance(entry.get("message"), str)
                   and any(text in entry["message"] for text in (NOT_RUN, PREREQUISITE_NOT_RUN))
                   and isinstance(entry.get("names"), list) and name in entry["names"] for entry in listed):
            reasons.append(f"simulation: case {name} is missing from the runs and is not listed as not run")
    return reasons


def _release_run_problems(run: object, case: ReleaseCase | None) -> list[str]:
    """What stops one run from being release evidence for the case at its position."""
    if not isinstance(run, dict):
        return ["is malformed"]
    if run.get("purpose") == "diagnostic" or run.get("diagnostic_suite_digest") is not None:
        return ["is a diagnostic run, which is never release evidence"]
    if "purpose" in run and run["purpose"] != RELEASE_PURPOSE:
        return ["is not stamped as a release run"]
    if case is None:
        return ["is not a release case"]
    bench, corner, assertions = case
    settings = run.get("settings")
    if not isinstance(settings, dict) or (settings.get("bench"), settings.get("corner", NOMINAL)) != (bench, corner):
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
    if run.get("purpose") == "diagnostic" or run.get("diagnostic_suite_digest") is not None:
        problems.append("is a diagnostic run, which is never release evidence")
    elif "purpose" in run and run["purpose"] != RELEASE_PURPOSE:
        problems.append("is not stamped as a release run")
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


def _evidence_reason(identifier: str) -> str:
    return f"evidence: {identifier} must be resolved with a source"


def _evidence_reasons(design: dict, resolved: set[str]) -> list[str]:
    return [
        _evidence_reason(identifier)
        for identifier in (FABRICATION_EVIDENCE if target_of(design)["scope"] == "bare_board" else ALL_REQUIRED_EVIDENCE)
        if identifier not in resolved
    ]


def required_evidence(design: dict) -> list[dict]:
    """Describe the package's required records and whether each is satisfied."""
    resolved = _resolved_evidence(design)
    return [{"id": identifier, "about": about,
             "categories": ["decision"] if identifier == "placement-origin" else None,
             "satisfied": identifier in resolved} for identifier, about in (
                 FABRICATION_EVIDENCE if target_of(design)["scope"] == "bare_board" else ALL_REQUIRED_EVIDENCE
             ).items()]


def _waived_finding(design: dict, finding: object) -> bool:
    """Whether a finding is an open assembly record that a bare board does not need."""
    return (isinstance(finding, dict) and isinstance(finding.get("evidence"), str)
            and waived_on_bare_board(design, finding["evidence"]))


def _finding_reasons(findings: list[dict], resolved: set[str], *, automatic: bool = False) -> list[str]:
    reasons = []
    for finding in findings:
        if not isinstance(finding, dict):
            reasons.append("finding: malformed entry")
            continue
        code = str(finding.get("code", "unknown"))
        if automatic:
            if finding.get("severity") == "info":
                continue
            if finding.get("severity") == "warning" and (
                code.startswith("open_") or code in SIMULATION_FINDINGS or code in {
                    WARNING_ONLY_CODE, "generic_symbols", "unlisted_pads", "footprint_review", "pin_driver_uncertain",
                    "unverified_assumptions", "no_validation_profile", "courtyard_overhang",
                    "mask_web_narrow", engineering.PAD_SPACING_CODE, "thermal_holes_under_paste",
                    "manufacturing_blocked", "failed_measurement",
                }
            ):
                continue
            reasons.append(f"finding {code}: {finding.get('message', 'no message')}")
            continue
        if code == WARNING_ONLY_CODE and finding.get("severity") == "warning":
            continue
        if engineering.accepts(finding, resolved):
            continue
        reasons.append(f"finding {code}: {finding.get('message', 'no message')}")
    return reasons


def _board_size(design: dict) -> tuple[float, float] | None:
    width, height = design.get("width"), design.get("height")
    if (isinstance(width, (int, float)) and not isinstance(width, bool)
            and isinstance(height, (int, float)) and not isinstance(height, bool)
            and math.isfinite(width) and math.isfinite(height)):
        return float(width), float(height)
    return None


def _placed_project_footprints(design: dict) -> list[str]:
    """Names of the project footprints that placed components use; unused definitions do not count."""
    return sorted({component["footprint"].removeprefix(PROJECT_FOOTPRINT) for component in design.get("components", [])
                   if isinstance(component.get("footprint"), str)
                   and component["footprint"].startswith(PROJECT_FOOTPRINT)})


def _artifact_reasons(directory: Path, design: dict) -> list[str]:
    layers = design.get("layers")
    if layers not in (2, 4):
        return ["design: layers must be 2 or 4"]
    target = target_of(design)
    spec = PROFILES[target["profile"]]
    scope = target["scope"]
    minimum = spec.min_assembly_board_mm if scope == "assembly" else spec.min_board_mm
    reasons = []
    size = _board_size(design)
    if size is None:
        reasons.append("design: width and height are required")
    elif min(size) < minimum:
        reasons.append(f"board: minimum dimension is {minimum:g} mm")
    for path in directory.glob("*.drl"):
        text = _read_text(path) or ""
        if any(float(value) < spec.min_drill_mm for value in re.findall(r"T\d+(?:F\d+|S\d+)*C([0-9.]+)", text)):
            reasons.append(f"drill: {path.name} has a tool below {spec.min_drill_mm:g} mm")
    footprints = design.get("project_footprints") or {}
    for name in _placed_project_footprints(design):
        for pad in footprints.get(name, {}).get("pads", []):
            drill = pad.get("drill")
            if isinstance(drill, (int, float)) and drill > 0 and drill < spec.min_drill_mm:
                reasons.append(f"drill: {PROJECT_FOOTPRINT}{name} pad {pad.get('number')} below {spec.min_drill_mm:g} mm")
    for name in _gerber_names(layers, scope):
        reasons.extend(_gerber_reasons(directory, name, layers))
    reasons.extend(_drill_reasons(directory, design))
    reasons.extend(_outline_reasons(directory, design))
    if scope == "assembly":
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


def _gerber_reasons(directory: Path, name: str, layers: int) -> list[str]:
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
    if (layer.endswith("_Cu") or layer == "Edge_Cuts") and not artwork:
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


def _drill_reasons(directory: Path, design: dict) -> list[str]:
    names = _drill_names(directory)
    reasons = []
    for name in names:
        reasons.extend(_end_marker_reasons(directory, name, DRILL_END))
    if (
        names == ["board.drl"]
        and not reasons
        and "Plated" not in _read_text(directory / "board.drl")
    ):
        reasons.append("drill: board.drl has no plated hole section")
    for name in names:
        text = _read_text(directory / name)
        if text is None:
            continue
        values = _axis_values(text, scale=1.0)
        if not _within_board(values, design):
            reasons.append(f"drill: {name} has holes outside the board origin frame")
    return reasons


def _outline_reasons(directory: Path, design: dict) -> list[str]:
    text = _read_text(directory / "board-Edge_Cuts.gm1")
    match = GERBER_FORMAT.search(text or "")
    if text is None or match is None:
        return ["outline: board-Edge_Cuts.gm1 missing or has no coordinate format"]
    values = _axis_values(text, scale=10 ** int(match.group(1)))
    if not values["X"] or not values["Y"]:
        return ["outline: board-Edge_Cuts.gm1 has no coordinates"]
    size = _board_size(design)
    if size is None:
        return ["design: width and height are required"]
    width, height = size
    expected = (
        math.isclose(min(values["X"]), 0, abs_tol=BOARD_TOLERANCE_MM)
        and math.isclose(max(values["X"]), width, abs_tol=BOARD_TOLERANCE_MM)
        and math.isclose(
            min(values["Y"]), -height, abs_tol=BOARD_TOLERANCE_MM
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
    size = _board_size(design)
    if size is None:
        return False
    width, height = size
    return (
        min(values["X"]) >= -BOARD_TOLERANCE_MM
        and max(values["X"]) <= width + BOARD_TOLERANCE_MM
        and min(values["Y"]) >= -height - BOARD_TOLERANCE_MM
        and max(values["Y"]) <= BOARD_TOLERANCE_MM
    )


def _bom_reasons(directory: Path, design: dict) -> list[str]:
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
    design_refs = {component["ref"] for component in design["components"]
                   if component.get("assembly") != "board-only"}
    reasons.extend(
        f"bom: unexpected reference {ref}" for ref in sorted(set(by_ref) - design_refs)
    )
    for component in design["components"]:
        if component.get("assembly") == "board-only":
            continue
        ref = component["ref"]
        row = by_ref.get(ref)
        if row is None:
            reasons.append(f"bom: {ref} missing")
            continue
        if not component.get("mpn"):
            reasons.append(f"bom: {ref} missing MPN")
        for column, key in (
            ("Value", "value"),
            ("Footprint", "footprint"),
            ("MPN", "mpn"),
        ):
            if _cell(row, column) != (component.get(key) or ""):
                reasons.append(f"bom: {ref} {column} differs from design")
    return reasons


def _placement_reasons(directory: Path, design: dict) -> list[str]:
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
    design_refs = {component["ref"] for component in design["components"]
                   if component.get("assembly") != "board-only"}
    reasons.extend(
        f"placement: {ref} missing from position.csv"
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
) -> list[str]:
    ref, x, y = component["ref"], component["x"], component["y"]
    reasons = []
    size = _board_size(design)
    if size is None:
        reasons.append("design: width and height are required")
    elif not (0 <= x <= size[0] and 0 <= y <= size[1]):
        reasons.append(f"placement: {ref} is outside the board")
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
        if component.get("assembly") == "board-only":
            continue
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


def _cpl_rows(design: dict) -> list[dict]:
    """Native KiCad placement coordinates: X=x, Y=-y, the same frame as the Gerber and drill files."""
    return [
        {
            "Designator": component["ref"],
            "Mid X": f"{component['x']:.3f}",
            "Mid Y": f"{-component['y'] + 0.0:.3f}",
            "Layer": "Top",
            "Rotation": f"{(-component['rotation']) % 360:g}",
        }
        for component in design["components"]
        if component.get("assembly") != "board-only"
    ]


def _csv_bytes(fieldnames: list[str], rows: list[dict]) -> bytes:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode()


def _firmware_lines(summary: dict) -> list[str]:
    return [f'- {FIRMWARE_NOTES[summary["status"]]}',
            *(f'- {_markdown_text(str(row.get("ref")))}: {_markdown_text(str(row.get("scenario")))}: '
              f'{_markdown_text(str(row.get("detail", "failed")))}' for row in summary["failed_rows"])]


def _checklist(design: dict, revision: str, reasons: list[str], firmware: dict | None = None) -> str:
    from .firmware.inventory import accepted_chips, non_programmable

    eligible = not reasons
    target = target_of(design)
    spec = PROFILES[target["profile"]]
    choices = target.get("pcbway", {})
    process = PROCESS_LABELS.get(choices.get("process"), "Not decided")
    copper = f'{choices["outer_copper_oz"]} oz' if choices.get("outer_copper_oz") else "Not decided"
    color = choices.get("solder_mask_color", "").replace("_", " ").capitalize() or "Not decided"
    assembly = target["scope"] == "assembly"
    review_scope = "fabrication and assembly" if assembly else "fabrication"
    excluded_section = [
        "## Board-only features excluded from BOM and placement",
        "",
        *([f'- {_markdown_text(ref)}' for ref in excluded_components(design)] or ["- None."]),
        "",
    ] if assembly else []
    declarations = [
        f'- {part["ref"]}: design states {part["mpn"]} is non-programmable: '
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
    lines = [
        "# Manufacturing readiness checklist",
        "",
        f"- Revision: `{revision or 'missing'}`",
        f"- Profile: {spec.label}",
        *([f'- Vendor: {_markdown_text(target["vendor"])}'] if target["vendor"] else []),
        f"- Design digest: `{design_digest(design)}`",
        f"- Status: **{'eligible for submission' if eligible else 'blocked'}**",
        f"- Submission archive: `{SUBMISSION}`"
        if eligible
        else "- Submission archive: not created",
        "",
        f"No order has been placed. Trace never submits. Unverified {review_scope} evidence remains advisory.",
        "",
        "## Blockers",
        "",
        *([f"- {reason}" for reason in reasons] or ["- None."]),
        "",
        "## Firmware qualification",
        "",
        *_firmware_lines(_firmware_summary(design, revision, firmware)),
        "",
        "## Non-programmable declarations",
        "",
        *(declarations or ["- None."]),
        "",
        *excluded_section,
        *catalog_lines,
        "## Coordinates",
        "",
        "Gerber, drill and placement (CPL) files share one frame." if assembly
        else "Gerber and drill files share one frame.",
        "",
        *(ASSEMBLY_COORDINATE_NOTES if assembly else BARE_BOARD_COORDINATE_NOTES),
        "",
        "## Service choices",
        "",
        *([f"- PCBWay process: {process}", f"- Outer copper: {copper}", f"- Solder mask color: {color}"]
          if target["profile"] == "pcbway" else []),
        *(["- Fabrication and assembly: includes BOM, placement (CPL) and assembly PDF. Requires no blockers."]
          if assembly else ["Bare-board fabrication only: no BOM, placement file or assembly checks were run."]),
        "- Choose the service yourself; Trace does not order.",
        "",
        "## Links",
        "",
        *[f"- [{label}]({url})" for label, url in spec.links],
        "",
    ]
    return "\n".join(lines)


def _markdown_text(text: str) -> str:
    return "".join(f"&#{ord(char)};" if char in string.punctuation else char for char in text)


def _decision_lines(decisions: dict) -> str:
    lines = []
    for item in decisions["items"]:
        decision = item.get("decision")
        if not decision:
            continue
        author = decision["author"]
        who = " ".join(filter(None, (author["kind"], author.get("client"), author.get("name"))))
        reason = " ".join(decision["reason"].splitlines())
        description = f"{item['title']}: {decision['kind']} by {who} at {decision['created']}. {reason}"
        lines.append(f"- {_markdown_text(description)}")
    return "\n".join(lines) or "- None."


def _write_submission(directory: Path, design: dict, first_article: dict | None = None,
                      exploratory: list[str] | None = None, decisions: dict | None = None) -> None:
    target = target_of(design)
    spec = PROFILES[target["profile"]]
    sources = [*_gerber_names(design["layers"], target["scope"]), *_drill_names(directory)]
    if target["scope"] == "assembly":
        sources.append("assembly.pdf")
    files = {name: (directory / name).read_bytes() for name in sources}
    if target["scope"] == "assembly":
        rows = [{**row, "Comment": row["Value"]} for row in _bom_rows(design)]
        files["bom.csv"] = _csv_bytes(list(spec.bom_fields), rows)
        files["positions.csv"] = _csv_bytes(CPL_FIELDS, _cpl_rows(design))
    files[CHECKLIST] = (directory / CHECKLIST).read_bytes()
    if first_article is not None:
        files["first-article.json"] = json.dumps({
            "release": "first_article", "approval": first_article, "exploratory": exploratory or [],
            "production_blockers": [item["id"] for item in first_article["deferred"]] + (exploratory or []),
        }, indent=2, sort_keys=True).encode()
    elif decisions is not None:
        # Withdrawn reasons are project history, not instructions for the manufacturer.
        manifest = {key: value for key, value in decisions.items() if key != "history"}
        files["release-decisions.json"] = json.dumps(manifest, indent=2, sort_keys=True).encode()
    simulation = directory / SIMULATION
    if first_article is None and simulation.is_file():
        files[SIMULATION] = simulation.read_bytes()
    firmware = directory / "firmware-qualification.json"
    if firmware.is_file():
        files[firmware.name] = firmware.read_bytes()
    files["SHA256SUMS.txt"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in files.items()
    ).encode()
    filename = FIRST_ARTICLE_SUBMISSION if first_article is not None else SUBMISSION
    with zipfile.ZipFile(directory / filename, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
