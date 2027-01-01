"""General simulation tools shared by MCP and the CLI.

Inputs and outputs are plain JSON values. Rejected requests raise ValueError with one
bounded line. Solver text, local paths and private model internals never leave this module.
"""

import copy
import functools
import hashlib
import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from . import generator, models
from .contracts import CHARGE_METRICS, Binding, Contract, Identifier, SimulationSpec

if TYPE_CHECKING:
    from ..lab import Run

MAX_RECORD_BYTES = 256 * 1024
REVISION = re.compile(r"[0-9a-f]{32}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
PROJECT = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
PRIVATE_PREFIX = "private-"
ABSOLUTE = re.compile(r"(^|\s)/\S+")  # A bare " / " is division, not a path.
DENIED_KEYS = frozenset(
    {
        "deck",
        "spice",
        "vectors",
        "path",
        "paths",
        "file",
        "files",
        "stdout",
        "stderr",
        "traceback",
        "registry",
        "raw",
        "capture",
        "values",
        "command",
        "argv",
    }
)
SUMMARY_KEYS = (
    "status",
    "engine",
    "version",
    "axis",
    "settings",
    "generator",
    "checks",
    "diagnostics",
    "coverage",
    "bench_elements",
    "bench_elements_note",
    "limitations",
    "waveform_sha256",
    "compiled_sha256",
    "purpose",
    "diagnostic_suite_digest",
    "device_loading",
    "probe_summaries",
    "stress_advisories",
    "campaign_case",
    "truncated_sections",
)
ADVISORY_KEYS = ("ref", "model", "regime", "steady_value", "peak_value", "unit", "rating")
TRUNCATABLE_KEYS = ("device_provenance", "bench_elements", "bench_elements_note", "diagnostics", "limitations")
ADVISORY_RANK = {"exceeded": 0, "insufficient_data": 1, "within_limit": 2}
THINNED_DISPLAY_NOTE = "Display samples reduced"
PROVENANCE_KEYS = ("model", "version", "digest", "mpn", "footprint", "pins", "source", "verified")  # No limitation text.
COMPACT_PROVENANCE_KEYS = ("model", "version", "digest", "mpn", "verified")


class Settings(Contract):
    bench: Identifier
    corner: Identifier | None = None


def _public(function):
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except ValueError as error:
            text = " ".join(
                ABSOLUTE.sub(
                    lambda match: match.group(1) + "[path]", str(error)
                ).split()
            )
            raise ValueError(text[:200] or "invalid simulation request") from None

    return wrapper


def _safe(value):
    if isinstance(value, dict):
        return {
            str(key): _safe(item)
            for key, item in value.items()
            if str(key) not in DENIED_KEYS
        }
    if isinstance(value, list):
        return [_safe(item) for item in value]
    if isinstance(value, str):
        return ABSOLUTE.sub(lambda match: match.group(1) + "[path]", value)[:1000]
    return value


def _safe_report(report: dict) -> dict:
    """The generator keeps its text: it holds net and pad names of the design, and a net may start with a slash."""
    kept = {"generator": report["generator"]} if "generator" in report else {}
    return {**_safe(report), **kept}


def _revision(value) -> str:
    if not isinstance(value, str) or not REVISION.fullmatch(value):
        raise ValueError("invalid revision")
    return value


def _project_name(value) -> str:
    if not isinstance(value, str) or not PROJECT.fullmatch(value):
        raise ValueError("invalid project name")
    return value


def _inspect_readonly(store, name, revision=None):
    inspect = getattr(store, "inspect_readonly", store.inspect)
    return inspect(name, revision)


def _select(store, name, revision):
    project = _inspect_readonly(store, name, revision)
    return project["revision"], project["design"]


def _settings(settings) -> dict:
    if not isinstance(settings, dict):
        raise ValueError("settings must be an object with bench")  # noqa: TRY004 - invalid request input
    generated = {key: value for key, value in settings.items() if key in generator.KEYS}
    for key, value in generated.items():
        if not isinstance(value, (str, int, float)):
            raise ValueError(f"{key} must be a number or text")  # noqa: TRY004 - invalid request input
    declared = {key: value for key, value in settings.items() if key not in generated}
    return {**Settings.model_validate(declared).model_dump(exclude_none=True), **generated}


def _reject_private(model, hosted: bool) -> None:
    if hosted and isinstance(model, str) and model.startswith(PRIVATE_PREFIX):
        raise ValueError("private models are unavailable on hosted projects")


def check_private(design: dict, hosted: bool) -> None:
    """Refuse private model bindings for hosted callers; also used by legacy lab tools."""
    if not hosted:
        return
    spec = design.get("simulation_spec")
    bindings = spec.get("bindings", {}) if isinstance(spec, dict) else {}
    for binding in bindings.values() if isinstance(bindings, dict) else []:
        _reject_private(
            binding.get("model") if isinstance(binding, dict) else None, hosted
        )


def _component(design: dict, ref) -> dict:
    for component in design.get("components", []):
        if isinstance(ref, str) and component.get("ref") == ref:
            if component.get("assembly") == "board-only":
                raise ValueError(f"{ref}: board-only features cannot have model bindings")
            return component
    raise ValueError("unknown component reference")


def _current_spec(design: dict) -> dict:
    current = design.get("simulation_spec")
    return (
        copy.deepcopy(current)
        if isinstance(current, dict)
        else {"version": 1, "ground": "GND"}
    )


def _model_summary(manifest: dict) -> dict:
    return _safe(manifest)


def _summary(record: dict) -> dict:
    summary = {key: record[key] for key in SUMMARY_KEYS if key in record}
    summary["traces"] = [
        trace["name"]
        for trace in record.get("traces", [])
        if isinstance(trace, dict) and "name" in trace
    ]
    summary["points"] = len(record["x"]) if isinstance(record.get("x"), list) else 0
    return summary


def _bounded_provenance(provenance, keys=PROVENANCE_KEYS) -> dict | None:
    """Select public packaged device details without limitation text."""
    if not isinstance(provenance, dict):
        return None
    filtered = {
        ref: {key: item[key] for key in keys if key in item}
        for ref, item in provenance.items()
        if isinstance(item, dict)
        and not item.get("private")
        and not (isinstance(item.get("model"), str) and item["model"].startswith(PRIVATE_PREFIX))
    }
    return filtered or None


def _canonical_bytes(record: dict) -> bytes:
    return (json.dumps(record, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _with_bounded_provenance(record: dict, raw_provenance) -> dict:
    full = _bounded_provenance(raw_provenance, PROVENANCE_KEYS)
    if not full:
        return record
    candidate = {**record, "device_provenance": full}
    if len(_canonical_bytes(candidate)) <= MAX_RECORD_BYTES:
        return candidate
    compact = {ref: {key: item[key] for key in COMPACT_PROVENANCE_KEYS if key in item}
               for ref, item in full.items()}
    candidate = {**record, "device_provenance": compact}
    if len(_canonical_bytes(candidate)) <= MAX_RECORD_BYTES:
        return candidate
    return record


def _results(store) -> Path:
    return Path(store.root) / "simulation-results"


def _persist(store, name: str, revision: str, record: dict) -> str:
    body = _canonical_bytes(record)
    if len(body) > MAX_RECORD_BYTES:
        raise ValueError("simulation result is too large to store")
    digest = hashlib.sha256(body).hexdigest()
    directory = _results(store) / _project_name(name) / _revision(revision)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / f"{digest}.json"
    if not path.exists():
        descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".result-")
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(body)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    return digest


def _save_spec(store, name: str, design: dict, spec: dict, expected: str) -> str:
    checked = SimulationSpec.model_validate(spec).model_dump(
        mode="json", exclude_none=True
    )
    return store.save({**design, "simulation_spec": checked}, expected)["revision"]


@_public
def capabilities() -> dict:
    from . import service

    # Schema-bearing output keeps its property names and $ref pointers; only JSON-safety is enforced.
    report = service.capabilities()
    json.dumps(report, allow_nan=False)
    return report


@_public
def inspect_design(
    store, name: str, revision: str | None = None, *, hosted: bool = False
) -> dict:
    from . import qualification, service

    project = _inspect_readonly(store, name, revision)
    selected, design = project["revision"], project["design"]
    check_private(design, hosted)
    if not isinstance(design.get("simulation_spec"), dict):
        return {
            "revision": selected,
            "benches": [],
            "models": [],
            "backends": [],
            "diagnostics": [
                {
                    "code": "simulation_spec_missing",
                    "message": "No simulation_spec. Apply one with testbench_apply.",
                }
            ],
        }
    from ..lab_reconciliation import (
        latest_manufacturing_gate_readonly,
        reconcile_release_simulation,
    )

    gate = latest_manufacturing_gate_readonly(store, name, project)
    report = {**_safe(service.inspect_design(design, **_companion(store, name, selected))), "qualification": qualification.preflight(design), "revision": selected}
    return {**report, "reconciliation": _safe(reconcile_release_simulation(store, name, design, selected, gate))}


def _companion(store, name: str, revision: str) -> dict:
    """The diagnostic suite of a revision, read only. Its digest pins the snapshot that is judged; none means release only."""
    from . import diagnostic_suite

    suite = diagnostic_suite.current(store, name, revision, recover=False)
    if suite["digest"] is None:
        return {}
    return {"diagnostic_spec": suite["spec"], "diagnostic_suite_digest": suite["digest"]}


@_public
def compile_design(
    store, name: str, revision: str | None, settings, *, hosted: bool = False
) -> dict:
    from . import service

    selected, design = _select(store, name, revision)
    check_private(design, hosted)
    request = _settings(settings)
    if not isinstance(design.get("simulation_spec"), dict):
        raise ValueError(  # noqa: TRY004 - invalid request input
            "simulation_spec is required before compile; apply one with testbench_apply"
        )
    report = _safe_report(service.compile_report(design, request, **_companion(store, name, selected)))
    return {**report, "revision": selected, "settings": request}


@_public
def submission(store, name: str, revision: str | None, settings, *, hosted: bool = False, max_seconds=None) -> "Run":
    """Check a request of simulation_submit and pin its revision."""
    from ..lab import Run

    selected, design = _select(store, name, revision)
    check_private(design, hosted)
    return Run(revision=selected, settings=_settings(settings), max_seconds=max_seconds)


LOADING_KEEP = 32


def _bounded_loading(record: dict) -> dict:
    """When the record would exceed MAX_RECORD_BYTES, keep the overloads first and at most LOADING_KEEP entries.

    A record too large even then drops device_loading whole, so the result is still stored and keeps its id."""
    entries = record.get("device_loading")
    if not isinstance(entries, list) or len(_canonical_bytes(record)) <= MAX_RECORD_BYTES:
        return record
    ordered = sorted(entries, key=lambda entry: not (isinstance(entry, dict) and entry.get("regime") == "above_continuous"))
    kept = ordered[:LOADING_KEEP]
    trimmed = {**record, "device_loading": kept, "device_loading_omitted": len(entries) - len(kept)}
    if len(_canonical_bytes(trimmed)) > MAX_RECORD_BYTES:
        trimmed = {**record, "device_loading": [], "device_loading_omitted": len(entries)}
    return trimmed


def _probe_fallback(report: dict) -> list[dict] | None:
    """Probe summaries of a report that predates them. The full waveform of the raw report is needed for these.

    A report whose display samples were thinned keeps only part of its waveform, so its peaks are not reported."""
    from . import evaluation

    if any(isinstance(text, str) and THINNED_DISPLAY_NOTE in text for text in report.get("limitations") or ()):
        return None
    try:
        return evaluation.summarize_probes({"solver": {}}, report)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        return None


def _strip_requirement_text(checks, requirements: dict):
    if not isinstance(checks, list):
        return checks
    return [
        {key: value for key, value in check.items() if key != "requirement_text"}
        if isinstance(check, dict) and check.get("requirement") in requirements else check
        for check in checks
    ]


def _advisory_rank(item) -> int:
    return ADVISORY_RANK.get(item.get("status"), 3) if isinstance(item, dict) else 3


def _keep_fitting_prefix(candidate: dict, key: str, items: list, fits) -> None:
    """Keep the longest prefix of items that fits; drop the key when not even one item fits."""
    low, high, kept = 0, len(items) - 1, 0
    while low <= high:
        middle = (low + high) // 2
        candidate[key] = items[:middle]
        if fits(candidate):
            kept, low = middle, middle + 1
        else:
            high = middle - 1
    if kept:
        candidate[key] = items[:kept]
    else:
        del candidate[key]


def _fit_summary_budget(record: dict, limit_bytes: int) -> dict:
    """Drop optional sections, then trim advisories and probes, until the canonical record fits.

    Every trimmed section is named in truncated_sections, so a reader knows the record is partial."""
    def fits(candidate: dict) -> bool:
        return len(_canonical_bytes(candidate)) <= limit_bytes

    if fits(record):
        return record
    candidate = dict(record)
    truncated: list[str] = []

    def mark(section: str) -> None:
        truncated.append(section)
        candidate["truncated_sections"] = list(truncated)

    for key in TRUNCATABLE_KEYS:
        if key in candidate:
            del candidate[key]
            mark(key)
            if fits(candidate):
                return candidate
    advisories = candidate.get("stress_advisories")
    if isinstance(advisories, list) and advisories:
        mark("stress_advisories")
        _keep_fitting_prefix(candidate, "stress_advisories", sorted(advisories, key=_advisory_rank), fits)
        if fits(candidate):
            return candidate
    probes = candidate.get("probe_summaries")
    if isinstance(probes, list) and probes:
        mark("probe_summaries")
        _keep_fitting_prefix(candidate, "probe_summaries", probes, fits)
    return candidate


def build_campaign_summary(
    design: dict, revision: str, settings: dict, report: dict, *, lab_result: str | None, campaign_id: str
) -> tuple[dict | None, str | None]:
    """The bounded, waveform-free summary of one campaign case, kept durably with the case.

    Returns (None, None) when it cannot fit within the ledger's limit."""
    from . import campaign_ledger

    safe_report = _safe_report(report)
    summary = _summary(safe_report)
    if "probe_summaries" not in summary and isinstance(report.get("x"), list) and isinstance(report.get("traces"), list):
        probes = _probe_fallback(report)
        if probes is not None:
            summary["probe_summaries"] = probes
    requirements = (design.get("simulation_spec") or {}).get("requirements") or {}
    if "checks" in summary:
        summary["checks"] = _strip_requirement_text(summary["checks"], requirements)
    compact = {**summary, "revision": revision, "settings": settings, "lab_result": lab_result, "campaign_id": campaign_id}
    compact = _with_bounded_provenance(compact, safe_report.get("device_provenance"))
    fitted = _fit_summary_budget(compact, campaign_ledger.MAX_SUMMARY_BYTES)
    if len(_canonical_bytes(fitted)) > campaign_ledger.MAX_SUMMARY_BYTES:
        return None, None
    return fitted, hashlib.sha256(_canonical_bytes(fitted)).hexdigest()


def _enrich_requirements(record: dict, design: dict, result_id: str) -> dict:
    """Add the requirement text that stored checks omit, then name the record by its id."""
    requirements = (design.get("simulation_spec") or {}).get("requirements", {})
    checks = record.get("checks")
    if isinstance(checks, list):
        record = {
            **record,
            "checks": [
                {**check, "requirement_text": _safe(requirements[check["requirement"]])}
                if isinstance(check, dict) and "requirement_text" not in check
                and check.get("requirement") in requirements else check
                for check in checks
            ],
        }
    return {**record, "lab_result": record.get("lab_result"), "id": result_id}


def _campaign_db(store, name: str) -> Path | None:
    """The campaign ledger of a project if it exists. Reading never creates a folder or a database."""
    if not hasattr(store, "evidence_dir"):
        return None
    path = store.evidence_dir(name).parent / "campaigns.sqlite3"
    return path if path.is_file() else None


@_public
def persist_submission(store, name: str, revision: str, settings: dict, report: dict, *, lab_result: str | None = None) -> dict:
    """Store the bounded record of a submitted run for read_result and compare. Repeating it changes nothing.

    Both ways of ending a run pass the same stored report, so the record is byte-identical. `lab_result` is None unless
    the Lab result is stored."""
    safe_report = _safe_report(report)
    summary = _summary(safe_report)
    record = {**summary, "revision": revision, "settings": settings, "lab_result": lab_result}
    design = _inspect_readonly(store, name, revision)["design"]
    requirements = (design.get("simulation_spec") or {}).get("requirements", {})
    compact = {**record}
    if "checks" in record:
        compact["checks"] = _strip_requirement_text(record["checks"], requirements)
    compact = _bounded_loading(compact)
    compact = _with_bounded_provenance(compact, safe_report.get("device_provenance"))
    stored = _fit_summary_budget(compact, MAX_RECORD_BYTES)
    return {**_returned_record(record, stored), "id": _persist(store, name, revision, stored)}


def _returned_record(record: dict, stored: dict) -> dict:
    """The stored record's fields, with checks that keep their requirement text as the record has them."""
    kept = {key: value for key, value in record.items() if key == "checks" or key in stored}
    return {**kept, **{key: value for key, value in stored.items() if key != "checks"}}


@_public
def read_result(
    store, name: str, result_id: str, revision: str | None = None, *, hosted: bool = False
) -> dict:
    if not isinstance(result_id, str) or not DIGEST.fullmatch(result_id):
        raise ValueError("invalid result id")
    project = _inspect_readonly(store, name, revision)
    check_private(project["design"], hosted)
    selected = project["revision"]
    path = _results(store) / _project_name(name) / selected / f"{result_id}.json"
    try:
        body = path.read_bytes()
    except FileNotFoundError:
        return _read_unstored(store, name, result_id, project)
    if len(body) > MAX_RECORD_BYTES or hashlib.sha256(body).hexdigest() != result_id:
        raise ValueError("simulation result is invalid")
    record = json.loads(body)
    if not isinstance(record, dict) or record.get("revision") != selected:
        raise ValueError("simulation result is invalid")
    return _enrich_requirements(record, project["design"], result_id)


def _read_unstored(store, name: str, result_id: str, project: dict) -> dict:
    """A result that is not in the record store: a campaign case, a Lab result, or none of them."""
    from .. import lab_results

    selected = project["revision"]
    results = _results(store) / _project_name(name)
    if next(results.glob(f"*/{result_id}.json"), None) is not None:
        raise ValueError("simulation result belongs to another revision")
    if (db_path := _campaign_db(store, name)) is not None:
        from . import campaign_ledger

        case = campaign_ledger.read_case_by_result(db_path, result_id)
        if case is not None:
            if case["revision"] != selected:
                raise ValueError("simulation result belongs to another revision")
            if isinstance(case["summary"], dict):
                return _enrich_requirements(case["summary"], project["design"], result_id)
            return _enrich_requirements(
                _synthesized_case(store, name, project, case, result_id), project["design"], result_id
            )
    if hasattr(store, "evidence_dir"):
        if lab_results.was_evicted(store, name, result_id):
            raise ValueError("simulation result was evicted from retention history")
        try:
            summary = lab_results.get_summary(store, name, result_id)
        except lab_results.ResultNotFound:
            pass
        else:
            if summary["revision"] != selected:
                raise ValueError("simulation result belongs to another revision")
            raise ValueError("Lab result id is not a stored submission or campaign summary; run simulation_submit")
    raise ValueError("simulation result not found")


def _synthesized_case(store, name: str, project: dict, case: dict, result_id: str) -> dict:
    """The summary of a case that finished before summaries were kept, from its Lab result if that is still stored."""
    from .. import lab_results

    try:
        stored = lab_results.get_result(store, name, result_id)
    except FileNotFoundError:
        if lab_results.was_evicted(store, name, result_id):
            raise ValueError("simulation result was evicted from retention history") from None
        raise ValueError("campaign case summary is not retrievable") from None
    summary, _ = build_campaign_summary(
        project["design"], project["revision"], case["case"], stored["report"],
        lab_result=result_id, campaign_id=case["campaign_id"],
    )
    if summary is None:
        raise ValueError("campaign case summary is not retrievable")
    return summary


def _checks(record: dict) -> dict:
    return {
        check["name"]: check.get("status")
        for check in record.get("checks", [])
        if isinstance(check, dict) and "name" in check
    }


def _spec_of(store, name: str, record: dict) -> dict:
    """The benches a record was judged with: the pinned diagnostic snapshot, or else the design of its revision."""
    from . import diagnostic_suite

    if record.get("purpose") == "diagnostic" and record.get("diagnostic_suite_digest"):
        try:
            snapshot = diagnostic_suite.get_snapshot(store, name, record["diagnostic_suite_digest"], recover=False)
        except FileNotFoundError:
            raise ValueError("diagnostic suite snapshot not found") from None
        if snapshot.get("revision") != record["revision"]:
            raise ValueError("diagnostic suite snapshot does not match revision")
        return snapshot["spec"]
    design = _inspect_readonly(store, name, record["revision"])["design"]
    return design.get("simulation_spec") or {}


def _baselines(store, name: str, record: dict) -> dict:
    from . import campaign_ledger

    spec = _spec_of(store, name, record)
    benches = list(spec.get("testbenches", []))
    if isinstance(record.get("campaign_id"), str) and (db_path := _campaign_db(store, name)) is not None:
        manifest = campaign_ledger.read_manifest_readonly(db_path, record["campaign_id"])
        benches += (manifest or {}).get("extra_benches", [])
    settings = record.get("settings") or {}
    bench = next((item for item in benches if item["id"] == settings.get("bench")), {})
    requirements = spec.get("requirements", {})
    return {
        item["id"]: {
            **{key: item.get(key) for key in (
                "requirement", "metric", "probe", "minimum", "maximum", "threshold",
                "start", "stop", "at", "reference", "effect",
            )},
            "reference_threshold": item.get("reference_threshold", item.get("threshold")) if item["metric"] == "delay"
                                   else item.get("reference_threshold"),
            "direction": item.get("direction", "rising"),
            "positive_direction": item.get("positive_direction") or "forward"
                                  if item.get("metric") in CHARGE_METRICS else None,
            "reference_direction": item.get("reference_direction", "rising"),
            "requirement_text": requirements.get(item.get("requirement")),
            "assumed": item.get("requirement") in (spec.get("assumed_requirements") or []),
        }
        for item in bench.get("assertions", [])
    }


def _measurements(record: dict) -> dict:
    return {
        check["name"]: check
        for check in record.get("checks", [])
        if isinstance(check, dict) and isinstance(check.get("name"), str)
    }


def _delta(left, right):
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
           for value in (left, right)):
        return None
    result = right - left
    return result if math.isfinite(result) else None


def _advisories(record: dict) -> list[dict]:
    return [
        {key: entry.get(key) for key in ADVISORY_KEYS}
        for entry in record.get("device_loading") or []
        if isinstance(entry, dict) and entry.get("regime") == "above_continuous"
    ]


def _loading_advisory_context(left: dict, right: dict) -> dict:
    """Overloads that either side reports, so a check that still passes is not read as unchanged. Absent when neither does."""
    before, after = _advisories(left), _advisories(right)
    return {"loading_advisories": {"before": before, "after": after}} if before or after else {}


def _side(result_id: str, record: dict) -> dict:
    """What compare names of one side. The purpose and suite digest show which benches were judged."""
    return {
        "id": result_id,
        "revision": record["revision"],
        "status": record.get("status"),
        "settings": record.get("settings", {}),
        "purpose": record.get("purpose"),
        "diagnostic_suite_digest": record.get("diagnostic_suite_digest"),
    }


@_public
def compare(
    store,
    name: str,
    before: str,
    after: str,
    before_revision: str | None = None,
    after_revision: str | None = None,
    *,
    hosted: bool = False,
) -> dict:
    left = read_result(store, name, before, before_revision, hosted=hosted)
    right = read_result(store, name, after, after_revision, hosted=hosted)
    left_checks, right_checks = _checks(left), _checks(right)
    left_baselines = _baselines(store, name, left)
    right_baselines = _baselines(store, name, right)
    left_measurements, right_measurements = _measurements(left), _measurements(right)
    baselines = []
    deltas = []
    for check in sorted(set(left_baselines) | set(right_baselines)):
        left_base, right_base = left_baselines.get(check), right_baselines.get(check)
        if left_base is None or right_base is None:
            baselines.append({"name": check, "fields": ["added" if left_base is None else "removed"]})
            continue
        fields = [field for field in left_base if left_base[field] != right_base[field]]
        if fields:
            baselines.append({"name": check, "fields": fields})
            continue
        first, second = left_measurements.get(check, {}), right_measurements.get(check, {})
        unit = first.get("unit")
        if not isinstance(unit, str) or unit != second.get("unit"):
            continue
        values = {f"{field}_delta": _delta(first.get(field), second.get(field)) for field in ("value", "margin")}
        values = {key: value for key, value in values.items() if value is not None}
        if values:
            deltas.append({"name": check, "unit": unit, **values})
    changed = [
        {
            "name": check,
            "before": left_checks.get(check),
            "after": right_checks.get(check),
        }
        for check in sorted(set(left_checks) | set(right_checks))
        if left_checks.get(check) != right_checks.get(check)
    ]
    return {
        "before": _side(before, left),
        "after": _side(after, right),
        "same_waveform": bool(left.get("waveform_sha256"))
        and left.get("waveform_sha256") == right.get("waveform_sha256"),
        "changed_checks": changed,
        "changed_baselines": baselines,
        "measurement_deltas": deltas,
        **_loading_advisory_context(left, right),
    }


@_public
def qualify(
    store, name: str, revision: str | None = None, *, hosted: bool = False
) -> dict:
    from ..jobs import Jobs

    selected, design = _select(store, name, revision)
    check_private(design, hosted)
    if not isinstance(design.get("simulation_spec"), dict):
        raise ValueError("simulation_spec is required before qualification")  # noqa: TRY004 - invalid request input
    job = Jobs(store).submit(name, selected, "manufacturing")
    return {
        "job": {
            "id": job["id"],
            "kind": job["kind"],
            "revision": job["revision"],
            "status": job["status"],
        },
        "next_step": "Follow job_status for this revision. The manufacturing gate decides "
        "qualification; this call records no evidence.",
    }


@_public
def model_search(query: str, *, hosted: bool = False) -> list[dict]:
    return [
        _model_summary(item)
        for item in models.search(query)
        if not (hosted and item.get("private"))
    ]


def _bound_model(store, name, ref, revision, digest, hosted: bool) -> dict:
    """The model a project binds to one component at a revision, at the release that binding pinned."""
    if store is None or not isinstance(name, str) or not isinstance(ref, str) or not ref.strip():
        raise ValueError("project name and component ref are required")
    if digest is not None:
        raise ValueError("digest cannot be combined with project name and ref; project lookup uses the revision's saved binding")
    _project_name(name)
    project = _inspect_readonly(store, name, revision)
    check_private(project["design"], hosted)
    binding = ((project["design"].get("simulation_spec") or {}).get("bindings") or {}).get(ref)
    if not isinstance(binding, dict):
        raise ValueError(f"no simulation binding for {ref}")  # noqa: TRY004 - unknown component reference
    _reject_private(binding.get("model"), hosted)
    pinned = binding.get("digest")
    manifest = models.inspect_pinned(binding["model"], digest=pinned)
    if hosted and manifest.get("private"):
        raise ValueError("private models are unavailable on hosted projects")
    facts = {
        "project": name,
        "revision": project["revision"],
        "ref": ref,
        "pinned": bool(pinned),
        "digest": pinned,
        "manufacturer": binding.get("manufacturer"),
        "pin_map": binding.get("pin_map"),
        "parameter_overrides": binding.get("parameters", {}),
        "operating_limits": binding.get("operating_limits", {}),
    }
    return _model_summary({**manifest, "binding": facts})


@_public
def model_inspect(
    model: str | None = None,
    *,
    digest: str | None = None,
    store=None,
    name: str | None = None,
    revision: str | None = None,
    ref: str | None = None,
    hosted: bool = False,
) -> dict:
    """Inspect a model by ID, optionally at one released digest, or the model bound to a project's component."""
    if name is not None or ref is not None or revision is not None:
        if model is not None:
            raise ValueError("specify either model (with optional digest) or project name and ref, not both")
        return _bound_model(store, name, ref, revision, digest, hosted)
    if not isinstance(model, str) or not model:
        raise ValueError("model ID or project name and ref is required")
    _reject_private(model, hosted)
    manifest = models.inspect_pinned(model, digest=digest)
    if hosted and manifest.get("private"):
        raise ValueError("private models are unavailable on hosted projects")
    return _model_summary(manifest)


@_public
def model_bind(
    store, name: str, expected: str, ref: str, binding, *, hosted: bool = False
) -> dict:
    _revision(expected)
    _, design = _select(store, name, expected)
    check_private(design, hosted)
    component = _component(design, ref)
    parsed = Binding.model_validate(binding).model_dump(mode="json", exclude_none=True)
    _reject_private(parsed["model"], hosted)
    manifest = models.resolve(component, parsed)
    spec = _current_spec(design)
    spec.setdefault("bindings", {})[ref] = {**parsed, "digest": manifest["digest"]}
    if parsed["model"] != "port" and isinstance(spec.get("boundary_refs"), list):
        remaining = [item for item in spec["boundary_refs"] if item != ref]
        if remaining:
            spec["boundary_refs"] = remaining
        else:
            spec.pop("boundary_refs", None)
    revision = _save_spec(store, name, design, spec, expected)
    return {
        "revision": revision,
        "ref": ref,
        "model": manifest["id"],
        "digest": manifest["digest"],
    }


@_public
def testbench_apply(
    store, name: str, expected: str, spec, *, hosted: bool = False
) -> dict:
    _revision(expected)
    checked = SimulationSpec.model_validate(spec).model_dump(
        mode="json", exclude_none=True
    )
    _, design = _select(store, name, expected)
    pinned = {}
    for ref, binding in checked["bindings"].items():
        _reject_private(binding["model"], hosted)
        manifest = models.resolve(_component(design, ref), binding)
        pinned[ref] = {**binding, "digest": manifest["digest"]}
    checked["bindings"] = pinned
    revision = _save_spec(store, name, design, checked, expected)
    return {
        "revision": revision,
        "bindings": sorted(pinned),
        "testbenches": [bench["id"] for bench in checked["testbenches"]],
    }
