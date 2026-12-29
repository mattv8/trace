"""Conservative identification of work that requires the first built board."""

import json
from collections import Counter
from pathlib import Path

from . import engineering
from .pcbway import REQUIRED_EVIDENCE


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


def require_measurement_outcomes(previous: dict, updated: dict, *, restoring: bool = False) -> None:
    """A snapshot replacement cannot make an outstanding first-board test disappear."""
    entries = {item["id"]: item for item in updated.get("evidence", [])}
    for old in previous.get("evidence", []):
        pending = (old.get("disposition") or {}).get("needs") == "built-board"
        failed = old.get("result") == "fail"
        if not (pending or failed):
            continue
        current = entries.get(old["id"], {})
        if current == old:
            continue
        if pending and current.get("status") == "open" and (current.get("disposition") or {}).get("needs") == "built-board":
            continue
        if (not restoring and current.get("category") == "measurement" and current.get("status") == "resolved"
                and current.get("result") in ("pass", "fail") and (current.get("source") or "").strip()
                and (not failed or current.get("result") == "fail" or current["source"].strip() != old["source"].strip())):
            continue
        raise ValueError(f"{old['id']}: keep the first-board measurement or record its result with a new source")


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
                or identifier in REQUIRED_EVIDENCE or identifier.startswith("footprint-")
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
