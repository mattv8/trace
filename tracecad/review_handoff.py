"""A portable, plain-language summary of one engineering review."""

import re
from datetime import UTC, datetime

GROUPS = {
    "built-board": "Needs the built board",
    "measurement": "Needs a measurement",
    "vendor": "Needs a manufacturer answer",
    "owner": "Needs the project owner",
    "review": "Needs a reviewer",
    "design": "Needs a design change",
    "software": "Needs a software change",
    "unassigned": "Not assigned",
}
OTHER = {
    "routing": "routing", "simulation_spec": "simulation", "simulation": "simulation",
    "width": "board size", "height": "board size", "layers": "layers", "constraints": "constraints",
    "rules": "rules", "schematic_groups": "schematic groups", "autoroute": "automatic routing",
    "non_programmable": "chips without firmware", "silkscreen": "labels", "fabrication": "manufacturing target",
}
FIRMWARE = {
    "pass": "pass, emulated", "exception": "pass with exceptions", "fail": "failed",
    "skipped": "not run or not complete (optional)",
}
HEADLINE_LENGTH = 240
KICAD_CHECKS = {"erc": "ERC", "drc": "DRC", "parity": "Schematic parity"}
SHOWN_VIOLATIONS = 12


def _text(value: object) -> str:
    return re.sub(r"<(?=[^\W\d_]|[/!?])", "&lt;", " ".join(str(value).split()))


def _list(values: list[str]) -> str:
    shown = [_text(value) for value in values[:12]]
    if len(values) > 12:
        shown.append(f"and {len(values) - 12} more")
    if len(shown) < 2:
        return "".join(shown)
    if shown[-1].startswith("and "):
        return ", ".join(shown)
    return ", ".join(shown[:-1]) + " and " + shown[-1]


def _changes(changes: dict) -> str:
    parts = []
    for key, verb in (("added", "were added"), ("removed", "were removed"), ("changed", "changed")):
        values = changes.get(key, [])
        if values:
            if len(values) == 1:
                verb = verb.replace("were ", "was ")
            parts.append(f"{_list(values)} {verb}")
    other = list(dict.fromkeys(OTHER.get(key, key.replace("_", " ")) for key in changes.get("other", [])))
    if other:
        parts.append("also " + _list(other))
    if parts:
        return "since then " + ", ".join(parts)
    if changes.get("generated"):
        return "since then only the generated KiCad files changed"
    return "the design has not changed since then"


def _job(data: dict) -> str:
    if not data.get("job_id"):
        return ""
    detail = f"job `{_text(data['job_id'])[:12]}`"
    if data.get("finished_at"):
        try:
            date = datetime.fromisoformat(data["finished_at"])
            detail += ", " + date.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
        except (TypeError, ValueError):
            pass
    return f" ({detail})"


def _history_groups(items: list[dict], prefix: str) -> list[str]:
    groups: list[tuple[dict, list[str]]] = []
    for item in items:
        resolution = item.get("resolution")
        if not resolution:
            continue
        for existing, identifiers in groups:
            if existing["revision"] == resolution["revision"] and existing["changes"] == resolution["changes"]:
                identifiers.append(item["id"])
                break
        else:
            groups.append((resolution, [item["id"]]))
    result = []
    for resolution, identifiers in groups:
        names = ", ".join(f"`{_text(identifier)}`" for identifier in identifiers)
        changes = _changes(resolution["changes"])
        result.append(f"{prefix} `{_text(resolution['revision'])[:12]}`: {names}. {changes[0].upper() + changes[1:]}.")
    return result


def _headline(item: dict) -> str:
    """The first sentence of the record, as the page shows it; the label without a record."""
    text = _text((item.get("record") or {}).get("text") or "")
    sentence = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0] or _text(item.get("label") or item["id"])
    if len(sentence) <= HEADLINE_LENGTH:
        return sentence
    return sentence[:HEADLINE_LENGTH - 1].rsplit(" ", 1)[0] + "…"


def _item(item: dict) -> str:
    identifier = _text(item["id"])
    disposition = item.get("disposition")
    why = item.get("why")
    line = f"- `{identifier.removeprefix('finding:')}`"
    if disposition:
        line += f" ({_text(disposition['responsible'])}): {_text(disposition['action']).rstrip('.')}"
        if disposition.get("limit"):
            line += f". Limit: {_text(disposition['limit']).rstrip('.')}"
        if disposition.get("risk"):
            line += f". Risk: {_text(disposition['risk']).rstrip('.')}"
    elif identifier.startswith("finding:"):
        findings = item.get("findings", [])
        line += f": {len(findings)} finding{'s' if len(findings) != 1 else ''}"
        if findings:
            line += f". {_text(findings[0]['message'])}"
    else:
        # A reopened record still has the text it was resolved with, which would read as if it were settled.
        line += f"{' (reopened)' if why == 'reopened' else ''}: {_headline(item)}"
    if why == "missing":
        line = line.rstrip(".") + ". No record yet"
    elif why == "refused":
        line = line.rstrip(".") + f". The record does not count: {_text(item.get('refusal') or 'not accepted')}"
    if item.get("footprint_source"):
        line = line.rstrip(".") + f". Drawing source: {_text(item['footprint_source'])}"
    failed = (item.get("record") or {}).get("result") == "fail"
    if (disposition or {}).get("needs") == "built-board" or failed:
        line = line.rstrip(".") + ". A sourced physical measurement with explicit pass/fail and a passing result is required"
        if failed:
            line += ". Use a new source after the failure"
        limits = item.get("limits") or {}
        values = [f"{limits[key]} {unit}" for key, unit in (("max_voltage_v", "V"), ("max_current_a", "A"))
                  if limits.get(key) is not None]
        if values:
            line += ". It must be within " + " and ".join(values)
        categories = item.get("accepts")
        if categories == []:
            line += ". No record can close this; change the design and run the checks again"
        elif categories is not None and "measurement" not in categories:
            line += ". The rule also requires " + _list(categories)
    if item.get("project_required") is True and item.get("profile_required") is None:
        line = line.rstrip(".") + ". Required by project rule (package profile not evaluated yet)"
    return line if line.endswith("…") else line.rstrip(".") + "."


def _violations(kicad: dict) -> list[str]:
    """List the violations behind each non-zero KiCad count."""
    lines = []
    for check, label in KICAD_CHECKS.items():
        shown = kicad["violations"][check][:SHOWN_VIOLATIONS]
        for row in shown:
            repeated = f" ({row['count']} times)" if row["count"] > 1 else ""
            lines.append(f"  - {label} {_text(row['severity'])} `{_text(row['code'])}`: {_text(row['message'])}{repeated}")
        hidden = kicad[check] - sum(row["count"] for row in shown)
        if hidden:
            lines.append(f"  - {label}: and {hidden} more")
    return lines


def _blocker(row: dict) -> str:
    step = _text(row["step"])
    message = _text(row["message"])
    for prefix in (f"{_text(row.get('raw_step', ''))}: ", f"{step}: "):
        if message.casefold().startswith(prefix.casefold()):
            message = message[len(prefix):]
            break
    return f"- {step}: {message}"


def handoff(name: str, review: dict) -> str:
    """Describe checks, open work and release blockers without treating design text as Markdown."""
    kicad = review["kicad"]
    package = review["package"]
    lines = [f"# Engineering review: {_text(name)}", "", f"Revision `{_text(review['revision'])}`", "",
             "## Checks on this revision"]
    problems = kicad.get("problems", [])
    if kicad["state"] == "unknown":
        checks = "unknown" if kicad.get("job_id") or problems else "not run on this revision"
    else:
        checks = f"ERC {kicad['erc']}, DRC {kicad['drc']}, schematic parity {kicad['parity']}"
    lines.append(f"- KiCad: {checks}{_job(kicad)}" + (f". {_text(problems[0])}" if problems else ""))
    if reconciliation := review.get("simulation_reconciliation"):
        if reconciliation.get("available") and reconciliation.get("lab_results_available"):
            lines.append(f"- Lab release cases: {reconciliation['lab_matched_pass']}/{reconciliation['release_cases_total']} matched passes; "
                         f"{reconciliation['lab_stale']} stale, {reconciliation['lab_missing']} missing.")
        else:
            lines.append("- Lab release comparison unavailable.")
        lines.append(f"- Simulation qualification: {_text(reconciliation['qualification_state']).replace('_', ' ')}; "
                     f"{reconciliation['qualification_skipped']} skipped, {reconciliation['qualification_failed']} failed.")
    if kicad["state"] == "findings" and kicad.get("violations"):
        lines.extend(_violations(kicad))
    lines.append(f"- Firmware qualification: {FIRMWARE.get(package.get('firmware'), 'not known')}")
    output = f", {_text(package['output'])}" if package.get("output") else ""
    lines.append(f"- Package: {_text(package['state']).replace('_', ' ')}{output}{_job(package)}")
    opened = [item for item in review["items"] if item["state"] == "open"]
    resolved = [item for item in review["items"] if item["state"] == "resolved"]
    unassigned = sum(not item.get("disposition") and not item["id"].startswith("finding:") for item in opened)
    lines.extend(["", f"## Open: {len(opened)}, {unassigned} without a recorded action"])
    lines.extend(_history_groups([item for item in opened if item.get("why") == "reopened"], "Reopened, last resolved in"))
    for group, heading in GROUPS.items():
        members = [item for item in opened if (
            "design" if item["id"].startswith("finding:") else (item.get("disposition") or {}).get("needs", "unassigned")
        ) == group]
        if members:
            lines.extend(["", f"### {heading}", *(_item(item) for item in members)])
    if any(not item.get("history_complete", True) for item in review["items"]):
        lines.extend(["", "Part of the history could not be read, so an earlier resolution may be missing here."])
    lines.extend(["", f"## Resolved: {len(resolved)}"])
    changed = [item for item in resolved if item.get("resolution") and
               any(item["resolution"]["changes"].get(key) for key in ("added", "removed", "changed", "other", "generated"))]
    if changed:
        lines.extend(["Resolved before the design changed; check that they still hold:",
                      *_history_groups(changed, "Resolved in")])
    measurements = [item for item in resolved if (item.get("record") or {}).get("category") == "measurement"]
    if measurements:
        lines.append("Measurements to check against their source:")
        for item in measurements:
            record = item["record"]
            lines.append(f"- `{_text(item['id'])}`: {_text(record['text'])}. Source: {_text(record.get('source') or 'none')}")
    blockers = package.get("blockers", [])
    if blockers:
        lines.extend(["", "## Release blockers", *(_blocker(row) for row in blockers)])
    lines.extend(["", "Simulated and emulated results are not measurements. Trace places no orders."])
    return "\n".join(lines)
