"""The list that the project owner signs off: what a package run found, one point for each cause."""

import re

from . import engineering
from .pcbway import required_evidence

# A check or an export that did not run, or whose result is of no use. Nobody can accept what nobody knows.
PROBLEMS = frozenset({
    "kicad_unavailable", "kicad_command_failed", "missing_output", "invalid_output", "invalid_report",
    "parity_unavailable", "simulation_parity_unavailable", "job_failed", "unknown_job",
})
KINDS = ("broken", "error", "record", "built_board", "simulation", "firmware", "warning")
_CHECK_KINDS = ("error", "simulation", "firmware", "warning")
_INTERNAL_ID = re.compile(r" \[[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\]", re.IGNORECASE)


def finding_kind(finding: dict) -> str:
    """The kind of a finding that no record explains."""
    if finding.get("severity") != "error":
        return "warning"
    return "broken" if finding.get("code") in PROBLEMS else "error"


def _explaining_records(blocker: dict, rules: list[engineering.RuleState], records: dict[str, dict]) -> list[str]:
    if blocker.get("kind") not in (*_CHECK_KINDS, "record"):
        return []
    settled = None if blocker.get("evidence") else engineering.settled_by(blocker)
    if settled is not None and settled not in records:
        return []
    return engineering.explaining_records(blocker, rules)


def _is_about_the_record_itself(blocker: dict) -> bool:
    """Whether the blocker only says that a record is open or missing, which its point says already."""
    return (blocker["kind"] == "record" or blocker["code"] == "unverified_assumptions"
            or (bool(blocker.get("evidence")) and blocker["code"].startswith("open_")))


def _message(blocker: dict) -> str:
    return _INTERNAL_ID.sub("", blocker["message"])


def _refusal(record: dict, rules: list[engineering.RuleState], topic: dict | None) -> str | None:
    """Why a resolved record does not count."""
    if record.get("status") != "resolved":
        return None
    stated = next((rule.refusal for rule in rules if rule.id == record["id"] and rule.refusal), None)
    if stated:
        return stated
    builtin = engineering.built_in_review(record["id"])
    categories = (topic and topic["categories"]) or (builtin and builtin.categories)
    if categories and record.get("category") not in categories:
        return engineering.category_refusal(categories)
    if not (record.get("source") or "").strip():
        return "a source is required"
    return None if (record.get("text") or "").strip() else "it has no text"


def _benches(blockers: list[dict]) -> list[str]:
    """The release benches that a coverage warning names, in the order they were found."""
    names = (bench for blocker in blockers for bench in blocker.get("benches") or []
             if isinstance(bench, str) and bench.strip())
    return list(dict.fromkeys(names))


def _record_point(identifier: str, title: str, record: dict, blockers: list[dict], refusal: str | None) -> dict:
    disposition = record.get("disposition") if record.get("status") == "open" else None
    disposition = disposition or {}
    risk = disposition.get("risk")
    findings = [_message(blocker) for blocker in blockers if not _is_about_the_record_itself(blocker)]
    if refusal:
        findings.append(f"The record is resolved, but it does not count: {refusal}.")
    point = {
        "kind": "built_board" if disposition.get("needs") == "built-board" else "record",
        "record": identifier, "title": title, "risk": risk, "action": disposition.get("action"),
        "responsible": disposition.get("responsible"), "limit": disposition.get("limit"),
        "findings": list(dict.fromkeys(findings)),
        "signable": bool(risk and risk.strip()),
    }
    benches = _benches(blockers)
    if benches:
        point["benches"] = benches
    return point


def _check_point(blocker: dict) -> dict:
    kind = blocker.get("kind")
    kind = kind if kind in _CHECK_KINDS else "broken"
    point = {"kind": kind, "code": blocker["code"], "message": _message(blocker),
             "names": list(blocker.get("names", [])), "ref": blocker.get("ref"), "count": 1,
             "signable": kind != "broken"}
    if isinstance(blocker.get("rule_id"), str) and blocker["rule_id"]:
        point["rule_id"] = blocker["rule_id"]
    benches = _benches([blocker])
    if benches:
        point["benches"] = benches
    return point


def points_by_step(design: dict, blockers: list[dict]) -> list[tuple[dict, set[str]]]:
    """The points of these blockers, the worst kind first, each with the steps that found it. No blocker gets lost."""
    records = {entry["id"]: entry for entry in design.get("evidence", [])}
    rules = engineering.rule_states(design)
    explained: dict[str, list[dict]] = {}
    checks: dict[tuple, tuple[dict, set[str]]] = {}
    for blocker in blockers:
        identifiers = _explaining_records(blocker, rules, records)
        for identifier in identifiers:
            explained.setdefault(identifier, []).append(blocker)
        if identifiers:
            continue
        point = _check_point(blocker)
        identity = (point["kind"], point["code"], point["message"], tuple(point["names"]), point["ref"],
                    point.get("rule_id"), tuple(point.get("benches", ())))
        same, steps = checks.setdefault(identity, ({**point, "count": 0}, set()))
        same["count"] += 1
        steps.add(blocker["step"])
    required = {topic["id"]: topic for topic in required_evidence(design)}
    points = [*checks.values()]
    for identifier, found in explained.items():
        record = records.get(identifier, {})
        title = engineering.record_title(identifier, rules, [*required.values()])
        refusal = _refusal(record, rules, required.get(identifier))
        points.append((_record_point(identifier, title, record, found, refusal), {blocker["step"] for blocker in found}))
    return sorted(points, key=lambda item: KINDS.index(item[0]["kind"]))
