"""Fail-closed qualification of general simulation specs.

A design qualifies only with an operator-held approval that names its exact
design digest, locked model digests, reviewed model effects, explicit boundary
refs, ordered compiled digests and the solver version. The approvals file is
read-only for agents and is never a project file. Only analog ngspice runs
qualify.
"""

import importlib
import json
import math
import os
import re
import stat
from pathlib import Path

from pydantic import ValidationError

from .. import engineering
from ..qualification import design_digest
from . import models
from .contracts import SimulationSpec, excess

APPROVALS_ENV = "TRACE_SIM_APPROVALS"
APPROVALS_MAX_BYTES = 256 * 1024
APPROVALS_MAX_ITEMS = 64
MAX_CHECKS = 256
MAX_RUNS = 32
NOMINAL = "nominal"
SOLVER_ENGINE = "ngspice"
ANALOG_ANALYSES = frozenset({"op", "dc", "tran", "ac"})
UNSUPPORTED_KINDS = frozenset({"digital", "mixed", "firmware", *models.DEVICES})
PASSIVE_MODELS = frozenset({"resistor", "capacitor", "inductor"})
PORT_MODEL = "port"
APPROVAL_KEYS = frozenset({
    "design_sha256", "reviewer", "source", "models", "effects",
    "boundary_refs", "compiled_sha256", "solver_version",
})
_DIGEST = re.compile(r"[0-9a-f]{64}")
_REF = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_LIMITATION = "Simulation is not physical validation or a manufacturing safety certification."


def _digest(value: object) -> bool:
    return isinstance(value, str) and bool(_DIGEST.fullmatch(value))


def _text(value: object, limit: int) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def _finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _unique_refs(value: object) -> list[str]:
    # Validate every item before any set() so nested non-strings are rejected, not raised as TypeError.
    if not isinstance(value, list) or not all(isinstance(ref, str) and _REF.fullmatch(ref) for ref in value):
        raise ValueError("reference list is invalid")
    if len(set(value)) != len(value):
        raise ValueError("reference list is invalid")
    return list(value)


def _approval(item: object) -> dict:
    if not isinstance(item, dict) or set(item) != APPROVAL_KEYS:
        raise ValueError("approval has unexpected fields")
    models_map, effects = item["models"], item["effects"]
    if not _digest(item["design_sha256"]) or not _text(item["reviewer"], 200) or not _text(item["source"], 500):
        raise ValueError("approval identity is invalid")
    if not _text(item["solver_version"], 200) or not isinstance(models_map, dict) or not isinstance(effects, dict):
        raise ValueError("approval scope is invalid")
    if not models_map or set(models_map) != set(effects):
        raise ValueError("approval must list each model with its reviewed effects")
    for ref, digest in models_map.items():
        if not isinstance(ref, str) or not _REF.fullmatch(ref) or not _digest(digest):
            raise ValueError("approved model digest is invalid")
        scope = effects[ref]
        if not isinstance(scope, list) or not all(_text(e, 64) for e in scope):
            raise ValueError("reviewed effects are invalid")
        if len(set(scope)) != len(scope):
            raise ValueError("reviewed effects are invalid")
    compiled = item["compiled_sha256"]
    if not isinstance(compiled, list) or not compiled or not all(_digest(d) for d in compiled):
        raise ValueError("compiled digests are invalid")
    return {
        "design_sha256": item["design_sha256"], "reviewer": item["reviewer"], "source": item["source"],
        "models": dict(models_map), "effects": {ref: list(scope) for ref, scope in effects.items()},
        "boundary_refs": _unique_refs(item["boundary_refs"]), "compiled_sha256": list(compiled),
        "solver_version": item["solver_version"],
    }


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def load_approvals() -> list[dict]:
    """Read the operator-only policy. Missing, malformed or symlinked policy raises ValueError."""
    raw = os.environ.get(APPROVALS_ENV)
    if not raw:
        raise ValueError("approval policy is not configured")
    path = Path(raw)
    try:
        info = path.lstat()
    except OSError:
        raise ValueError("approval policy is unavailable") from None
    if not path.is_absolute() or not stat.S_ISREG(info.st_mode):
        raise ValueError("approval policy must be an absolute regular file, not a symlink")
    if info.st_mode & 0o022:
        raise ValueError("approval policy must not be writable by group or others")
    if info.st_size > APPROVALS_MAX_BYTES:
        raise ValueError("approval policy is too large")
    if _inside(path, Path.cwd()):
        raise ValueError("approval policy must live outside the project directory")
    trace_home = os.environ.get("TRACE_HOME", ".trace")
    if _inside(path, Path(trace_home)):
        raise ValueError("approval policy must live outside TRACE_HOME")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("approval policy is not valid JSON") from None
    if not isinstance(data, list) or len(data) > APPROVALS_MAX_ITEMS:
        raise ValueError("approval policy must be a bounded list")
    return [_approval(item) for item in data]


def inventory(spec: SimulationSpec) -> list[dict]:
    """Every run the spec requires, derived from the spec alone."""
    runs = []
    for bench in spec.testbenches:
        if not bench.corners:
            runs.append({"bench": bench.id, "corner": NOMINAL, "implicit": True})
        runs.extend({"bench": bench.id, "corner": corner.id, "implicit": False} for corner in bench.corners)
    return runs


def _settings(item: dict) -> dict:
    return {"bench": item["bench"]} if item["implicit"] else {"bench": item["bench"], "corner": item["corner"]}


def _key(settings: object) -> tuple[str, str] | None:
    if not isinstance(settings, dict) or not isinstance(settings.get("bench"), str):
        return None
    corner = settings.get("corner", NOMINAL)
    return (settings["bench"], corner) if isinstance(corner, str) else None


def _service():
    return importlib.import_module(f"{__package__}.service")


def _compiled_digest(design: dict, settings: dict) -> str | None:
    try:
        digest = _service().compile_report(design, settings).get("compiled_sha256")
    except Exception:  # noqa: BLE001 - an unavailable compile is an unapproved compile
        return None
    return digest if _digest(digest) else None


def _model_reasons(ref: str, binding, components: dict, approval: dict) -> list[str]:
    component = components.get(ref)
    if component is None:
        return [f"binding {ref} has no component"]
    try:
        manifest = models.resolve(component, binding.model_dump(mode="json", exclude_none=True))
        effects = set(manifest.get("effects") or [])
    except (ValueError, TypeError, KeyError, OSError):
        return [f"model {ref} could not be resolved"]
    reasons = []
    if manifest.get("private") or manifest.get("kind") in UNSUPPORTED_KINDS:
        reasons.append(f"model {ref} is private or unsupported for qualification")
    if binding.digest is None or binding.digest.lower() != manifest.get("digest"):
        reasons.append(f"binding {ref} digest does not match the model manifest")
    if ref not in approval["models"] or approval["models"][ref] != manifest.get("digest"):
        reasons.append(f"model {ref} digest is not approved")
    if ref not in approval["effects"] or effects != set(approval["effects"][ref]):
        reasons.append(f"model {ref} effects do not match the reviewed effects")
    return reasons


def _exploratory_reasons(spec: SimulationSpec) -> list[str]:
    """Bench inputs that serve exploration and never carry a manufacturing decision."""
    reasons = [f"bench {bench.id} does not record its whole transient" for bench in spec.testbenches
               if bench.solver is not None and bench.solver.record_from_s]
    reasons.extend(f"bench {bench.id} drives pins with an exploratory pad model"
                   for bench in spec.testbenches if bench.pads)
    return reasons


def _override_reasons(spec: SimulationSpec) -> list[str]:
    """Passive values come from the BOM; no binding or corner may override them."""
    passive = {ref for ref, binding in spec.bindings.items() if binding.model in PASSIVE_MODELS}

    reasons = [f"binding {ref} overrides the BOM passive value"
               for ref in sorted(passive)
               if "value" in (spec.bindings[ref].parameters or {})]
    for bench in spec.testbenches:
        for corner in bench.corners:
            if (corner.variations or corner.source_resistance_ohm or corner.source_inductance_h
                    or corner.load_scale):
                reasons.append(f"corner {corner.id} uses exploratory physical variations")
            reasons.extend(f"corner {corner.id} overrides the BOM passive value of {ref}"
                           for ref, values in sorted(corner.parameters.items())
                           if ref in passive and "value" in values)
    return reasons


def _static(design: dict) -> tuple[list[str], dict | None, SimulationSpec | None]:
    """Every check that needs no solver. Returns reasons, the matching approval and the spec."""
    raw = design.get("simulation_spec") if isinstance(design, dict) else None
    if not isinstance(raw, dict):
        return ["simulation_spec is missing or malformed"], None, None
    try:
        spec = SimulationSpec.model_validate(raw)
    except ValidationError:
        return ["simulation_spec is invalid"], None, None
    reasons = []
    if spec.firmware is not None:
        reasons.append("firmware is unsupported for qualification")
    if spec.couplings is not None:
        reasons.append("firmware coupling is exploratory and unsupported for qualification")
    if spec.interconnect is not None:
        reasons.append("extracted interconnect is exploratory and unsupported for qualification")
    for study in spec.studies or []:
        reasons.append(f"study {study.id} is exploratory and unsupported for qualification")
    reasons.extend(f"bench {bench.id}: {too_much}" for bench in spec.testbenches
                   if (too_much := excess(bench.model_dump(exclude_none=True))))
    if not spec.testbenches:
        reasons.append("no testbenches to qualify")
    plan = inventory(spec)
    if len(plan) > MAX_RUNS:
        reasons.append("run inventory exceeds the budget")
    try:
        approvals = load_approvals()
    except (ValueError, TypeError) as error:
        return [*reasons, str(error)], None, spec
    digest = design_digest(design)
    matching = [item for item in approvals if item["design_sha256"] == digest]
    if len(matching) != 1:
        return [*reasons, "no single operator approval matches this design digest"], None, spec
    approval = matching[0]
    if len(approval["compiled_sha256"]) != len(plan):
        reasons.append("approved compiled digests do not cover every run in order")
    if not engineering.engineering_review_valid(design):
        reasons.append("engineering-review evidence is missing or unsourced")
    if set(approval["models"]) != set(spec.bindings):
        reasons.append("approval models must match the bindings exactly")
    allowed = {effect for scope in approval["effects"].values() for effect in scope}
    covered = set()
    for bench in spec.testbenches:
        if bench.digital is not None or bench.analysis not in ANALOG_ANALYSES:
            reasons.append(f"bench {bench.id} analysis is unsupported for qualification")
        if not bench.assertions:
            reasons.append(f"bench {bench.id} has no assertions; coverage is unverified")
        for assertion in bench.assertions:
            covered.add(assertion.requirement)
            if not assertion.effect:
                reasons.append(f"assertion {assertion.id} lacks an explicit effect")
            elif assertion.effect != bench.analysis or assertion.effect not in allowed:
                reasons.append(f"assertion {assertion.id} effect must equal its analysis and be a reviewed effect")
            if assertion.minimum is None and assertion.maximum is None:
                reasons.append(f"assertion {assertion.id} needs a minimum or maximum bound")
    for requirement, source in spec.requirements.items():
        if requirement not in covered:
            reasons.append(f"requirement {requirement} has no assertion")
        if not source.strip():
            reasons.append(f"requirement {requirement} has no source text")
    boundary = {ref for ref, binding in spec.bindings.items() if binding.model == PORT_MODEL}
    if set(approval["boundary_refs"]) != boundary:
        reasons.append("boundary ports must match the approved boundary refs exactly")
    reasons.extend(_override_reasons(spec))
    reasons.extend(_exploratory_reasons(spec))
    components = {c.get("ref"): c for c in design.get("components", []) if isinstance(c, dict)}
    for ref, binding in spec.bindings.items():
        reasons.extend(_model_reasons(ref, binding, components, approval))
    return reasons, approval, spec


def _check_summary(checks: object) -> list[dict]:
    if not isinstance(checks, list) or len(checks) > MAX_CHECKS:
        return [{"status": "malformed"}]
    summary = []
    for check in checks:
        if not isinstance(check, dict) or not isinstance(check.get("name"), str) or not check["name"]:
            summary.append({"status": "malformed"})
            continue
        value, margin = check.get("value"), check.get("margin")
        summary.append({
            "name": check["name"][:200], "status": str(check.get("status", ""))[:50],
            "value": value if _finite(value) else None,
            "margin": margin if _finite(margin) else None,
        })
    return summary


def _margin_reasons(name: str, check: dict, assertion) -> list[str]:
    value = check.get("value")
    if not _finite(value):
        return [f"check {name} has no finite value"]
    distances = []
    if assertion.minimum is not None:
        distances.append(value - assertion.minimum)
    if assertion.maximum is not None:
        distances.append(assertion.maximum - value)
    if any(distance < 0 for distance in distances):
        return [f"check {name} value is outside its bounds"]
    margin = check.get("margin")
    if not distances:
        return [] if margin is None or _finite(margin) else [f"check {name} margin is invalid"]
    if not _finite(margin) or not math.isclose(margin, min(distances), rel_tol=1e-6, abs_tol=1e-12):
        return [f"check {name} margin does not match its thresholds"]
    return []


def _run_reasons(run: dict, bench, approval: dict) -> list[str]:
    problems = []
    if run.get("status") != "simulated":
        problems.append("is stale or incomplete (status is not simulated)")
    if run.get("engine") != SOLVER_ENGINE:
        problems.append("is not from the ngspice solver")
    if run.get("version") != approval["solver_version"]:
        problems.append("solver version is not the approved version")
    if not _digest(run.get("waveform_sha256")):
        problems.append("has no waveform digest")
    checks = run.get("checks")
    if not isinstance(checks, list) or not checks:
        return [*problems, "has no checks"]
    by_name = {}
    for check in checks:
        name = check.get("name") if isinstance(check, dict) else None
        if not isinstance(name, str) or not name or name in by_name:
            return [*problems, "has malformed or duplicate checks"]
        by_name[name] = check
    assertions = {assertion.id: assertion for assertion in bench.assertions}
    problems.extend(f"has no check for assertion {name}" for name in assertions if name not in by_name)
    problems.extend(f"has unexpected check {name}" for name in by_name if name not in assertions)
    for name, check in by_name.items():
        if check.get("status") != "pass":
            problems.append(f"check {name} failed or is unknown")
        if name in assertions:
            problems.extend(_margin_reasons(name, check, assertions[name]))
    return problems


def _run_summary(settings: dict, result: object, compiled: str | None) -> dict:
    result = result if isinstance(result, dict) else {}
    limitations = result.get("limitations")
    return {
        "settings": settings,
        "compiled_sha256": compiled,
        "status": str(result.get("status", ""))[:200],
        "engine": str(result.get("engine", ""))[:200],
        "version": str(result.get("version", ""))[:200],
        "waveform_sha256": result.get("waveform_sha256") if isinstance(result.get("waveform_sha256"), str) else None,
        "checks": _check_summary(result.get("checks")),
        "limitations": [str(v)[:500] for v in limitations[:20]] if isinstance(limitations, list) else [],
        "blockers": [],
        "passed": False,
    }


def _report(design: dict, revision: str) -> dict:
    return {"revision": revision, "design_sha256": design_digest(design), "profile": "general",
            "passed": False, "blockers": [], "runs": [], "inventory": [], "limitations": [_LIMITATION]}


def qualify(design: dict, revision: str) -> dict:
    """Run every required analysis and return a bounded, fail-closed report."""
    report = _report(design, revision)
    try:
        if not _text(revision, 200):
            report["blockers"].append("revision: missing")
        static, approval, spec = _static(design)
        report["blockers"].extend(static)
        if static or approval is None or spec is None:
            return report
        plan = inventory(spec)
        report["inventory"] = [{"bench": item["bench"], "corner": item["corner"]} for item in plan]
        benches = {bench.id: bench for bench in spec.testbenches}
        for index, item in enumerate(plan):
            settings = _settings(item)
            compiled = _compiled_digest(design, settings)
            run = _run_summary(settings, None, compiled)
            if compiled != approval["compiled_sha256"][index]:
                run["blockers"].append("compiled digest is not the approved digest")
            else:
                try:
                    result = _service().run(design, settings)
                except Exception as error:  # noqa: BLE001 - qualification must fail closed
                    result = {"status": "error", "limitations": [type(error).__name__]}
                run = _run_summary(settings, result, compiled)
                run["blockers"].extend(_run_reasons(run, benches[item["bench"]], approval))
                if result.get("compiled_sha256") != approval["compiled_sha256"][index]:
                    run["blockers"].append("solver compiled digest is not the approved digest")
            run["passed"] = not run["blockers"]
            report["runs"].append(run)
    except Exception as error:  # noqa: BLE001 - qualification must fail closed
        report["blockers"].append(f"Qualification error: {type(error).__name__}")
        return report
    for index, run in enumerate(report["runs"], 1):
        report["blockers"].extend(f"Run {index}: {reason}" for reason in run["blockers"])
    report["passed"] = not report["blockers"]
    return report


def approved(design: dict) -> bool:
    """True when the design has a complete operator approval; it runs no solver."""
    static, approval, spec = _static(design)
    return not static and approval is not None and spec is not None


def recheck(design: dict) -> list[str]:
    """Download-time check: fresh compiled digests must equal the approved ordered list."""
    static, approval, spec = _static(design)
    if static or approval is None or spec is None:
        return [f"simulation: {reason}" for reason in static]
    reasons = []
    for index, item in enumerate(inventory(spec)):
        if _compiled_digest(design, _settings(item)) != approval["compiled_sha256"][index]:
            reasons.append(f"simulation: run {index + 1} compiled digest changed since approval")
    return reasons


def reasons(report: object, design: dict, revision: str) -> list[str]:
    """Re-derive every requirement from the spec; the supplied report is never trusted."""
    if not isinstance(report, dict):
        return ["simulation: report is malformed"]
    out = []
    if not _text(revision, 200) or report.get("revision") != revision:
        out.append("simulation: revision does not match the current revision")
    if report.get("design_sha256") != design_digest(design):
        out.append("simulation: design digest does not match the current design")
    if report.get("profile") != "general":
        out.append("simulation: profile is not general")
    if report.get("passed") is not True or report.get("blockers") != []:
        out.append("simulation: not passed or original blockers present")
    static, approval, spec = _static(design)
    if static or approval is None or spec is None:
        return [*out, *(f"simulation: {reason}" for reason in static)]
    expected = inventory(spec)
    runs = report.get("runs")
    if not isinstance(runs, list):
        return [*out, "simulation: runs malformed"]
    if not all(isinstance(run, dict) for run in runs):
        return [*out, "simulation: runs malformed"]
    if [_key(run.get("settings")) for run in runs] != [
        (item["bench"], item["corner"]) for item in expected
    ]:
        out.append("simulation: run inventory does not match the specification")
        return out
    benches = {bench.id: bench for bench in spec.testbenches}
    for index, (run, item) in enumerate(zip(runs, expected, strict=True), 1):
        if run.get("settings") != _settings(item):
            out.append(f"simulation: run {index} settings do not match the specification")
        if run.get("passed") is not True or run.get("blockers") != []:
            out.append(f"simulation: run {index} did not pass")
        if run.get("compiled_sha256") != approval["compiled_sha256"][index - 1]:
            out.append(f"simulation: run {index} compiled digest is not the approved digest")
        out.extend(f"simulation: run {index} {problem}" for problem in _run_reasons(run, benches[item["bench"]], approval))
    return out
