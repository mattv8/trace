"""Build a review package from actual KiCad exports, never an order."""

import hashlib
import json
import re
import zipfile
from pathlib import Path


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


REVIEW_NAMES = frozenset({
    "design.json", "simulation.json", "firmware-qualification.json", "pcbway-checklist.md", "erc.json", "drc.json", "parity.json",
    "schematic.svg", "pcb.svg", "board.kicad_pcb", "top.png", "board.glb", "position.csv",
    "bom.csv", "assembly.pdf", "board.step", "board.drl", "board-PTH.drl", "board-NPTH.drl",
})
REVIEW_PATTERNS = (
    re.compile(r"board-[A-Za-z0-9_]+\.(?:gbr|gtl|gbl|gts|gbs|gto|gbo|gtp|gbp|gm1|g\d{1,2})"),
    re.compile(r"pcb-[A-Za-z0-9_-]+\.svg"),
)


def _review_allowed(name: str) -> bool:
    """Only exported review artifacts enter the review archive; anything else stays out."""
    return name in REVIEW_NAMES or any(pattern.fullmatch(name) for pattern in REVIEW_PATTERNS)


def package_review(directory: Path, findings: list[dict]) -> None:
    files = sorted(
        path for path in directory.iterdir()
        if path.is_file() and not path.is_symlink() and _review_allowed(path.name)
    )
    manifest = {
        "review_only": True,
        "notice": "Not manufacturing-ready or verified for fabrication or assembly. Review all files and checks.",
        "findings": findings,
        "files": [
            {"name": path.name, "bytes": path.stat().st_size,
             "sha256": _digest(path)}
            for path in files
        ],
    }
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    with zipfile.ZipFile(directory / "pcbway-review.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for path in [*files, manifest_path]:
            archive.write(path, path.name)


SUBMISSION = "pcbway-submission.zip"


def collect_blockers(directory: Path, design: dict, revision: str, findings: list[dict],
                     report: dict, firmware: dict | None) -> list[dict]:
    """Everything that the owner has to know before the package leaves Trace, each with its step and its kind."""
    from . import pcbway
    from .open_points import finding_kind

    return [
        *({**finding, "step": pcbway.finding_step(finding), "kind": finding_kind(finding)}
          for finding in pcbway.unsettled_findings(findings, design)),
        *pcbway.simulation_blockers(directory, design, revision, report),
        *pcbway.firmware_blockers(design, revision, firmware),
        *pcbway.evidence_blockers(design),
        *pcbway.file_blockers(directory, design),
    ]


def _step_status(points: list[dict]) -> str:
    if any(point["kind"] == "error" or not point["signable"] for point in points):
        return "fail"
    return "open" if points else "pass"


def _steps(revision: str, blockers: list[dict], points: list[tuple[dict, set[str]]], *, has_archive: bool) -> list[dict]:
    details: dict[str, str] = {}
    for blocker in blockers:
        details.setdefault(blocker["step"], blocker["message"])
    steps = [(key, label, _step_status([point for point, found_by in points if key in found_by]), details.get(key, ""))
             for key, label in (("checks", "Engineering checks"), ("simulation", "Simulation"),
                                ("firmware", "Firmware tests"), ("pcbway_rules", "PCBWay files"))]
    steps.append(("review_package", "Review package", "pass", ""))
    steps.append(("submission_package", "Submission package", *(
        ("pass", "") if has_archive else ("fail", "Not built, because some points can't be signed off."))))
    return [{"id": key, "label": label, "revision": revision, "status": status, "detail": detail}
            for key, label, status, detail in steps]


def qualify(directory: Path, design: dict, revision: str, findings: list[dict],
            firmware: dict | None = None) -> dict:
    """List what is open and build the archive if the owner can sign off all of it. The archive stays locked until then."""
    from . import pcbway, qualification
    from .open_points import points_by_step

    # Only this attempt's fresh report may be archived; a pre-existing report is an orphan.
    (directory / "simulation.json").unlink(missing_ok=True)
    report = qualification.simulate(design, revision)
    (directory / "simulation.json").write_text(json.dumps(report, allow_nan=False, indent=2) + "\n")
    blockers = collect_blockers(directory, design, revision, findings, report, firmware)
    found = points_by_step(design, blockers)
    points = [point for point, _ in found]
    simulation = pcbway.simulation_result(report)
    (directory / pcbway.CHECKLIST).write_text(pcbway.checklist(design, revision, points, simulation))
    firmware_file = directory / "firmware-qualification.json"
    firmware_file.unlink(missing_ok=True)
    if firmware is not None:
        firmware_file.write_text(json.dumps(firmware, indent=2) + "\n")
    submission = directory / SUBMISSION
    submission.unlink(missing_ok=True)
    can_be_signed = all(point["signable"] for point in points)
    if can_be_signed:
        pcbway.write_submission(directory, design)
    # Design findings already sit in the run's findings, so only the gate's own blockers are added to them.
    findings.extend({"severity": "warning", **{key: item[key] for key in ("code", "message", "ref") if key in item}}
                    for item in blockers if item["step"] != "checks" and item["code"] not in pcbway.SIMULATION_FINDINGS)
    package_review(directory, findings)
    return {
        "revision": revision, "status": "needs_sign_off" if can_be_signed else "blocked",
        # Binds this attempt's archived report to the gate; download verifies the file against it.
        "simulation_sha256": _digest(directory / "simulation.json"),
        "simulation": simulation,
        "firmware": firmware.get("evaluation") if isinstance(firmware, dict) else None,
        "firmware_binding": firmware,
        "steps": _steps(revision, blockers, found, has_archive=can_be_signed),
        "blockers": blockers,
        "points": points,
        "sign_off": None,
        "required_evidence": pcbway.required_evidence(design),
        "review_files": ["pcbway-review.zip", "simulation.json", "pcbway-checklist.md", "manifest.json"]
                        + (["firmware-qualification.json"] if firmware is not None else []),
        "submission_files": [],
        "submission_sha256": _digest(submission) if can_be_signed else None,
    }
