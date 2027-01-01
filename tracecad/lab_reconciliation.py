"""Read-only comparison of release cases with retained Lab results."""

import json
import os
import sqlite3
import zlib
from contextlib import closing

from pydantic import ValidationError

from . import engineering, lab_results
from .sim import qualification, service
from .sim.contracts import (
    SimulationSpec,
    format_qualification_budget_issue,
    qualification_budget_issue,
)

FINISHED_JOB_STATUSES = frozenset({"ready", "partial", "failed"})


def _latest_manufacturing_candidate(project: dict) -> dict | None:
    revision = project["revision"]
    return next((job for job in project.get("jobs", [])
                 if job.get("revision") == revision and job.get("kind") == "manufacturing"), None)


def _manufacturing_job_id(candidate: dict) -> str:
    from .jobs import JOB_ID

    job_id = candidate.get("id")
    if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
        raise ValueError("manufacturing gate metadata is invalid")
    return job_id


def _finished_gate(manufacturing: dict | None) -> dict | None:
    if not isinstance(manufacturing, dict) or manufacturing.get("status") not in FINISHED_JOB_STATUSES:
        return None
    gate = manufacturing.get("gate")
    return gate if isinstance(gate, dict) else None


def _is_policy_permission_error(error: PermissionError) -> bool:
    return error.errno is None and error.filename is None


def latest_manufacturing_gate(store, jobs, name: str, project: dict) -> tuple[dict | None, dict | None]:
    candidate = _latest_manufacturing_candidate(project)
    if candidate is None:
        return None, None
    job_id = _manufacturing_job_id(candidate)
    if jobs is None:
        from .jobs import Jobs

        jobs = Jobs(store)
    try:
        manufacturing = jobs.get(name, job_id)
    except PermissionError as error:
        if _is_policy_permission_error(error):
            raise
        raise ValueError("manufacturing gate metadata is unavailable") from None
    except (OSError, ValueError, TypeError, RecursionError):
        raise ValueError("manufacturing gate metadata is unavailable") from None
    return manufacturing, _finished_gate(manufacturing)


def latest_manufacturing_gate_readonly(store, name: str, project: dict) -> dict | None:
    from .jobs import _historical_sign_off

    candidate = _latest_manufacturing_candidate(project)
    if candidate is None:
        return None
    job_id = _manufacturing_job_id(candidate)
    try:
        directory = store.job_dir(name, job_id)
    except PermissionError as error:
        if _is_policy_permission_error(error):
            raise
        raise ValueError("manufacturing gate metadata is unavailable") from None
    except (OSError, ValueError, TypeError, RecursionError):
        raise ValueError("manufacturing gate metadata is unavailable") from None
    try:
        job = json.loads((directory / "job.json").read_text())
        if not isinstance(job, dict) or job.get("id") != job_id:
            raise ValueError("invalid job metadata")
        return _finished_gate(_historical_sign_off(job))
    except (OSError, ValueError, TypeError, RecursionError):
        raise ValueError("manufacturing gate metadata is unavailable") from None


def _policy_state() -> str:
    if not os.environ.get(qualification.APPROVALS_ENV):
        return "missing"
    try:
        qualification.load_approvals()
    except (ValueError, TypeError, OSError, RecursionError):
        return "invalid"
    return "configured"


def _unretained(store, name: str) -> int:
    path = lab_results.path(store, name)
    if not path.is_file():
        return 0
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='evicted_results'").fetchone():
            return 0
        return db.execute("SELECT COUNT(*) FROM evicted_results").fetchone()[0]


def _changed_benches(store, name: str, design: dict, revision: str) -> list[str]:
    changed = set()
    try:
        inspect_fn = getattr(store, "inspect_readonly", store.inspect)
        project = inspect_fn(name, revision)
        for finding in project.get("findings", []):
            if (finding.get("code") == "release_coverage"
                    and not engineering.accepts(finding, engineering.accepted_records(design))):
                changed.update(finding.get("benches", []))
    except (AttributeError, OSError, ValueError, TypeError, KeyError):
        pass
    try:
        for _, previous, _ in store.designs(name, revision):
            if not previous:
                continue
            if any(row.get("id") == "engineering-review" and row.get("status") == "resolved"
                   and row.get("source") for row in previous.get("evidence", [])):
                changed.update(engineering.reduced_release_coverage(previous, design))
                break
    except (AttributeError, OSError, ValueError, TypeError, KeyError):
        pass
    return sorted(changed)


_APPROVAL_SUMMARY = {
    "missing": "Operator approval policy is not configured.",
    "invalid": "Operator approval policy is invalid or does not match this design.",
    "configured": "No operator approval in the configured policy matches this design revision.",
}
_NO_MATCH = "No operator approval matches this design revision."
# Phrases from the qualification blockers, most specific first. A summary of None means the policy's summary.
_PREREQUISITE_PHRASES = (
    (("without an independent characterization", "name no temperature", "wider than the characterized ones"),
     ("binding-operating-limits", "Packaged model bindings need operating limits and a temperature within the characterized range.",
      "editor", "both")),
    (("without a characterization in the operator's approval",),
     ("operator-characterization", "Operator policy must record independent characterization.", "operator", "production_only")),
    (("a limit or parameter that the model does not have",),
     ("operator-characterization-names", "Operator characterization names a limit or parameter that the model does not have.",
      "operator", "both")),
    (("outside their characterized range",),
     ("model-parameters", "Model parameters leave their characterized range in some run.", "editor", "both")),
    (("warnings differ from the reviewed ones",),
     ("operator-characterization-notes", "Model warnings differ from those the operator reviewed.", "operator", "both")),
    (("approved compiled digests", "approval models must match", "boundary ports must match",
      "operator's approval does not", "effects differ from the reviewed ones"),
     ("operator-approval-scope",
      "The operator approval for this design has stale or incomplete model digests, effects, boundary ports, or compiled digests.",
      "operator", "both")),
    (("no single operator approval matches", "no operator approval matches"), ("operator-approval", None, "operator", "both")),
)


def _prerequisite_kind(cause: str, policy: str) -> tuple[str, str, str, str]:
    text = cause.casefold()
    if "engineering review" in text or "engineering-review" in text:
        return ("engineering-review", "An independent engineering review is required.", "reviewer", "both")
    for phrases, (identifier, summary, actor, applies) in _PREREQUISITE_PHRASES:
        if any(phrase in text for phrase in phrases):
            return identifier, summary or _APPROVAL_SUMMARY[policy], actor, applies
    if "approval" in text or "policy" in text:
        return ("operator-approval", _APPROVAL_SUMMARY["invalid"], "operator", "both")
    if "characteriz" in text:
        return ("model-characterization", "Model characterization needs attention.",
                "operator" if "operator" in text else "editor", "both")
    if "pin the digest" in text or "unpinned" in text:
        return ("unpinned-models", "Model digests must be pinned.", "editor", "both")
    if "without a model" in text or "binding" in text or "bind " in text:
        return ("unbound-parts", "Parts and model bindings must be reconciled.", "editor", "both")
    if any(word in text for word in ("coverage", "assertion", "requirement", "bench")):
        return ("coverage", "Release simulation coverage needs attention.", "editor", "both")
    return ("simulation-prerequisites", "Simulation prerequisites need attention.", "editor", "both")


def _approval_matches(design: dict, policy: str) -> bool:
    if policy != "configured":
        return False
    try:
        return qualification.has_operator_approval(design)
    except (ValueError, TypeError, OSError, RecursionError):
        return False


def _budget_issues_by_bench(design: dict) -> dict[str, tuple[dict, list[str], str]]:
    try:
        spec = SimulationSpec.model_validate(design["simulation_spec"])
    except (ValidationError, ValueError, TypeError, KeyError):
        return {}
    found = {}
    for bench in spec.testbenches:
        issue = qualification_budget_issue(bench.model_dump(exclude_none=True))
        if issue is not None:
            cases = [f"{bench.id}/{corner.id}" for corner in bench.corners] or [f"{bench.id}/{qualification.NOMINAL}"]
            found[bench.id] = (issue, cases, format_qualification_budget_issue(cases, issue))
    return found


def _prerequisites(design: dict, policy: str, skipped: list, names: list[str], *, legacy: bool) -> list[dict]:
    grouped = {}
    budget_issues = _budget_issues_by_bench(design)
    budget_messages = {message for _, _, message in budget_issues.values()}
    try:
        if legacy:
            preflight = qualification._prototype_static(design)[0]
        else:
            report = qualification.preflight(design)
            preflight = report.get("blockers", [])
            budget_messages.update(row.get("message") for row in report.get("oversized_cases", [])
                                   if isinstance(row, dict))
    except (ValueError, TypeError, KeyError, OSError):
        preflight = ["Simulation prerequisites need attention."]
    causes = [(cause, names) for cause in preflight if isinstance(cause, str)]
    if legacy and not _approval_matches(design, policy):
        causes.append((_NO_MATCH, names))
    if legacy:
        causes.extend((row.get("cause", ""), row.get("cases", names)) for row in skipped
                      if isinstance(row, dict) and qualification.NOT_RUN not in str(row.get("cause", "")))
    for cause, affected in causes:
        if isinstance(cause, str) and (cause in budget_messages or any(
                cause.startswith(f"bench {bid}: ")
                and any(tag in cause for tag in ("sample budget exceeded", "step budget exceeded"))
                for bid in budget_issues)):
            continue
        identifier, summary, actor, applies = _prerequisite_kind(str(cause), policy)
        entry = grouped.setdefault(identifier, {"id": identifier, "cause": summary, "cases": [],
                                                "next_actor": actor, "applies_to": applies})
        for case in affected if isinstance(affected, list) else []:
            if case in names and case not in entry["cases"]:
                entry["cases"].append(case)
    if budget_issues:
        affected = {case for _, cases, _ in budget_issues.values() for case in cases}
        messages = [message for _, _, message in budget_issues.values()]
        cause = " ".join(messages)
        if len(cause) > 500 and len(messages) > 1:
            cause = f"{messages[0]} (+{len(messages) - 1} more oversized bench(es))"
        grouped["simulation-output-budget"] = {
            "id": "simulation-output-budget",
            "cause": cause,
            "cases": list(dict.fromkeys(case for case in names if case in affected)),
            "next_actor": "editor", "applies_to": "both",
        }
    for entry in grouped.values():
        entry["case_count"] = len(entry["cases"])
    return list(grouped.values())


def _release_paths(policy: str) -> list[dict]:
    return [
        {"id": "kicad_checks", "label": "KiCad checks", "applies_to": "both",
         "first_article": "Required.", "production": "Required."},
        {"id": "engineering_review", "label": "Engineering review", "applies_to": "both",
         "first_article": "Required for non-deferred items.", "production": "Advisory engineering context."},
        {"id": "built_board_measurements", "label": "Built-board measurements", "applies_to": "production_only",
         "first_article": "Deferred to post-build bench checks with owner approval.", "production": "Not required for package; hardware remains unverified."},
        {"id": "model_characterization", "label": "Model characterization", "applies_to": "both",
         "first_article": "Design operating limits and temperature are required; operator characterization records may be deferred with owner approval and matching operator approval.",
         "production": "Independent characterization is advisory; model and simulation limits still apply."},
        {"id": "operator_approval", "label": "Operator approval", "applies_to": "both",
         "first_article": "A matching operator approval is required.", "production": "No operator approval is needed.",
         "operator_policy_state": policy},
    ]


def _case(store, name: str, design: dict, item: dict, candidates: dict) -> dict:
    bench, corner = item["bench"], item["corner"]
    result = {"bench": bench, "corner": corner, "status": "missing", "result_id": None, "passing_assertions": 0}
    entry = candidates.get((bench, corner))
    if not entry:
        return result
    result["result_id"] = entry["id"]
    settings = {"bench": bench, **({} if item.get("implicit") else {"corner": corner})}
    try:
        case = service.prepare(design, settings)
        _, _, compiled = service._compile_case(case)
        digest = service._hash(compiled)
        models = {ref: model["digest"] for ref, model in compiled["models"].items()}
    except (ValueError, TypeError, KeyError, OSError):
        result.update(status="stale", reason="inputs or model digests changed since run")
        return result
    try:
        report = lab_results.get_result(store, name, entry["id"])["report"]
    except (zlib.error, sqlite3.Error, OSError, ValueError, TypeError, KeyError):
        result.update(status="stale", reason="stored Lab report could not be read")
        return result
    valid = (report.get("compiled_sha256") == digest
             and report.get("models") == models and report.get("engine") == "ngspice")
    if not valid:
        result.update(status="stale", reason="inputs or model digests changed since run")
        return result
    checks = report.get("checks") or []
    if (report.get("status") == "simulated" and isinstance(checks, list) and checks
            and all(isinstance(check, dict) and check.get("status") == "pass" for check in checks)):
        issue = qualification_budget_issue(case.bench)
        result.update(status="matched_pass", passing_assertions=len(checks), allowance_exceeded=bool(case.excess or issue))
        if issue is not None:
            result["reason"] = format_qualification_budget_issue([f"{bench}/{corner}"], issue)
        elif case.excess:
            result["reason"] = str(case.excess)
    else:
        result["status"] = "matched_fail"
    return result


def reconcile_release_simulation(store, name: str, design: dict, revision: str, gate: dict | None = None) -> dict | None:
    """Summarize retained exploratory results without treating them as qualification."""
    if design.get("simulation_spec") is None:
        return None
    policy = _policy_state()
    result = {"revision": revision, "available": False, "lab_results_available": False, "operator_policy_state": policy,
              "qualification_state": "not_run", "qualification_status": "not_run", "qualification_skipped": 0,
              "qualification_failed": 0, "failed_cases": [], "release_cases_total": 0,
              "lab_matched_pass": 0, "lab_matched_fail": 0, "lab_stale": 0, "lab_missing": 0,
              "unretained_results_count": 0, "passing_assertions": 0, "excluded_diagnostics": 0,
              "changed_benches": [], "cases": [], "prerequisites": [], "release_paths": []}
    try:
        spec = SimulationSpec.model_validate(design["simulation_spec"])
    except (ValidationError, ValueError, TypeError):
        return result
    inventory = qualification.inventory(spec)
    names = [f"{item['bench']}/{item['corner']}" for item in inventory]
    if not isinstance(gate, dict) or gate.get("revision") != revision:
        gate = None
    step = next((row for row in (gate or {}).get("steps", []) if row.get("id") == "simulation"), None)
    skipped = step.get("skipped", []) if step else []
    qualification_status = step.get("qualification_status") if step else None
    if qualification_status not in ("pass", "failed", "not_run"):
        qualification_status = (("pass" if step.get("status") == "pass" else "failed")
                                if step and step.get("status") != "skipped" else "not_run")
    ran = qualification_status != "not_run"
    failed = step.get("failed_cases", {}) if step else {}
    result.update(available=True, release_cases_total=len(inventory),
                  qualification_state="ran" if ran else "not_run",
                  qualification_status=qualification_status,
                  qualification_skipped=(len({case for row in skipped if isinstance(row, dict)
                                              for case in row.get("cases", []) if case in names})
                                         if ran else len(inventory)),
                  qualification_failed=failed.get("failed", 0), failed_cases=failed.get("cases", []),
                  changed_benches=_changed_benches(store, name, design, revision),
                  prerequisites=_prerequisites(design, policy, skipped, names,
                                               legacy=bool(gate and gate.get("release") == "first_article")),
                  release_paths=_release_paths(policy))
    try:
        entries = lab_results.list_results(store, name)
        result["unretained_results_count"] = _unretained(store, name)
    except (sqlite3.Error, OSError, ValueError):
        result["available"] = False
        return result
    result["lab_results_available"] = True
    candidates = {}
    for entry in entries:
        if entry.get("revision") != revision:
            continue
        if entry.get("purpose") == "diagnostic":
            result["excluded_diagnostics"] += 1
            continue
        settings = entry.get("settings") or {}
        if (entry.get("purpose") != "release" or entry.get("fault_case")
                or any(key.startswith("gen_") for key in settings)):
            continue
        key = (settings.get("bench"), settings.get("corner", qualification.NOMINAL))
        candidates.setdefault(key, entry)
    for item in inventory:
        case = _case(store, name, design, item, candidates)
        result["cases"].append(case)
        result[f"lab_{case['status']}"] += 1
        result["passing_assertions"] += case["passing_assertions"]
    return result
