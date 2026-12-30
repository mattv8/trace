"""Build a review package from actual KiCad exports, never an order."""

import hashlib
import json
import re
import zipfile
from pathlib import Path

from .fabrication import (
    CHECKLIST,
    FIRST_ARTICLE_SUBMISSION,
    REQUIRED_STEPS,
    REVIEW_ARCHIVE,
    STEP_ID,
    SUBMISSION,
    excluded_components,
    target_of,
)


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


REVIEW_NAMES = frozenset({
    "design.json", "simulation.json", "firmware-qualification.json", CHECKLIST, "erc.json", "drc.json", "parity.json",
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
    with zipfile.ZipFile(directory / REVIEW_ARCHIVE, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in [*files, manifest_path]:
            archive.write(path, path.name)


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


def _has_native_reports(directory: Path) -> bool:
    return any((directory / name).exists() or (directory / name).is_symlink()
               for name in ("erc.json", "drc.json", "parity.json"))


def _native_checks(directory: Path, findings: list[dict]) -> dict:
    from .fabrication import _read_json
    from .worker import report_findings

    unknown = {"state": "unknown", "erc": None, "drc": None, "parity": None}
    if any(item.get("severity") == "error" and item.get("code") in
           {"parity_unavailable", "invalid_report", "kicad_command_failed"} for item in findings):
        return unknown
    try:
        erc, drc, parity = (_read_json(directory / name, reject_duplicates=True)
                            for name in ("erc.json", "drc.json", "parity.json"))
        sheets = erc["sheets"]
        if not isinstance(sheets, list) or not sheets or any(
            not isinstance(sheet, dict) or not isinstance(sheet.get("violations"), list) for sheet in sheets
        ):
            return unknown
        for report in (drc, parity):
            if any(not isinstance(report[key], list)
                   for key in ("violations", "unconnected_items", "schematic_parity")):
                return unknown
        if any(drc[key] != parity[key] for key in ("violations", "unconnected_items", "schematic_parity")):
            return unknown
        def count(report):
            return sum(row["severity"] != "info" for row in report_findings(report))

        erc_count = count(erc)
        drc_count = count(drc)
        parity_count = count({"schematic_parity": parity["schematic_parity"]})
        list(report_findings(parity))
        counts = erc_count, drc_count - parity_count, parity_count
        return {"state": "findings" if any(counts) else "clean",
                "erc": counts[0], "drc": counts[1], "parity": counts[2]}
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return unknown


def _actions(blockers: list[dict], design: dict, required: list[dict], findings: list[dict] = ()) -> tuple[list[dict], list[dict]]:
    from . import engineering
    from .review import _owners, _RecordReview

    rules = {item["id"]: item for item in engineering.evidence_rules(design)}
    states = engineering.rule_states(design)
    associated = {}
    for item in findings or [*engineering.validate(design), *(b for b in blockers if b.get("severity"))]:
        for owner in _owners(item, states):
            associated.setdefault(owner, []).append(item)
    records = {item["id"]: item for item in design.get("evidence", [])}
    descriptions = {item["id"]: item["about"] for item in required}
    actions = {}
    enriched = []
    for original in blockers:
        blocker = dict(original)
        identifier = blocker.get("evidence") or engineering.settled_by(blocker)
        if not identifier and blocker["step"] == "simulation" and "approval" in blocker["message"].lower():
            identifier = "simulation-approval"
        rule = rules.get(identifier, {})
        built_in = engineering.built_in_review(identifier) if identifier else None
        record = records.get(identifier)
        disposition = None
        if record:
            review = _RecordReview(identifier, record, [state for state in states if state.id == identifier],
                                   [row for row in required if row["id"] == identifier], associated.get(identifier, []), None, True,
                                   engineering.accepted_records(design), engineering.reopened_ids(design))
            if review.item()["state"] == "open":
                disposition = record.get("disposition")
        disposition = disposition if isinstance(disposition, dict) else {}
        finding = descriptions.get(identifier) or (built_in.about if built_in else None) or blocker["message"]
        explicit = disposition.get("action") or rule.get("action")
        action = explicit or re.split(r"(?<=[.!?])\s+", finding, maxsplit=1)[0]
        responsible = disposition.get("responsible") or rule.get("responsible")
        if identifier:
            blocker["evidence_id"] = identifier
        if responsible:
            blocker["responsible"] = responsible
        blocker["action"] = action
        if blocker["step"] == "checks":
            blocker["source_kind"] = (
                "decision" if identifier or blocker["code"] in engineering.REVIEW_CODES
                or blocker["code"].startswith("open_") else "kicad"
            )
        enriched.append(blocker)
        key = (identifier or blocker["code"], responsible or "", blocker["step"])
        if key not in actions:
            actions[key] = {key: blocker[key] for key in
                            ("step", "evidence_id", "responsible", "action", "code", "source_kind")
                            if key in blocker}
            actions[key]["source"] = "disposition" if disposition else "finding"
            for field in ("needs", "limit"):
                if disposition.get(field):
                    actions[key][field] = disposition[field]
            if finding != action:
                actions[key]["finding"] = finding
            actions[key]["count"] = 0
            actions[key]["details"] = []
            actions[key]["refs"] = []
        actions[key]["count"] += 1
        title = actions[key]["action"]
        for detail in (finding if not explicit else action, blocker["message"]):
            if detail.startswith(title):
                detail = detail[len(title):].strip()
            if detail and detail not in actions[key]["details"]:
                actions[key]["details"].append(detail)
        ref = blocker.get("ref")
        if isinstance(ref, str) and ref not in actions[key]["refs"]:
            actions[key]["refs"].append(ref)
            actions[key]["ref"] = actions[key]["refs"][0]
    return enriched, list(actions.values())


def decision_reasons(decisions: dict | None) -> list[str]:
    """Return the simulation warnings that have no recorded decision."""
    if decisions is None:
        return []
    items = decisions.get("items") if isinstance(decisions, dict) else None
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        return ["simulation: release decisions are invalid"]
    return [f"simulation: {item.get('title') or item.get('id', 'warning')}"
            for item in items if item.get("kind") == "simulation" and not item.get("decision")]


def qualify(directory: Path, design: dict, revision: str, findings: list[dict],
            firmware: dict | None = None, *, first_article: dict | None = None,
            decisions: dict | None = None) -> dict:
    """Produce review evidence even when the simulation or a fabrication check fails."""
    from .fabrication import (
        _evidence_reason,
        _firmware_reasons,
        _firmware_summary,
        finding_step,
        prepare,
        required_evidence,
    )
    from .qualification import simulate

    (directory / SUBMISSION).unlink(missing_ok=True)
    (directory / FIRST_ARTICLE_SUBMISSION).unlink(missing_ok=True)
    prototype = first_article is not None
    if not prototype and decisions is None:
        from .sim.qualification import release_warnings
        decisions = {"revision": revision, "items": [
            {**warning, "decision": None} for warning in release_warnings(design)
        ], "history": []}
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
        if report.get("excluded_studies"):
            selected_findings = [*selected_findings, *(
                {"severity": "warning", "code": "excluded_study",
                 "message": f"Exploratory study {study} is outside the release matrix and was not qualified."}
                for study in report["excluded_studies"]
            )]
    (directory / "simulation.json").write_text(json.dumps(report, allow_nan=False, indent=2) + "\n")
    native_checks = _native_checks(directory, selected_findings)
    if native_checks["state"] == "unknown" and (not prototype or _has_native_reports(directory)):
        selected_findings = [*selected_findings, {
            "severity": "error", "code": "native_checks_unavailable",
            "message": "Native KiCad ERC, DRC, and parity reports are incomplete or inconsistent.",
        }]
    elif not prototype and native_checks["state"] == "findings":
        selected_findings = [*selected_findings, {
            "severity": "error", "code": "native_checks_failed",
            "message": "KiCad reported ERC, DRC or schematic parity findings.",
        }]
    safe_approval = first_article if isinstance(first_article, dict) else {}
    reasons = prepare(directory, design, revision, selected_findings, report=report, firmware=firmware,
                       first_article=safe_approval if prototype else None,
                       exploratory=exploratory, approval_reasons=approval_reasons, decisions=decisions)
    firmware_reasons = _firmware_reasons(design, revision, firmware, decisions=decisions)
    finding_reasons = set(reasons)
    unresolved = [f for f in selected_findings
                  if f"finding {f['code']}: {f['message']}" in finding_reasons]
    checks = [f for f in unresolved if finding_step(f) == "checks"]
    coverage = [f for f in unresolved if finding_step(f) == "simulation"]
    covered = {f"finding {f['code']}: {f['message']}" for f in unresolved}
    file_reasons = [reason for reason in reasons if reason not in covered
                     and not reason.startswith("firmware:")
                     and not reason.startswith("simulation:")]
    blockers = [dict(f, step="checks") for f in checks]
    blockers.extend(dict(f, step="simulation") for f in coverage)
    simulation_reasons = [reason for reason in reasons if reason.startswith("simulation:")]
    normalized = [reason if reason.startswith(("simulation: ", "revision: ")) else f"simulation: {reason}"
                  for reason in report["blockers"]]
    simulation_reasons = list(dict.fromkeys([*simulation_reasons, *normalized]))
    blockers.extend({"code": "simulation", "message": reason, "step": "simulation"}
                    for reason in simulation_reasons)
    file_reasons = [reason for reason in file_reasons if reason not in simulation_reasons]
    blockers.extend({"code": "firmware", "message": reason, "step": "firmware"}
                    for reason in firmware_reasons)
    required = required_evidence(design)
    evidence_reasons = {_evidence_reason(item["id"]): item["id"] for item in required}
    blockers.extend({"code": "manufacturing_blocked", "message": reason, "step": STEP_ID,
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
    blockers, actions = _actions(blockers, design, required, selected_findings)
    advisory_findings = [dict(finding, step=finding_step(finding)) for finding in selected_findings
                         if finding.get("severity") == "warning" and finding not in unresolved]
    advisories, advisory_actions = _actions(advisory_findings, design, required, selected_findings)
    findings.extend({"severity": "warning", "code": item["code"], "message": item["message"]}
                    for item in blockers if item["step"] != "checks" and item["code"] != "release_coverage")
    if prototype:
        findings.append({"severity": "warning", "code": "review_required",
                         "message": "First article only. No order placed."})
    package_review(directory, findings)
    steps = [
        ("checks", "Checks gate", not checks),
        ("simulation", "Simulation", simulation_passed),
        ("firmware", "Firmware qualification", not firmware_reasons),
        (STEP_ID, "Manufacturing rules", not file_reasons),
        ("review_package", "Review package", True),
        ("submission_package", "Submission package", eligible),
    ]
    step_details = [{"id": key, "label": label, "revision": revision, "status": "pass" if ok else "fail",
                     "detail": next((b["message"] for b in blockers if b["step"] == key), "")}
                    for key, label, ok in steps]
    simulation_step = next(step for step in step_details if step["id"] == "simulation")
    runs = report.get("runs", [])
    if design.get("simulation_spec") is not None:
        simulation_step["qualification_status"] = (
            ("pass" if report.get("passed") is True else "failed")
            if report.get("qualification_state") == "ran" else "not_run"
        )
    if report.get("qualification_state") == "not_run" and report.get("skipped") and not runs:
        simulation_step.update(status="skipped", skipped=report.get("skipped", []))
    elif report.get("qualification_state") == "ran" and not simulation_passed:
        failed = [f"{run.get('settings', {}).get('bench')}/{run.get('settings', {}).get('corner', 'nominal')}"
                  for run in runs if not run.get("passed")]
        total = len(report.get("inventory") or runs)
        simulation_step["failed_cases"] = {"failed": len(failed), "total": total, "cases": failed}
        if report.get("skipped"):
            simulation_step["skipped"] = report["skipped"]
    firmware_step = next(step for step in step_details if step["id"] == "firmware")
    if not firmware_reasons and _firmware_summary(design, revision, firmware)["status"] == "fail":
        firmware_step["detail"] = "Recorded firmware failures have release decisions; the original results remain failed."
    if not firmware_reasons and _firmware_summary(design, revision, firmware)["status"] == "skipped":
        firmware_step.update(status="skipped", detail="Optional — no failed firmware runs.")
    submission_step = next(step for step in step_details if step["id"] == "submission_package")
    if not eligible and not any(b["step"] == "submission_package" for b in blockers):
        submission_step.update(status="skipped", detail="Withheld until blocking gates pass.")
    return {
        "revision": revision, "status": "eligible" if eligible else "blocked",
        # Binds this attempt's archived report to the gate; download verifies the file against it.
        "simulation_sha256": _digest(directory / "simulation.json"),
        "firmware": firmware.get("evaluation") if isinstance(firmware, dict) else None,
        "firmware_binding": firmware,
        **({"release_decisions": decisions} if not prototype else {}),
        "steps": step_details,
        "blockers": blockers,
        "actions": actions,
        "advisories": advisories,
        "advisory_actions": advisory_actions,
        "native_checks": native_checks,
        "fabrication": target_of(design),
        "excluded": excluded_components(design),
        "required_evidence": required if prototype else [],
        "review_files": [REVIEW_ARCHIVE, "simulation.json", CHECKLIST, "manifest.json"]
                        + (["firmware-qualification.json"] if firmware is not None else []),
        "submission_files": [submission_name] if eligible else [],
        "submission_sha256": _digest(submission) if eligible else None,
        **({"release": "first_article", "first_article": first_article, "exploratory": exploratory}
           if prototype else {}),
    }


def step_cleared(step: dict) -> bool:
    """Whether a gate step allows release; only the optional firmware step may be skipped."""
    return step.get("status") == "pass" or (step.get("id") == "firmware" and step.get("status") == "skipped")


def verify_first_article(directory: Path, design: dict, revision: str, gate: dict, *,
                         archive_digest: str | None = None) -> None:
    """Revalidate the archived first-article evidence; caller validates owner approval."""
    from .fabrication import (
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
        expected_steps = set(REQUIRED_STEPS)
        if (gate.get("release") != "first_article" or gate.get("revision") != revision
                or gate.get("status") != "eligible" or gate.get("blockers") != []
                or gate.get("submission_files") != [FIRST_ARTICLE_SUBMISSION]
                or not isinstance(steps, list) or len(steps) != len(expected_steps)
                or any(not isinstance(step, dict) or step.get("revision") != revision
                       or not step_cleared(step) for step in steps)
                or {step.get("id") for step in steps} != expected_steps
                or _approval_reasons(design, revision, gate.get("first_article"))
                or archive.is_symlink() or not archive.is_file()
                or gate.get("submission_sha256") != (archive_digest or _digest(archive))
                or report_path.is_symlink() or not report_path.is_file()
                or gate.get("simulation_sha256") != _digest(report_path)
                or report is None
                or (_has_native_reports(directory) and _native_checks(directory, [])["state"] == "unknown")
                or _simulation_reasons(directory, design, revision, report, first_article=True)
                or _firmware_reasons(design, revision, gate.get("firmware_binding"))
                or gate.get("fabrication") != target_of(design)
                or _evidence_reasons(design, _resolved_evidence(design))
                or gate.get("excluded") != excluded_components(design)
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
