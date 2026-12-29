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
FIRST_ARTICLE_SUBMISSION = "pcbway-first-article.zip"


def _approval_reasons(design: dict, revision: str, approval: object) -> list[str]:
    from .first_article import deferrals

    if (not isinstance(approval, dict) or approval.get("revision") != revision
            or not isinstance(approval.get("fingerprint"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", approval["fingerprint"])
            or any(not isinstance(approval.get(key), str) or not approval[key].strip()
                   for key in ("approved_by", "approved_at"))
            or approval.get("deferred") != deferrals(design)):
        return ["first article: current owner approval required"]
    return []


def qualify(directory: Path, design: dict, revision: str, findings: list[dict],
            firmware: dict | None = None, *, first_article: dict | None = None) -> dict:
    """Produce review evidence even when the simulation or a fabrication check fails."""
    from .pcbway import (
        _evidence_reason,
        _firmware_reasons,
        finding_step,
        prepare,
        required_evidence,
    )
    from .qualification import simulate

    (directory / SUBMISSION).unlink(missing_ok=True)
    (directory / FIRST_ARTICLE_SUBMISSION).unlink(missing_ok=True)
    prototype = first_article is not None
    selected_findings = findings
    exploratory = []
    approval_reasons = []
    if prototype:
        from .first_article import check_findings
        approval_reasons = _approval_reasons(design, revision, first_article)
        selected_findings = check_findings(design, findings) if not approval_reasons else findings
        if design.get("simulation_spec") is not None:
            try:
                from .sim.qualification import exploratory_models
                exploratory = exploratory_models(design)
                if not isinstance(exploratory, list) or not all(isinstance(item, str) and item.strip()
                                                                 for item in exploratory):
                    raise ValueError("invalid exploratory inventory")
            except Exception:  # noqa: BLE001 - policy failures must block release
                exploratory = []
                approval_reasons.append("simulation: exploratory model inventory unavailable")

    # Only this attempt's fresh report may be archived; a pre-existing report is an orphan.
    (directory / "simulation.json").unlink(missing_ok=True)
    if prototype and design.get("simulation_spec") is not None:
        from .sim.qualification import qualify_first_article
        report = qualify_first_article(design, revision)
    else:
        report = simulate(design, revision)
    (directory / "simulation.json").write_text(json.dumps(report, allow_nan=False, indent=2) + "\n")
    safe_approval = first_article if isinstance(first_article, dict) else {}
    reasons = prepare(directory, design, revision, selected_findings, report=report, firmware=firmware,
                      first_article=safe_approval if prototype else None,
                      exploratory=exploratory, approval_reasons=approval_reasons)
    firmware_reasons = _firmware_reasons(design, revision, firmware)
    finding_reasons = set(reasons)
    unresolved = [f for f in selected_findings if f["severity"] == "error"
                  or f"finding {f['code']}: {f['message']}" in finding_reasons]
    checks = [f for f in unresolved if finding_step(f) == "checks"]
    coverage = [f for f in unresolved if finding_step(f) == "simulation"]
    covered = {f"finding {f['code']}: {f['message']}" for f in unresolved}
    file_reasons = [reason for reason in reasons if reason not in covered
                     and not reason.startswith("firmware:")
                     and not reason.startswith("simulation:")]
    blockers = [dict(f, step="checks") for f in checks]
    blockers.extend(dict(f, step="simulation") for f in coverage)
    simulation_reasons = [reason for reason in reasons if reason.startswith("simulation:")]
    if not prototype:
        simulation_reasons = list(dict.fromkeys([*simulation_reasons, *report["blockers"]]))
    blockers.extend({"code": "simulation", "message": reason, "step": "simulation"}
                    for reason in simulation_reasons)
    if prototype:
        file_reasons = [reason for reason in file_reasons if reason not in simulation_reasons]
    blockers.extend({"code": "firmware", "message": reason, "step": "firmware"}
                    for reason in firmware_reasons)
    required = required_evidence(design)
    evidence_reasons = {_evidence_reason(item["id"]): item["id"] for item in required}
    blockers.extend({"code": "pcbway_blocked", "message": reason, "step": "pcbway_rules",
                     **({"evidence": evidence_reasons[reason]} if reason in evidence_reasons else {})}
                    for reason in file_reasons)
    submission_name = FIRST_ARTICLE_SUBMISSION if prototype else SUBMISSION
    submission = directory / submission_name
    simulation_passed = not simulation_reasons and not coverage and (prototype or report["passed"] is True)
    eligible = bool(revision and not blockers and not reasons and simulation_passed and submission.is_file())
    if not eligible:
        submission.unlink(missing_ok=True)
        if not blockers:
            blockers.append({"code": "missing_evidence", "message": "Incomplete submission evidence.",
                             "step": "submission_package"})
    findings.extend({"severity": "warning", "code": item["code"], "message": item["message"]}
                    for item in blockers if item["step"] != "checks" and item["code"] != "release_coverage")
    findings.append({"severity": "warning", "code": "review_required",
                     "message": "Independent fabrication and assembly review required. No order placed."})
    package_review(directory, findings)
    steps = [
        ("checks", "Engineering checks", not checks),
        ("simulation", "Simulation", simulation_passed),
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
        "excluded": sorted(component["ref"] for component in design.get("components", [])
                           if component.get("assembly") == "board-only"),
        "required_evidence": required,
        "review_files": ["pcbway-review.zip", "simulation.json", "pcbway-checklist.md", "manifest.json"]
                        + (["firmware-qualification.json"] if firmware is not None else []),
        "submission_files": [submission_name] if eligible else [],
        "submission_sha256": _digest(submission) if eligible else None,
        **({"release": "first_article", "first_article": first_article, "exploratory": exploratory}
           if prototype else {}),
    }


def verify_first_article(directory: Path, design: dict, revision: str, gate: dict, *,
                         archive_digest: str | None = None) -> None:
    """Revalidate the archived first-article evidence; caller validates owner approval."""
    from .pcbway import (
        _artifact_reasons,
        _evidence_reasons,
        _firmware_reasons,
        _read_json,
        _resolved_evidence,
        _simulation_reasons,
    )

    try:
        archive = directory / FIRST_ARTICLE_SUBMISSION
        report_path = directory / "simulation.json"
        report = _read_json(report_path, reject_duplicates=True)
        steps = gate.get("steps")
        expected_steps = {"checks", "simulation", "firmware", "pcbway_rules", "review_package", "submission_package"}
        if (gate.get("release") != "first_article" or gate.get("revision") != revision
                or gate.get("status") != "eligible" or gate.get("blockers") != []
                or gate.get("submission_files") != [FIRST_ARTICLE_SUBMISSION]
                or not isinstance(steps, list) or len(steps) != len(expected_steps)
                or any(not isinstance(step, dict) or step.get("revision") != revision
                       or step.get("status") != "pass" for step in steps)
                or {step.get("id") for step in steps} != expected_steps
                or _approval_reasons(design, revision, gate.get("first_article"))
                or archive.is_symlink() or not archive.is_file()
                or gate.get("submission_sha256") != (archive_digest or _digest(archive))
                or report_path.is_symlink() or not report_path.is_file()
                or gate.get("simulation_sha256") != _digest(report_path)
                or report is None
                or _simulation_reasons(directory, design, revision, report, first_article=True)
                or _firmware_reasons(design, revision, gate.get("firmware_binding"))
                or _evidence_reasons(_resolved_evidence(design))
                or gate.get("excluded") != sorted(component["ref"] for component in design.get("components", [])
                                                  if component.get("assembly") == "board-only")
                or _artifact_reasons(directory, design)):
            raise ValueError("invalid first-article evidence")
        binding = gate.get("firmware_binding")
        if binding is not None and (_read_json(directory / "firmware-qualification.json", reject_duplicates=True) != binding
                                    or gate.get("firmware") != binding.get("evaluation")):
            raise ValueError("invalid first-article firmware evidence")
        if design.get("simulation_spec") is not None:
            from .sim.qualification import exploratory_models
            if gate.get("exploratory") != exploratory_models(design):
                raise ValueError("first-article simulation inventory changed")
        elif gate.get("exploratory") != []:
            raise ValueError("invalid first-article simulation inventory")
    except Exception as error:
        raise ValueError("invalid first-article evidence") from error
