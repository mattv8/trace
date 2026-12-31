"""Read-only engineering review of one revision."""

import json
import sqlite3
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from . import engine, engineering, evidence_history
from .fabrication import FIRST_ARTICLE_SUBMISSION, waived_on_bare_board
from .firmware.qualification import release_firmware_summary
from .firmware.service import recorded_qualification
from .lab_reconciliation import reconcile_release_simulation
from .review_handoff import handoff
from .store import reopens
from .worker import report_findings

PROBLEMS = frozenset({"kicad_unavailable", "kicad_command_failed", "missing_output", "invalid_output",
                      "invalid_report", "parity_unavailable", "job_failed", "unknown_job"})
FINISHED = frozenset({"ready", "partial", "failed"})
CHECK = "finding:"
MAX_VIOLATIONS = 50
SHOWN_KEYS = ("severity", "code", "message", "ref", "rule_id", "routed_path", "benches", "pad_spacing")


def _time(job: dict | None) -> str | None:
    """Present stored job times consistently."""
    value = job.get("finished_at") if job else None
    if isinstance(value, (float, int)):
        try:
            return datetime.fromtimestamp(value, UTC).isoformat()
        except (ValueError, OverflowError, OSError):
            return None
    return value if isinstance(value, str) else None


def _violation_details(findings: list[dict]) -> list[dict]:
    """Group repeated violations and bound them, errors first."""
    counts = Counter((finding["severity"], finding["code"], finding["message"]) for finding in findings)
    ordered = sorted(counts.items(), key=lambda entry: entry[0][0] != "error")
    return [{"severity": severity, "code": code, "message": message, "count": count}
            for (severity, code, message), count in ordered[:MAX_VIOLATIONS]]


def _kicad(jobs, name: str, job: dict | None) -> tuple[dict, list[dict]]:
    """Count only complete reports; otherwise leave violations with the job findings."""
    result = {"state": "unknown", "erc": None, "drc": None, "parity": None, "violations": None,
              "problems": [], "job_id": job.get("id") if job else None, "finished_at": _time(job)}
    if not job:
        return result, []
    if isinstance(job.get("termination"), dict):
        result["termination"] = job["termination"]
    findings = job.get("findings", [])
    result["problems"] = [finding["message"] for finding in findings if finding.get("code") in PROBLEMS]
    violations = []
    try:
        erc = json.loads(jobs.file(name, job["id"], "erc.json").read_text())
        drc = json.loads(jobs.file(name, job["id"], "drc.json").read_text())
        sheets = erc["sheets"]
        if not isinstance(sheets, list) or not sheets or any(
            not isinstance(sheet, dict) or not isinstance(sheet.get("violations"), list) for sheet in sheets
        ):
            raise ValueError("invalid ERC report")
        for key in ("violations", "unconnected_items", "schematic_parity"):
            if not isinstance(drc[key], list):
                raise TypeError("invalid DRC report")
        def actionable(report):
            return [row for row in report_findings(report) if row["severity"] != "info"]

        erc_findings = actionable(erc)
        drc_findings = actionable({key: value for key, value in drc.items() if key != "schematic_parity"})
        parity_findings = actionable({"schematic_parity": drc["schematic_parity"]})
        violations = erc_findings + drc_findings + parity_findings
        if not any(finding.get("code") in {"parity_unavailable", "invalid_report"} for finding in findings):
            result.update(state="findings" if violations else "clean", erc=len(erc_findings), drc=len(drc_findings),
                          parity=len(parity_findings),
                          violations={"erc": _violation_details(erc_findings), "drc": _violation_details(drc_findings),
                                      "parity": _violation_details(parity_findings)})
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        pass
    if result["state"] == "unknown" and not result["problems"]:
        result["problems"].append("The last run has no complete ERC, DRC and schematic parity report.")
    return result, violations if result["state"] != "unknown" else []


def _key(finding: dict) -> tuple:
    """Identify one occurrence when removing repeated findings. Routed-path rules stay apart by their IDs."""
    ref = finding.get("ref")
    if finding.get("code") == "physical_only_evidence":
        ref = finding.get("evidence") or ref
    return finding.get("severity"), finding.get("code"), finding.get("message"), ref, finding.get("rule_id")


def _check_identifier(finding: dict) -> str:
    """The group that owns a finding no record explains: one per code, or per routed-path rule."""
    rule_id = finding.get("rule_id")
    return f"{CHECK}{finding['code']}:{rule_id}" if isinstance(rule_id, str) and rule_id else CHECK + finding["code"]


def _gate(job: dict | None) -> dict | None:
    """Ignore malformed gates rather than treating them as a release decision."""
    gate = job.get("gate") if job else None
    return gate if isinstance(gate, dict) else None


def _stored_findings(project: dict) -> list[dict]:
    """Recover record ownership from current checks for older stored findings."""
    stored = [dict(row) for row in project["findings"]]
    design = project["design"]
    try:
        current = engine.review_findings({**design, "evidence": design.get("evidence") or []})
    except (KeyError, TypeError, ValueError):
        current = []
    old_codes = defaultdict(list)
    new_codes = defaultdict(list)
    for row in stored:
        old_codes[row.get("code")].append(row)
    for row in current:
        new_codes[row.get("code")].append(row)
    for code, rows in old_codes.items():
        matches = new_codes[code]
        if len(rows) == len(matches):
            for row, match in zip(rows, matches, strict=True):
                if "evidence" not in row and match.get("evidence"):
                    row["evidence"] = match["evidence"]
                    if code == "physical_only_evidence" and row.get("ref") == row["evidence"]:
                        row.pop("ref")
    return stored


def _job_findings(project: dict, job: dict | None, violations: list[dict]) -> list[dict]:
    """Keep only findings that are neither repeats nor counted KiCad violations."""
    if not job:
        return []
    excluded = Counter(_key(finding) for finding in violations)
    if job.get("kind") == "manufacturing":
        excluded.update(_key(finding) for finding in project["findings"])
        excluded.update(_key({"severity": "warning", **blocker}) for blocker in (_gate(job) or {}).get("blockers", [])
                        if blocker.get("step") != "checks")
    findings = []
    for row in job.get("findings", []):
        if row.get("code") in PROBLEMS | {"review_required"}:
            continue
        key = _key(row)
        if excluded[key]:
            excluded[key] -= 1
        else:
            findings.append(dict(row))
    return findings


def _pad_spacing_findings(project: dict, jobs: list[dict]) -> list[dict]:
    """The result of the latest job that checked pad spacing, also when it found nothing; else what the revision stored."""
    checked = next((job for job in jobs if job.get("pad_spacing_checked")), project)
    return [dict(row) for row in checked["findings"] if row.get("code") == engineering.PAD_SPACING_CODE]


def _owners(finding: dict, rules: list[engineering.RuleState]) -> list[str]:
    """Associate each finding with the records that can explain it."""
    if finding.get("evidence"):
        return [finding["evidence"]]
    settled = engineering.settled_by(finding)
    if settled:
        return [settled]
    if finding.get("code") == "unverified_assumptions":
        ids = list(dict.fromkeys(rule.id for rule in rules if rule.is_unverified))
        if ids:
            return ids
    return [_check_identifier(finding)]


def _categories(rules: list[engineering.RuleState], builtin: engineering.BuiltInReview | None,
                required: list[dict]) -> list[str] | None:
    """Intersect all category constraints without losing their order."""
    groups = [set(rule.categories) for rule in rules]
    if builtin and builtin.categories is not None:
        groups.append(set(builtin.categories))
    groups.extend(set(row["categories"]) for row in required if row.get("categories") is not None)
    if not groups:
        return None
    common = set.intersection(*groups)
    order = [category for rule in rules for category in rule.categories]
    order += list(builtin.categories or ()) if builtin else []
    order += [category for row in required for category in row.get("categories") or []]
    return list(dict.fromkeys(category for category in order if category in common))


@dataclass(frozen=True)
class _RecordReview:
    """The facts needed to describe one record without deciding its gate."""

    identifier: str
    record: dict | None
    rules: list[engineering.RuleState]
    required: list[dict]
    findings: list[dict]
    history: evidence_history.Resolution | None
    complete: bool
    accepted: set[str]
    ruled: set[str]
    profile_rule: dict | None = None
    profile_evaluated: bool = False
    own_rule_ids: frozenset[str] = frozenset()
    model_rule_ids: frozenset[str] = frozenset()

    @property
    def is_check(self) -> bool:
        """Whether this stands for the findings of a check that no record can close."""
        return self.identifier.startswith(CHECK)

    def categories(self) -> list[str] | None:
        """Give the categories permitted by every applicable requirement."""
        if self.is_check:
            return []
        profile = [self.profile_rule] if not self.profile_evaluated and self.profile_rule else []
        return _categories(self.rules, engineering.built_in_review(self.identifier), [*self.required, *profile])

    def label(self) -> str:
        """Prefer the rule's description, retaining finding codes verbatim."""
        if self.is_check:
            return self.identifier.removeprefix(CHECK)
        builtin = engineering.built_in_review(self.identifier)
        label = (self.rules[0].about if self.rules else None) or next(
            (row.get("about") for row in self.required if row.get("about")), None)
        label = label or (builtin.about if builtin else self.identifier.replace("-", " "))
        return label[0].upper() + label[1:] if label else self.identifier

    def shown_findings(self) -> list[dict]:
        """Keep each finding and whether its warning was accepted."""
        return [{**{key: finding[key] for key in SHOWN_KEYS if key in finding},
                 "accepted": engineering.accepts(finding, self.accepted)} for finding in self.findings]

    def refusal(self, categories: list[str] | None, findings: list[dict]) -> str | None:
        """Explain why a resolved record does not yet close the item."""
        if not self.record or self.record.get("status") != "resolved":
            return None
        if self.record.get("result") == "fail":
            return "the measurement failed"
        if self.identifier.startswith(engineering.FOOTPRINT_PREFIX) and not (
            isinstance(self.record.get("source"), str) and self.record["source"].strip()
        ):
            return "a source is required"
        if categories is not None and self.record.get("category") not in categories:
            return engineering.category_refusal(categories)
        rule_refusal = next((rule.refusal for rule in self.rules if rule.refusal), None)
        if rule_refusal:
            return rule_refusal
        if any(not row.get("satisfied") for row in self.required):
            return "the release package does not accept it"
        if any(not finding["accepted"] for finding in findings):
            return "the finding is still there"
        return None

    def why(self, refusal: str | None) -> str | None:
        """Distinguish missing, reopened and refused records."""
        if self.is_check:
            return "finding"
        if not self.record:
            return "missing"
        if self.record.get("status") != "resolved":
            return "reopened" if self.history else "not_resolved"
        return "refused" if refusal else None

    def limits(self) -> dict | None:
        """Expose the tightest measurement limits in force."""
        voltages = [rule.max_voltage_v for rule in self.rules if rule.max_voltage_v is not None]
        currents = [rule.max_current_a for rule in self.rules if rule.max_current_a is not None]
        if not voltages and not currents:
            return None
        return {"max_voltage_v": min(voltages) if voltages else None,
                "max_current_a": min(currents) if currents else None}

    def item(self) -> dict:
        """Assemble the public record and its recorded action."""
        categories = self.categories()
        findings = self.shown_findings()
        refusal = self.refusal(categories, findings)
        why = self.why(refusal)
        record = self.record
        builtin = engineering.built_in_review(self.identifier)
        sources = []
        if self.identifier in self.own_rule_ids:
            sources.append("project_rule")
        if self.identifier in self.model_rule_ids:
            sources.append("circuit_model")
        if builtin and builtin.categories is not None:
            sources.append("built_in")
        if any(row.get("categories") is not None for row in self.required) or (
            not self.profile_evaluated and self.profile_rule and self.profile_rule.get("categories") is not None
        ):
            sources.append("profile")
        project_required = any(rule.required for rule in self.rules)
        return {"id": self.identifier, "label": self.label(), "state": "open" if why else "resolved", "why": why,
                "refusal": refusal if why == "refused" else None,
                "resolution": asdict(self.history) if self.history else None, "history_complete": self.complete,
                "accepts": categories, "limits": self.limits(),
                "reopens": not self.is_check and reopens(self.identifier, self.ruled),
                "required": bool(project_required or self.required), "project_required": project_required,
                "profile_required": bool(self.required) if self.profile_evaluated else None,
                "accepts_sources": sources, "disposition": record.get("disposition") if record and why else None,
                "findings": findings,
                "record": ({**{key: record.get(key) for key in ("category", "text", "source")},
                            **({"result": record["result"]} if record.get("result") is not None else {})}
                           if record else None)}


def _items(project: dict, findings: list[dict], gate: dict | None,
           histories: dict[str, evidence_history.Resolution], complete: bool) -> list[dict]:
    """Join records, their governing rules and the findings they explain."""
    design = project["design"]
    records = {record["id"]: record for record in design.get("evidence", [])}
    rules = engineering.rule_states(design)
    required = gate.get("required_evidence", []) if gate else []
    profile_evaluated = gate is not None and "required_evidence" in gate
    if profile_evaluated:
        profile_evidence = {}
    else:
        from . import fabrication

        profile_evidence = {row["id"]: row for row in fabrication.required_evidence(design)}
    own_rule_ids = frozenset(row["id"] for row in ((design.get("rules") or {}).get("evidence") or [])
                             if isinstance(row, dict) and isinstance(row.get("id"), str))
    model_rule_ids = frozenset(rule.id for rule in rules if rule.origin == engineering.CIRCUIT_MODEL_RULE)
    owners = defaultdict(list)
    for finding in findings:
        for identifier in _owners(finding, rules):
            owners[identifier].append(finding)
    footprints = {component["footprint"].removeprefix("Project:")
                  for component in design.get("components", [])
                  if isinstance(component.get("footprint"), str) and component["footprint"].startswith("Project:")}
    identifiers = list(records)
    for identifier in [*owners, *(rule.id for rule in rules if rule.is_unverified or rule.refusal or rule.id in own_rule_ids),
                       *(row["id"] for row in required),
                       *(engineering.FOOTPRINT_PREFIX + name for name in sorted(footprints))]:
        if not identifier.startswith(CHECK) and identifier not in identifiers:
            identifiers.append(identifier)
    identifiers.extend(identifier for identifier in owners if identifier.startswith(CHECK))
    identifiers = [identifier for identifier in identifiers if not waived_on_bare_board(design, identifier)]
    accepted = engineering.accepted_records(design)
    ruled = engineering.reopened_ids(design)
    items = [_RecordReview(identifier, records.get(identifier), [rule for rule in rules if rule.id == identifier],
                           [row for row in required if row["id"] == identifier], owners[identifier],
                           histories.get(identifier), complete, accepted, ruled, profile_evidence.get(identifier),
                           profile_evaluated, own_rule_ids, model_rule_ids).item()
             for identifier in identifiers]
    for item in items:
        name = item["id"].removeprefix(engineering.FOOTPRINT_PREFIX)
        if item["id"].startswith(engineering.FOOTPRINT_PREFIX) and name in footprints:
            source = design.get("project_footprints", {}).get(name, {}).get("source")
            if source:
                item["footprint_source"] = source
    return items


def _package(store, name: str, revision: str, job: dict | None, items: list[dict], violations: list[dict]) -> dict:
    """Keep every release blocker not already visible in open items or KiCad counts."""
    try:
        design = store.inspect(name, revision)["design"]
        summary = release_firmware_summary(recorded_qualification(store, name, design, revision))
        firmware = summary["status"] if summary["valid"] else None
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        firmware = None
    result = {"state": "not_run", "output": None, "firmware": firmware, "steps": [], "blockers": [],
              "job_id": job.get("id") if job else None, "finished_at": _time(job)}
    if not job:
        return result
    if job.get("status") in {"queued", "running"}:
        result["state"] = "running"
        return result
    gate = _gate(job)
    if gate is None:
        result.update(state="unknown", blockers=[{"step": "Package", "message": "The finished run has no release gate."}])
        return result
    result["state"] = "eligible" if gate.get("status") == "eligible" else "blocked"
    if "actions" in gate:
        result["actions"] = list(gate.get("actions", []))
    if "advisories" in gate:
        result["advisories"] = list(gate.get("advisories", []))
        result["advisory_actions"] = list(gate.get("advisory_actions", []))
    files = gate.get("submission_files") or []
    first_article = gate.get("release") == "first_article" or FIRST_ARTICLE_SUBMISSION in files
    result["output"] = ("first article" if first_article else "submission") if files else (
        "review only" if gate.get("review_files") else None)
    result["steps"] = [{key: step.get(key, "") for key in ("id", "label", "status", "detail")}
                       for step in gate.get("steps", [])]
    labels = {step["id"]: step["label"] for step in result["steps"]}
    open_ids = {item["id"] for item in items if item["state"] == "open"}
    shown = Counter(_key({**finding, **({"evidence": item["id"]}
                                        if finding.get("code") == "physical_only_evidence" else {})})
                    for item in items if item["state"] == "open"
                    for finding in item["findings"] if not finding["accepted"])
    shown.update(_key(finding) for finding in violations)
    for blocker in gate.get("blockers", []):
        if blocker.get("code") == engineering.PAD_SPACING_CODE and engineering.settled_by(
            {"severity": "warning", **blocker}
        ) in open_ids:
            continue
        if "release_decisions" not in gate and blocker.get("step") == "checks":
            key = _key(blocker)
            if shown[key]:
                shown[key] -= 1
                continue
        elif "release_decisions" not in gate and blocker.get("evidence") in open_ids:
            continue
        raw_step = blocker.get("step", "")
        label = labels.get(raw_step, raw_step)
        result["blockers"].append({"step": label, "message": blocker["message"], "raw_step": raw_step})
    if "required_evidence" not in gate:
        result["blockers"].append({"step": "Package",
                                   "message": "Build the package again. This run does not say which records it requires."})
    return result


def read(store, jobs, name: str, revision: str | None = None) -> dict:
    """Join current findings and qualification evidence without changing them."""
    project = store.inspect(name, revision)
    revision = project["revision"]
    same_revision = [job for job in project["jobs"] if job.get("revision") == revision]
    finished = next((job for job in same_revision if job.get("status") in FINISHED), None)
    manufacturing = next((job for job in same_revision if job.get("kind") == "manufacturing"), None)
    kicad, violations = _kicad(jobs, name, finished)
    findings = _stored_findings(project) + _job_findings(project, finished, violations)
    findings = [row for row in findings if row.get("code") != engineering.PAD_SPACING_CODE]
    findings.extend(_pad_spacing_findings(project, same_revision))
    manufacturing = jobs.get(name, manufacturing["id"]) if manufacturing else None
    gate = _gate(manufacturing) if manufacturing and manufacturing.get("status") in FINISHED else None
    histories, complete = evidence_history.resolutions(store.designs(name, revision))
    items = _items(project, findings, gate, histories, complete)
    package = _package(store, name, revision, manufacturing, items, violations)
    result = {"revision": revision, "kicad": kicad, "items": items, "package": package}
    reconciliation = reconcile_release_simulation(store, name, project["design"], revision, gate)
    if reconciliation is not None:
        result["simulation_reconciliation"] = reconciliation
        package["simulation_reconciliation"] = reconciliation
    result["handoff"] = handoff(project["name"], result)
    return result
