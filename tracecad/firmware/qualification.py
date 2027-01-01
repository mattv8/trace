"""Evaluate revision-bound firmware coverage and summarize what it means for release."""

import hashlib
import json
import re
from datetime import UTC, datetime

from tracecad.firmware.inventory import (
    SUPPORTED_TARGETS,
    accepted_chips,
    inventory,
    non_programmable,
)
from tracecad.firmware.ledger import Ledger
from tracecad.firmware.models import C6_LIMITATIONS, C6_TARGET, complete_c6_evidence

ROW_STATUSES = ("pass", "fail", "missing", "unknown", "unsupported", "exception", "error")


def digest(data: dict) -> str:
    """Hash the canonical JSON representation of a design or scenario."""
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def circuit_digest(design: dict) -> str:
    """Hash the circuit without firmware classification metadata."""
    circuit = dict(design)
    circuit.pop("silkscreen", None)
    circuit.pop("artwork", None)
    circuit.pop("enclosure", None)
    circuit["components"] = []
    for component in design.get("components", []):
        part = dict(component)
        part.pop("non_programmable", None)
        part.pop("mcu", None)
        circuit["components"].append(part)
    return digest(circuit)


def _identity(run: dict) -> tuple:
    return (run.get("ref"), run.get("target"), run.get("digest"), run.get("image"))


def _complete_pass(run: dict) -> bool:
    checks = run.get("checks", [])
    scenario = run.get("scenario", {})
    expected = scenario.get("checks", [])
    if run.get("target") == C6_TARGET and not all(
        complete_c6_evidence(check.get("c6_evidence"), scenario.get("end_ns")) for check in checks
    ):
        return False
    return (run.get("status") == "pass" and bool(expected)
            and len(checks) == len(expected)
            and all(check.get("status") == "pass" for check in checks))


def _unresolved_failures(runs: list[dict], assignments: dict) -> list[dict]:
    failures = [run for run in runs if run.get("status") == "fail" or any(
        check.get("status") == "fail" for check in run.get("checks", [])
    )]
    latest_pass = {}
    for run in runs:
        if _complete_pass(run) and run.get("started_order") is not None:
            key = _identity(run)
            latest_pass[key] = max(latest_pass.get(key, 0), run["started_order"])
    unresolved = []
    for failure in failures:
        key = _identity(failure)
        assigned = assignments.get(failure.get("ref"), {})
        current_key = (*key[:3], assigned.get("image"))
        if max(latest_pass.get(key, 0), latest_pass.get(current_key, 0)) <= (
            failure.get("finished_order") or 0
        ):
            unresolved.append(failure)
    return unresolved


def evaluate(design: dict, revision: str, snapshot: dict) -> dict:
    """Evaluate all required coverage, retaining unresolved failed tuples."""
    mcus = inventory(design)
    accepted = accepted_chips(design)
    accepted_refs = {part["ref"] for part in accepted}
    design_hash = digest(design)
    circuit_hash = circuit_digest(design)
    assignments = snapshot.get("assignments", {})
    scenarios = snapshot.get("scenarios", {})
    history = [run for run in snapshot.get("history", snapshot.get("runs", []))
               if run.get("kind") == "qualification" and (
                   run.get("design_sha256") == design_hash or run.get("circuit_sha256") == circuit_hash)]
    runs = [run for run in history if run.get("revision") == revision
            and run.get("design_sha256") == design_hash]
    fingerprint = digest({"revision": revision, "design": design_hash, "inventory": mcus,
                          "assignments": assignments, "scenarios": scenarios, "runs": history})
    rows = []
    failures = _unresolved_failures(history, assignments)
    for mcu in mcus:
        ref = mcu["ref"]
        if ref in accepted_refs:
            continue
        assignment = assignments.get(ref, {})
        image = assignment.get("image", "")
        for scenario_id in mcu["required"]:
            entry = scenarios.get(ref, {}).get(scenario_id)
            matching = [run for run in runs if run.get("ref") == ref
                        and run.get("target") == mcu["target"] and run.get("image") == image
                        and entry and run.get("digest") == entry.get("digest")
                        and run.get("scenario", {}).get("id") == scenario_id]
            latest = None
            pending_matching = any(
                run.get("status") in ("queued", "running") and run.get("ref") == ref
                and run.get("target") == mcu["target"] and run.get("image") == image
                and entry and run.get("digest") == entry.get("digest")
                for run in history
            )
            failed = [run for run in failures if run.get("ref") == ref
                      and run.get("target") == mcu["target"] and run.get("image") == image
                      and run.get("scenario", {}).get("id") == scenario_id]
            status, detail = "missing", "Coverage is missing"
            if failed:
                status, detail = "fail", "Unresolved failed test"
            elif mcu["target"] not in SUPPORTED_TARGETS:
                status, detail = "unsupported", "Target is not supported"
            elif mcu["issues"]:
                status, detail = "unknown", "; ".join(mcu["issues"])
            elif not image or assignment.get("target") != mcu["target"]:
                status, detail = "missing", "Matching firmware assignment is missing"
            elif pending_matching:
                status, detail = "unknown", "Run is pending"
            elif matching:
                latest = max(matching, key=lambda run: (
                    run.get("finished_order") or run.get("started_order") or 0,
                    run.get("seq", 0),
                ))
                status = latest.get("status", "unknown")
                if status in ("queued", "running"):
                    status = "unknown"
                    detail = "Run is pending"
                elif status == "pass" and not _complete_pass(latest):
                    status, detail = "unknown", "Checks are incomplete"
                else:
                    detail = "Run result: " + status
            pending = any(run.get("ref") == ref
                          and run.get("scenario", {}).get("id") == scenario_id
                          and run.get("status") in ("queued", "running") for run in history)
            can_except = (status in ("missing", "unsupported", "unknown") and not pending
                          and bool(image) and assignment.get("target") == mcu["target"]
                          and not mcu["issues"])
            exception = next((item for item in reversed(snapshot.get("exceptions", []))
                              if item.get("fingerprint") == fingerprint
                              and item.get("revision") == revision and item.get("ref") == ref
                              and item.get("scenario") == scenario_id), None)
            if exception and can_except:
                status, detail = "exception", "Coverage excepted by reviewer"
            else:
                exception = None
            if mcu["issues"] and status in ("fail", "unsupported"):
                detail += "; " + "; ".join(mcu["issues"])
            if mcu["target"] == C6_TARGET:
                detail += ". " + C6_LIMITATIONS
            row = {"ref": ref, "scenario": scenario_id, "image": image, "status": status,
                   "detail": detail, "exception": exception, "can_except": can_except}
            if status == "pass" and latest:
                row.update({"run_id": latest["id"], "engine": latest["engine"],
                            "origin": latest["origin"], "scenario_digest": latest["digest"]})
            rows.append(row)

    # A removed requirement or replaced image must not erase a recorded failure.
    fail_keys = {(row["ref"], row["scenario"], row["image"])
                 for row in rows if row["status"] == "fail"}
    unhashable_fail_keys = []
    for failure in failures:
        ref = failure.get("ref")
        scenario_id = failure.get("scenario", {}).get("id", "")
        key = (ref, scenario_id, failure.get("image"))
        malformed_id = isinstance(scenario_id, (list, dict))
        emitted = key in unhashable_fail_keys if malformed_id else key in fail_keys
        if not emitted:
            issues = next((mcu["issues"] for mcu in mcus if mcu["ref"] == ref), [])
            detail = "Unresolved historical failed test"
            if issues:
                detail += "; " + "; ".join(issues)
            rows.append({"ref": ref, "scenario": scenario_id, "image": failure.get("image", ""),
                         "status": "fail", "detail": detail,
                         "exception": None, "can_except": False})
            emitted_key = (ref, scenario_id, failure.get("image", ""))
            if malformed_id:
                unhashable_fail_keys.append(emitted_key)
            else:
                fail_keys.add(emitted_key)
    blockers = [f'{row["ref"]}: {row["scenario"]}: {row["detail"]}'
                for row in rows if row["status"] not in ("pass", "exception")]
    status = ("blocked" if blockers else "not-applicable" if not rows else
              "exception" if any(row["status"] == "exception" for row in rows) else "pass")
    catalog_rows = [{"ref": part["ref"], "mpn": part["mpn"], "basis": "catalog", "catalog": "KiCad",
                     "category": part["category"], "entry": part["entry"]} for part in accepted]
    return {"status": status, "rows": rows, "blockers": blockers, "fingerprint": fingerprint,
            "non_programmable": sorted(non_programmable(design) + catalog_rows, key=lambda part: part["ref"])}


def _valid_row(row: object) -> bool:
    return (isinstance(row, dict) and row.get("status") in ROW_STATUSES
            and (row["status"] != "exception" or isinstance(row.get("exception"), dict)))


def release_firmware_summary(evaluation: dict | None) -> dict:
    """What an evaluation means for release: firmware tests are optional, but unresolved failures block."""
    def summary(status: str, failed_rows: list[dict], reasons: list[str]) -> dict:
        return {"valid": status != "invalid", "status": status, "failed_rows": failed_rows, "reasons": reasons}

    if (not isinstance(evaluation, dict)
            or not isinstance(evaluation.get("fingerprint"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", evaluation["fingerprint"])
            or not isinstance(evaluation.get("rows"), list)
            or not all(_valid_row(row) for row in evaluation["rows"])):
        return summary("invalid", [], ["firmware: trusted current qualification required"])
    rows = evaluation["rows"]
    failed_rows = [row for row in rows if row["status"] == "fail"]
    if failed_rows:
        return summary("fail", failed_rows, [
            f'firmware: {row.get("ref")}: {row.get("scenario")}: {row.get("detail", "failed")}' for row in failed_rows
        ])
    statuses = {row["status"] for row in rows}
    if statuses == {"pass"}:
        return summary("pass", [], [])
    if statuses and statuses <= {"pass", "exception"}:
        return summary("exception", [], [])
    return summary("skipped", [], [])


def record_exception(ledger: Ledger, design: dict, revision: str, ref: str, scenario: str,
                     kind: str, reason: str, actor: str, expected: str) -> dict:
    """Record a reviewer decision only against the current eligible evaluation."""
    if kind not in ("hardware", "risk") or not isinstance(reason, str) or not reason.strip() \
            or not isinstance(actor, str) or not actor.strip():
        raise ValueError("A valid exception kind, reason and actor are required")
    def decision(snapshot):
        current = evaluate(design, revision, snapshot)
        if expected != current["fingerprint"]:
            raise ValueError("Qualification fingerprint changed")
        eligible = [row for row in current["rows"] if row["ref"] == ref
                    and row["scenario"] == scenario]
        if not eligible or any(not row["can_except"] for row in eligible):
            raise ValueError("Coverage cannot be excepted")
        return {"revision": revision, "ref": ref, "scenario": scenario, "kind": kind,
                "reason": reason.strip(), "actor": actor.strip(), "fingerprint": expected,
                "image": eligible[0]["image"], "timestamp": datetime.now(UTC).isoformat()}

    return evaluate(design, revision, ledger.decide_exception(revision, decision))
