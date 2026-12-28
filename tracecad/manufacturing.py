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


def qualify(directory: Path, design: dict, revision: str, findings: list[dict],
            firmware: dict | None = None) -> dict:
    """Produce review evidence even when the simulation or a fabrication check fails."""
    from .pcbway import _evidence_reason, _firmware_reasons, prepare, required_evidence
    from .qualification import simulate

    # Only this attempt's fresh report may be archived; a pre-existing report is an orphan.
    (directory / "simulation.json").unlink(missing_ok=True)
    report = simulate(design, revision)
    (directory / "simulation.json").write_text(json.dumps(report, allow_nan=False, indent=2) + "\n")
    reasons = prepare(directory, design, revision, findings, report=report, firmware=firmware)
    firmware_reasons = _firmware_reasons(design, revision, firmware)
    finding_reasons = set(reasons)
    checks = [f for f in findings if f["severity"] == "error"
              or f"finding {f['code']}: {f['message']}" in finding_reasons]
    covered = {f"finding {f['code']}: {f['message']}" for f in checks}
    file_reasons = [reason for reason in reasons if reason not in covered
                     and not reason.startswith("firmware:")
                     and not (report["blockers"] and reason.startswith("simulation:"))]
    blockers = [dict(f, step="checks") for f in checks]
    blockers.extend({"code": "simulation", "message": reason, "step": "simulation"}
                    for reason in report["blockers"])
    blockers.extend({"code": "firmware", "message": reason, "step": "firmware"}
                    for reason in firmware_reasons)
    required = required_evidence(design)
    evidence_reasons = {_evidence_reason(item["id"]): item["id"] for item in required}
    blockers.extend({"code": "pcbway_blocked", "message": reason, "step": "pcbway_rules",
                     **({"evidence": evidence_reasons[reason]} if reason in evidence_reasons else {})}
                    for reason in file_reasons)
    submission = directory / SUBMISSION
    eligible = bool(revision and not blockers and not reasons and report["passed"] is True and submission.is_file())
    if not eligible:
        submission.unlink(missing_ok=True)
        if not blockers:
            blockers.append({"code": "missing_evidence", "message": "Incomplete submission evidence.",
                             "step": "submission_package"})
    findings.extend({"severity": "warning", "code": item["code"], "message": item["message"]}
                    for item in blockers if item["step"] != "checks")
    findings.append({"severity": "warning", "code": "review_required",
                     "message": "Independent fabrication and assembly review required. No order placed."})
    package_review(directory, findings)
    steps = [
        ("checks", "Engineering checks", not checks),
        ("simulation", "Simulation", report["passed"]),
        ("firmware", "Firmware qualification", not firmware_reasons),
        ("pcbway_rules", "PCBWay files", not file_reasons),
        ("review_package", "Review package", True),
        ("submission_package", "Submission package", eligible),
    ]
    return {
        "revision": revision, "status": "eligible" if eligible else "blocked",
        # Binds this attempt's archived report to the gate; download verifies the file against it.
        "simulation_sha256": _digest(directory / "simulation.json"),
        "firmware": firmware.get("evaluation") if isinstance(firmware, dict) else None,
        "firmware_binding": firmware,
        "steps": [{"id": key, "label": label, "revision": revision, "status": "pass" if ok else "fail",
                   "detail": next((b["message"] for b in blockers if b["step"] == key), "")}
                  for key, label, ok in steps],
        "blockers": blockers,
        "required_evidence": required,
        "review_files": ["pcbway-review.zip", "simulation.json", "pcbway-checklist.md", "manifest.json"]
                        + (["firmware-qualification.json"] if firmware is not None else []),
        "submission_files": [SUBMISSION] if eligible else [],
        "submission_sha256": _digest(submission) if eligible else None,
    }
