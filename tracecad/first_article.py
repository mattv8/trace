"""Conservative identification of work that requires the first built board."""

import json
from collections import Counter
from pathlib import Path

from . import engineering
from .fabrication import ALL_REQUIRED_EVIDENCE


def proposal(design: dict, revision: str, firmware: dict) -> dict:
    """Bind the review to server-derived inputs, never to client-supplied evidence."""
    from .firmware.qualification import digest
    from .sim.qualification import prototype_review

    deferred = deferrals(design)
    exploratory, operator = prototype_review(design) if design.get("simulation_spec") is not None else ([], None)
    fingerprint = digest({"release": "first_article", "revision": revision, "design": design,
                          "deferred": deferred, "firmware": firmware, "exploratory": exploratory, "operator": operator})
    return {"revision": revision, "fingerprint": fingerprint, "deferred": deferred, "exploratory": exploratory}


def approved(root: Path, proposed: dict) -> dict | None:
    """The approval lives outside downloadable jobs and revision-controlled input."""
    path = root / ".first-article.json"
    if path.is_symlink():
        return None
    try:
        stored = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return None
    if (not isinstance(stored, dict) or stored.keys() != proposed.keys() | {"approved_by", "approved_at"}
            or any(stored.get(key) != value for key, value in proposed.items())
            or not all(isinstance(stored[key], str) and stored[key] for key in ("approved_by", "approved_at"))):
        return None
    return stored


def board_tests(root: Path, revision: str, manifest: dict) -> dict:
    """Inherit agreed tests even after the live approval expires on a new revision."""
    tests = dict(manifest.get("board_tests", {}))
    path = root / ".first-article.json"
    try:
        if path.is_symlink():
            raise ValueError("Invalid first-board measurement record")
        approval = json.loads(path.read_bytes())
        if approval["revision"] == revision:
            for deferred in approval["deferred"]:
                disposition = {key: value for key, value in deferred.items() if key != "id"}
                tests.setdefault(deferred["id"], {})["disposition"] = {"needs": "built-board", **disposition}
    except FileNotFoundError:
        pass
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("Invalid first-board measurement record") from None
    return tests


def hardware_id(design: dict, digests: dict) -> str:
    """Identify the board tested, independent of comments and evidence edits."""
    from .firmware.qualification import digest

    keys = ("components", "width", "height", "layers", "constraints", "routing", "project_footprints")
    return digest({"board": {key: design.get(key) for key in keys},
                   "sources": {name: value for name, value in digests.items() if name != "design.json"}})


def require_measurement_outcomes(previous: dict, updated: dict, tests: dict, *,
                                 previous_board: str, current_board: str, restoring: bool = False) -> None:
    """Reopen passed tests on changed hardware; protect approved and failed work from replacement."""
    from .firmware.qualification import digest

    entries = {item["id"]: item for item in updated.get("evidence", [])}
    for old in previous.get("evidence", []):
        identifier = old["id"]
        current = entries.get(identifier, {})
        if (old.get("disposition") or {}).get("needs") == "built-board" and current.get("result"):
            tests.setdefault(identifier, {"disposition": old["disposition"]})
        test = tests.get(identifier)
        failed = old.get("result") == "fail"
        if not (test or failed):
            continue
        error = f"{identifier}: keep the first-board measurement or record its result with a new source"
        if test and previous_board != current_board and current.get("result") == "pass":
            if restoring or failed:
                raise ValueError(error)
            current.update(status="open", disposition=test["disposition"], text=test["disposition"]["action"])
            current.pop("result")
            current.pop("source", None)
        if current == old:
            continue
        if not failed and current.get("status") == "open" and (current.get("disposition") or {}).get("needs") == "built-board":
            continue
        if (not restoring and current.get("category") == "measurement" and current.get("status") == "resolved"
                and current.get("result") in ("pass", "fail") and (source := (current.get("source") or "").strip())):
            if failed and current["result"] == "pass" and source == old["source"].strip():
                raise ValueError(error)
            if test:
                captures = test.setdefault("captures", {})
                identity = digest(source)
                if current["result"] == "pass" and identity in captures and (failed or captures[identity] != current_board):
                    raise ValueError(error)
                captures.setdefault(identity, current_board)
            continue
        raise ValueError(error)


def deferrals(design: dict) -> list[dict]:
    """Return explicitly assigned, eligible open built-board measurements."""
    rules = engineering.evidence_rules(design)
    records = design.get("evidence", [])
    counts = Counter(record.get("id") for record in records)
    result = []
    for record in records:
        identifier = record.get("id")
        disposition = record.get("disposition") or {}
        if (not isinstance(identifier, str) or counts[identifier] != 1
                or identifier in ALL_REQUIRED_EVIDENCE or identifier.startswith("footprint-")
                or engineering.built_in_review(identifier) is not None
                or record.get("status") != "open" or record.get("category") not in ("task", "measurement")
                or disposition.get("needs") != "built-board"
                or any(not isinstance(disposition.get(key), str) or not disposition[key].strip()
                       or not disposition[key].isprintable() for key in ("responsible", "action", "limit"))
                or any(rule.get("categories") != ["measurement"] for rule in rules if rule["id"] == identifier)):
            continue
        result.append({"id": identifier, **{key: disposition[key] for key in ("responsible", "action", "limit", "risk")
                                            if key in disposition}})
    return result


def check_findings(design: dict, findings: list[dict]) -> list[dict]:
    """Keep all findings except the exact open-record warnings eligible for deferral."""
    eligible = {record["id"] for record in deferrals(design)}
    records = {record["id"]: record for record in design.get("evidence", []) if record.get("id") in eligible}
    assumptions = next((row for row in engineering.validate(design)
                        if row.get("code") == "unverified_assumptions"), None)
    association = assumptions.get("evidence_ids", []) if assumptions else []
    can_defer_assumptions = bool(association) and set(association) <= eligible
    return [finding for finding in findings if not (
        (finding.get("severity") == "warning"
         and finding.get("evidence") in records
         and finding.get("code") == "open_" + records[finding["evidence"]]["category"])
        or (can_defer_assumptions and finding == assumptions)
    )]
