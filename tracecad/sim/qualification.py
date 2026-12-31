"""Fail-closed qualification of general simulation specs."""

import hashlib
import importlib
import json
import math
import os
import re
import shutil
import stat
import tempfile
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from .. import engineering
from ..qualification import design_digest
from . import models
from .allowance import Broken, Ended, Reached
from .backends.pipe import OWN_BYTES
from .contracts import (
    MAX_SAMPLES,
    QUALIFICATION_DECLARED_PLOT_BYTES,
    Binding,
    SimulationSpec,
    Source,
    format_qualification_budget_issue,
    qualification_budget_issue,
)
from .devices import (
    current_limitations,
    describe,
    known_fault,
    limitations_digest,
    versions,
)
from .devices.efuse import EFUSE_MODELS, OMITTED_BEHAVIOR_NOTE
from .operating_limits import TEMPERATURE, beyond, keeps_temperature, unknown_names

APPROVALS_ENV = "TRACE_SIM_APPROVALS"
APPROVALS_MAX_BYTES = 256 * 1024
APPROVALS_MAX_ITEMS = 64
MAX_CHECKS = 256
MAX_RUNS = 32
QUALIFICATION_RUN_SECONDS = 120.0
QUALIFICATION_TOTAL_SECONDS = 300.0
QUALIFICATION_TOTAL_PLOT_BYTES = OWN_BYTES
QUALIFICATION_MAX_SAMPLES = MAX_SAMPLES
QUALIFICATION_MEMORY_BYTES = 256 * 1024 * 1024
NOMINAL = "nominal"
RELEASE = "release"  # Every run here belongs to a release bench of the design; diagnostic benches never run in a package.
NOT_RUN = "did not run, because the package run stops simulating after 5 minutes."
PREREQUISITE_NOT_RUN = "did not run, because prerequisites are missing"
SOLVER_ENGINE = "ngspice"
ANALOG_ANALYSES = frozenset({"op", "dc", "tran", "ac"})
UNSUPPORTED_KINDS = frozenset({"digital", "mixed", "firmware"})
PASSIVE_MODELS = frozenset({"resistor", "capacitor", "inductor"})
PORT_MODEL = "port"
APPROVAL_KEYS = frozenset({
    "design_sha256", "reviewer", "source", "models", "effects",
    "boundary_refs", "compiled_sha256", "solver_version",
})
CHARACTERIZED = "characterized"  # The one key of an approval that may be missing.
CHARACTERIZATION_KEYS = frozenset({"evidence", "operating_limits", "limitations_sha256"})
_DIGEST = re.compile(r"[0-9a-f]{64}")
_REF = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_LIMITATION = "Simulation is not physical validation or a manufacturing safety certification."


class _QualificationAllowance:
    def __init__(self, *, package_deadline: float, run_seconds: float = QUALIFICATION_RUN_SECONDS,
                 memory_bytes: int = QUALIFICATION_MEMORY_BYTES,
                 max_declared_plot_bytes: int = QUALIFICATION_DECLARED_PLOT_BYTES,
                 max_total_plot_bytes: int = QUALIFICATION_TOTAL_PLOT_BYTES,
                 max_samples: int = QUALIFICATION_MAX_SAMPLES):
        self._temp = None
        self._started = time.monotonic()
        self._case_deadline = self._started + run_seconds
        self._package_deadline = package_deadline
        self.memory_bytes = memory_bytes
        self.max_declared_plot_bytes = max_declared_plot_bytes
        self.max_total_plot_bytes = max_total_plot_bytes
        self.max_samples = max_samples

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self._temp is not None:
            self._temp.cleanup()

    @property
    def directory(self) -> Path:
        if self._temp is None:
            self._temp = tempfile.TemporaryDirectory(prefix="tracecad-qual-")
        return Path(self._temp.name)

    @property
    def elapsed_s(self) -> float:
        return max(0.0, time.monotonic() - self._started)

    def tick(self, reached: Reached | None, can_pause: bool) -> bool:
        if reached is None or reached.share < 1:
            now = time.monotonic()
            if now >= self._case_deadline:
                raise Ended("LIMIT", reached, stage="qualification per-case time limit")
            if now >= self._package_deadline:
                raise Ended("LIMIT", reached, stage="qualification 5-minute package time limit")
        return True

# What is wrong with everything that takes the place of the braces, and who has to do what about it.
_NO_EFFECT = "Assertions without an effect: {}. Set each one to the analysis of its bench."
_OTHER_EFFECT = "Assertions whose effect is not the analysis of their bench: {}. Set each one to that analysis."
_NO_BOUND = "Assertions without a minimum or maximum: {}. State at least one."
_NOT_ASSERTED = "Requirements without an assertion: {}. Add at least one for each."
_NO_SOURCE = "Requirements without a source: {}. State where each one comes from."
_NOT_ANALOG = "Benches with a digital or mixed analysis: {}. They cannot count for manufacturing; move such benches to the companion diagnostic suite."
_NO_ASSERTIONS = "Benches without assertions: {}. Their coverage is unverified; state what each one has to prove."
_BINDING_VALUE = "Passive parts whose binding sets the value: {}. Remove it there; the value comes from the BOM."
_CORNER_VALUE = "Corners that change a BOM value: {}. They cannot count for manufacturing; move such cases to the companion diagnostic suite."
_VARIATION = "Corners with exploratory variations: {}. They cannot count for manufacturing; move such cases to the companion diagnostic suite (or declare external cable impedances as separate fixed benches for release review)."
_NOT_BOUND = "Parts without a model: {}. Bind each one; declare connectors and parts without a model as a port."
_NO_PART = "Bindings without a part: {}. Remove each binding or add its part."
_UNRESOLVED = "Parts whose model cannot be resolved: {}. Lab shows the reason for each."
_UNPINNED = "Bindings that do not pin the digest of their model: {}. Bind these parts again."
_UNSUPPORTED = "Models that are private or unsupported for qualification: {}. Bind a built-in electrical model, or declare the part as a port."
_GENERIC = "Models that stand for no particular product: {}. Bind the model of the fitted part, or declare the part as a port."
_KNOWN_FAULT = "Packaged models with a known fault: {}. Bind these parts again to the current release of their model."
_FAULTED = "Corners that open or short a packaged part: {}. No characterization covers them; move such cases to the companion diagnostic suite."
_NOT_CHARACTERIZED = ("Packaged models without an independent characterization: {}. Compare each with the real part and state the "
                      "limits it holds for in its binding.")
_NO_TEMPERATURE = "Packaged models whose operating limits name no temperature: {}. Add temperature_c; every characterization states it."
_OTHER_TEMPERATURE = "Corners outside the operating temperature of a part: {}. Such a run gives no result; keep it in another project."
_NO_REVIEW = "The engineering review is missing or names no source. Record it as the evidence engineering-review."
_NOT_RECORDED = "Packaged models without a characterization in the operator's approval: {}. The operator has to name the independent evidence for each."
_WIDER_LIMITS = "Operating limits that are missing or wider than the characterized ones: {}. State each one in the binding, at most as wide."
_OTHER_PARAMETERS = "Model parameters outside their characterized range: {}. The evidence does not cover these values."
_UNKNOWN_NAMES = "Characterizations with a limit or parameter that the model does not have: {}. The operator has to correct the approval."
_OTHER_NOTES = "Packaged models whose warnings differ from the reviewed ones: {}. The operator has to review them again."
_NOT_APPROVED = "Models whose digest the operator's approval does not name: {}. The operator has to approve them again."
_OTHER_MODEL_EFFECTS = "Models whose effects differ from the reviewed ones: {}. The operator has to review them again."
_EFFECT_NOT_REVIEWED = "Assertions whose effect the operator's approval does not cover: {}. The operator has to review it."
_NO_POLICY = ("No operator approval file is configured, so no simulation counts for manufacturing yet. The operator installs it "
              "once the design is final.")
_NO_APPROVAL = "No single operator approval matches this design. Every change of the design needs a new one."

Reason = tuple[str, ...]  # A text, and the name that it applies to if it has room for names.


@dataclass(frozen=True)
class _Part:
    """A bound part, and the release of the model that its binding resolves to. None if there is no such model."""

    ref: str
    binding: Binding
    manifest: dict | None

    @property
    def is_packaged(self) -> bool:
        return self.manifest is not None and self.manifest["kind"] in models.DEVICES

    @property
    def title(self) -> str:
        return f"{self.ref} {self.manifest['kind']}"


def _digest(value: object) -> bool:
    return isinstance(value, str) and bool(_DIGEST.fullmatch(value))


def _text(value: object, limit: int) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def _finite(value: object) -> bool:
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    except OverflowError:
        return False


def _unique_refs(value: object) -> list[str]:
    # Validate every item before any set() so nested non-strings are rejected, not raised as TypeError.
    if not isinstance(value, list) or not all(isinstance(ref, str) and _REF.fullmatch(ref) for ref in value):
        raise ValueError("reference list is invalid")
    if len(set(value)) != len(value):
        raise ValueError("reference list is invalid")
    return list(value)


def _ranges(value: object) -> dict[str, list[float]]:
    if not isinstance(value, dict) or not all(
            isinstance(name, str) and isinstance(limits, list) and len(limits) == 2 and all(map(_finite, limits))
            and limits[0] <= limits[1] for name, limits in value.items()):
        raise ValueError("characterized ranges are invalid")
    return value


def _characterized(value: object, refs: Iterable[str]) -> dict[str, dict]:
    """What the operator vouches for, by part. The evidence itself is never repeated in a report."""
    if not isinstance(value, dict) or not set(value) <= set(refs):
        raise ValueError("characterized parts must be approved models")
    records = {}
    for ref, item in value.items():
        if not isinstance(item, dict) or set(item) - {"parameters"} != CHARACTERIZATION_KEYS:
            raise ValueError("characterization has unexpected fields")
        if not _text(item["evidence"], 500) or not _digest(item["limitations_sha256"]):
            raise ValueError("characterization names no evidence or no reviewed warnings")
        limits = _ranges(item["operating_limits"])
        if TEMPERATURE not in limits:
            raise ValueError("characterization states no temperature range")
        records[ref] = {"operating_limits": limits, "parameters": _ranges(item.get("parameters", {})),
                        "limitations_sha256": item["limitations_sha256"]}
    return records


def _approval(item: object) -> dict:
    if not isinstance(item, dict) or set(item) - {CHARACTERIZED} != APPROVAL_KEYS:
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
        CHARACTERIZED: _characterized(item.get(CHARACTERIZED, {}), models_map),
    }


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _unique_members(pairs: list[tuple[str, object]]) -> dict:
    """JSON keeps the last of two equal keys, which could hide the stricter one."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def load_approvals() -> list[dict]:
    """Read the operator-only policy. Missing, malformed or symlinked policy raises ValueError."""
    raw = os.environ.get(APPROVALS_ENV)
    if not raw:
        raise ValueError(_NO_POLICY)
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
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_members)
    except (OSError, ValueError):
        raise ValueError("approval policy is not valid JSON or repeats a key") from None
    if not isinstance(data, list) or len(data) > APPROVALS_MAX_ITEMS:
        raise ValueError("approval policy must be a bounded list")
    approvals = []
    for number, item in enumerate(data, 1):
        try:
            approvals.append(_approval(item))
        except ValueError as error:
            raise ValueError(f"approval {number}: {error}") from None
    return approvals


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


def _solver_version() -> str | None:
    from .backends import ngspice

    executable = shutil.which("ngspice")
    if not executable:
        return None
    try:
        return ngspice._version(executable)
    except (OSError, ValueError):
        return None


def _compiled_digest(design: dict, settings: dict) -> str | None:
    try:
        digest = _service().compile_report(design, settings).get("compiled_sha256")
    except Exception:  # noqa: BLE001 - an unavailable compile is an unapproved compile
        return None
    return digest if _digest(digest) else None


def _ref_order(ref: str) -> list[int | str]:
    """C2 comes before C10."""
    return [int(piece) if piece.isdecimal() else piece.lower() for piece in re.split(r"(\d+)", ref)]


def _parts(design: dict, spec: SimulationSpec) -> list[_Part]:
    raw_components = design.get("components", [])
    components = {c.get("ref"): c for c in raw_components if isinstance(c, dict) and isinstance(c.get("ref"), str)} \
        if isinstance(raw_components, list) else {}
    parts = []
    for ref in sorted(spec.bindings, key=_ref_order):
        binding = spec.bindings[ref]
        try:
            manifest = models.resolve(components.get(ref), binding.model_dump(mode="json", exclude_none=True))
        except (ValueError, TypeError, KeyError, OSError):
            manifest = None
        parts.append(_Part(ref, binding, manifest))
    return parts


@dataclass(frozen=True)
class _ParameterOverride:
    name: str
    fact: dict
    basis: str
    overrides: list
    low: object
    high: object
    outside: list


def _parameter_overrides(part, spec):
    characterization = part.manifest.get("characterization")
    characterization = characterization if isinstance(characterization, dict) else {}
    facts = characterization.get("facts")
    facts = facts if isinstance(facts, dict) else {}
    assumptions = characterization.get("assumptions")
    assumptions = assumptions if isinstance(assumptions, dict) else {}
    overrides = [(part.binding.parameters, {"kind": "binding"})]
    overrides.extend((corner.parameters.get(part.ref, {}),
                      {"kind": "corner", "bench": bench.id, "corner": corner.id})
                     for bench in spec.testbenches for corner in bench.corners)
    for name in sorted({name for values, _ in overrides for name in values}):
        fact = facts.get(name, assumptions.get(name))
        if not isinstance(fact, dict):
            continue
        low, high = fact.get("min", fact.get("low")), fact.get("max", fact.get("high"))
        outside = [values[name] for values, _ in overrides if name in values and _finite(values[name])
                   and ((_finite(low) and values[name] < low) or (_finite(high) and values[name] > high))]
        yield _ParameterOverride(name, fact, "fact" if name in facts else "assumption", overrides, low, high, outside)


def release_warnings(design: dict) -> list[dict]:
    """Classify model corrections and explicit overrides without running a solver."""
    spec, _ = _spec(design)
    if spec is None:
        return []
    warnings = []
    for part in _parts(design, spec):
        if not part.is_packaged:
            continue
        release = versions(part.manifest["kind"]).get(part.manifest["version"], {})
        correction = release.get("limitation_correction")
        if isinstance(correction, dict) and isinstance(correction.get("message"), str):
            warnings.append({"id": f"simulation:limitation-correction:{part.ref}", "kind": "simulation",
                             "title": f"{part.ref} model limitation correction", "detail": correction["message"]})
        for entry in _parameter_overrides(part, spec):
            if entry.outside:
                warnings.append({"id": f"simulation:parameter:{part.ref}:{entry.name}", "kind": "simulation",
                                 "title": f"{part.ref} {entry.name} outside model range",
                                 "detail": f"Explicit values {entry.outside} exceed the documented range "
                                           f"{entry.low} to {entry.high}."})
    return warnings


def _range_visual(part, entry, label):
    name, fact, overrides, raw_low, raw_high, outside = (
        entry.name, entry.fact, entry.overrides, entry.low, entry.high, entry.outside)
    low = float(raw_low) if _finite(raw_low) else None
    high = float(raw_high) if _finite(raw_high) else None
    raw_typ = fact.get("typ", fact.get("nominal"))
    typical = float(raw_typ) if _finite(raw_typ) else None
    if not outside or (low is None and high is None) or (low is not None and high is not None and low > high):
        return None
    points = {}
    for values, origin in overrides:
        value = values.get(name)
        if not _finite(value):
            continue
        value = float(value)
        position = "below" if low is not None and value < low else (
            "above" if high is not None and value > high else "inside")
        points.setdefault(value, {"value": value, "position": position, "origins": []})["origins"].append(origin)
    return {"type": "parameter_range", "ref": part.ref, "part_label": label, "parameter": name,
            "unit": str(fact.get("unit") or ""), "basis": entry.basis,
            "low": low, "typical": typical, "high": high,
            "points": sorted(points.values(), key=lambda p: ({"below": 0, "above": 1, "inside": 2}[p["position"]],
                                                             p["value"]))}


def _valid_device_params(validate, params: dict) -> bool:
    if not callable(validate):
        return True
    try:
        validate(params)
    except (ValueError, TypeError):
        return False
    return True


def _slope_visual(part, spec, label):
    defaults = part.manifest.get("parameters") or {}
    base = defaults | part.binding.parameters
    device = models.DEVICES.get(part.manifest["kind"])
    validate = getattr(device, "validate", None)
    if not _valid_device_params(validate, base):
        return None
    frequency, peak = base.get("switching_frequency"), base.get("peak_limit")
    assumption = ((part.manifest.get("characterization") or {}).get("assumptions") or {}).get("slope_compensation") or {}
    if not (isinstance(assumption, dict) and _finite(frequency) and frequency > 0 and _finite(peak) and peak > 0
            and _finite(assumption.get("nominal")) and _finite(assumption.get("high"))):
        return None
    period = 1.0 / float(frequency)
    reference, upper = float(assumption["nominal"]) * period, float(assumption["high"]) * period
    if not all(_finite(v) for v in (period, reference, upper)):
        return None
    slopes = {}

    def add(value, freq, origin):
        per_period = float(value) / float(freq)
        if not _finite(per_period):
            return
        key = (round(float(value), 9), round(per_period, 9))
        slopes.setdefault(key, {"slope_a_per_s": float(value), "slope_a_per_period": per_period,
                                "origins": []})["origins"].append(origin)

    binding = part.binding.parameters
    if "slope_compensation" in binding and _finite(binding["slope_compensation"]):
        add(binding["slope_compensation"], frequency, {"kind": "binding"})
    elif "slope_compensation" in defaults and _finite(defaults["slope_compensation"]):
        add(defaults["slope_compensation"], frequency, {"kind": "default"})
    for bench in spec.testbenches:
        for corner in bench.corners:
            params = corner.parameters.get(part.ref, {})
            if "slope_compensation" in params or "switching_frequency" in params:
                if not _valid_device_params(validate, base | params):
                    continue
                slope = params["slope_compensation"] if "slope_compensation" in params else base.get("slope_compensation")
                freq = params.get("switching_frequency", frequency)
                if _finite(slope) and _finite(freq) and freq > 0:
                    add(slope, freq, {"kind": "corner", "bench": bench.id, "corner": corner.id})
    valley = base.get("valley_limit")
    return {"type": "converter_slope", "ref": part.ref, "part_label": label,
            "switching_frequency_hz": float(frequency), "period_s": period, "peak_limit_a": float(peak),
            "valley_limit_a": float(valley) if _finite(valley) and valley > 0 else None,
            "reference_slope_a_per_period": reference, "model_upper_slope_a_per_period": upper,
            "configured_slopes": sorted(slopes.values(), key=lambda p: (p["slope_a_per_period"], p["slope_a_per_s"]))}


def _solver_visual(part, spec, label):
    base = (part.manifest.get("parameters") or {}) | part.binding.parameters
    device = models.DEVICES.get(part.manifest.get("kind"))
    validate = getattr(device, "validate", None)
    if not _valid_device_params(validate, base):
        return None
    glitches, assertions = [], []

    def collect_positive(params: dict) -> None:
        for name, values in (("glitch_immunity", glitches), ("assertion_delay", assertions)):
            value = params.get(name)
            if _finite(value) and value > 0:
                values.append(float(value))

    collect_positive(base)
    for bench in spec.testbenches:
        for corner in getattr(bench, "corners", ()):
            params = corner.parameters.get(part.ref, {})
            if "glitch_immunity" not in params and "assertion_delay" not in params:
                continue
            if not _valid_device_params(validate, base | params):
                continue
            collect_positive(params)
    if not assertions:
        return None
    glitch, assertion = min(glitches) if glitches else None, min(assertions)
    benches = [{"bench": bench.id, "step_s": float(bench.step_s),
                "max_step_s": float(bench.solver.max_step_s) if bench.solver
                and _finite(bench.solver.max_step_s) and bench.solver.max_step_s > 0 else None}
               for bench in spec.testbenches if bench.analysis == "tran" and _finite(bench.step_s) and bench.step_s > 0]
    if not benches:
        return None
    return {"type": "solver_step", "ref": part.ref, "part_label": label, "glitch_immunity_s": glitch,
            "assertion_delay_s": assertion, "guide_step_s": (min(glitch, assertion) if glitch is not None
                                                               else assertion) / 10.0, "benches": benches}


def release_warning_visuals(design: dict) -> dict[str, dict]:
    spec, _ = _spec(design)
    if spec is None:
        return {}
    visuals = {}
    for part in _parts(design, spec):
        if not part.is_packaged:
            continue
        label = f"{part.manifest.get('mpn') or part.manifest['id']} v{part.manifest['version']}"
        correction = versions(part.manifest["kind"]).get(part.manifest["version"], {}).get("limitation_correction")
        if isinstance(correction, dict) and isinstance(correction.get("message"), str):
            kind = correction.get("visual_kind")
            try:
                visual = (_slope_visual(part, spec, label) if kind == "converter_slope" else
                          _solver_visual(part, spec, label) if kind == "solver_step" else None)
            except (TypeError, ValueError, OverflowError, AttributeError):
                visual = None
            if visual:
                visuals[f"simulation:limitation-correction:{part.ref}"] = visual
        for entry in _parameter_overrides(part, spec):
            visual = _range_visual(part, entry, label)
            if visual:
                visuals[f"simulation:parameter:{part.ref}:{entry.name}"] = visual
    return visuals


def _notes_digest(manifest: dict) -> str:
    """Of the warnings as they read now. A later correction changes them, but not the digest of the released model."""
    return limitations_digest(manifest)


def _packaged(parts: list[_Part]) -> list[dict]:
    """Each packaged part once, with every warning on its model. The summary of a run has no room for all of them."""
    return [_packaged_entry(part) for part in parts if part.is_packaged]


def _packaged_entry(part: _Part) -> dict:
    entry = {"ref": part.ref, "model": part.manifest["id"], "version": part.manifest["version"], "digest": part.manifest["digest"],
             "operating_limits": part.binding.operating_limits or {}, "limitations_sha256": _notes_digest(part.manifest),
             "limitations": current_limitations(part.manifest)}
    if part.manifest["kind"] in EFUSE_MODELS:
        entry["omitted_behavior"] = OMITTED_BEHAVIOR_NOTE
    return entry


def _model_reasons(part: _Part, refs: set[str]) -> Iterator[Reason]:
    """Why no approval can let this part count, whoever signs it."""
    if part.manifest is None:
        yield (_UNRESOLVED if part.ref in refs else _NO_PART), part.ref
        return
    if (part.binding.digest or "").lower() != part.manifest["digest"]:
        yield _UNPINNED, part.ref
    if part.manifest["private"] or part.manifest["kind"] in UNSUPPORTED_KINDS:
        yield _UNSUPPORTED, part.title
    if not part.is_packaged:
        return
    if not part.manifest["mpn"]:
        yield _GENERIC, part.title
        return
    if known_fault(part.manifest["kind"], part.manifest["version"]):
        yield _KNOWN_FAULT, part.title
    if not part.binding.operating_limits:
        yield _NOT_CHARACTERIZED, part.title
    elif TEMPERATURE not in part.binding.operating_limits:
        yield _NO_TEMPERATURE, part.title


def _record_reasons(part: _Part, spec: SimulationSpec, record: dict | None) -> Iterator[Reason]:
    """What the operator's record of a characterization does not cover."""
    if not part.is_packaged or not part.manifest["mpn"] or not part.binding.operating_limits:
        return
    if record is None:
        yield _NOT_RECORDED, part.title
        return
    if unknown_names(record["operating_limits"], part.manifest) or record["parameters"].keys() - part.manifest["parameters"].keys():
        yield _UNKNOWN_NAMES, part.title  # Not the names: whoever reads this may not read what the operator wrote.
        return
    yield from ((_WIDER_LIMITS, f"{part.ref} {name}") for name in beyond(part.binding.operating_limits, record["operating_limits"]))
    yield from ((_OTHER_PARAMETERS, f"{part.ref} {name}") for name in _uncovered_parameters(part, spec, record["parameters"]))
    if record["limitations_sha256"] != _notes_digest(part.manifest):
        yield _OTHER_NOTES, part.title


def _uncovered_parameters(part: _Part, spec: SimulationSpec, reviewed: dict[str, list[float]]) -> list[str]:
    """The parameters that leave their characterized range in some run. One without a range has to keep its default."""
    defaults = describe(part.manifest["kind"], part.manifest["version"])["parameters"]
    runs = [corner.parameters.get(part.ref, {}) if corner else {} for bench in spec.testbenches for corner in bench.corners or [None]]

    def is_covered(name: str, value: float) -> bool:
        if name not in reviewed:
            return value == defaults.get(name)
        low, high = reviewed[name]
        return low <= value <= high

    return sorted({name for overrides in runs for name, value in (defaults | part.binding.parameters | overrides).items()
                   if not is_covered(name, value)})


def _exploratory_reasons(spec: SimulationSpec) -> list[str]:
    """Bench inputs that serve exploration and never carry a manufacturing decision."""
    reasons = [f"bench {bench.id} does not record its whole transient" for bench in spec.testbenches
               if bench.solver is not None and bench.solver.record_from_s]
    reasons.extend(f"bench {bench.id} drives pins with an exploratory pad model"
                   for bench in spec.testbenches if bench.pads)
    return reasons


def _override_reasons(spec: SimulationSpec, packaged: set[str]) -> Iterator[Reason]:
    """Passive values come from the BOM, and a characterization is one of an intact part."""
    passive = {ref for ref, binding in spec.bindings.items() if binding.model in PASSIVE_MODELS}
    yield from ((_BINDING_VALUE, ref) for ref in sorted(passive, key=_ref_order) if "value" in spec.bindings[ref].parameters)
    corners = [(f"{bench.id}/{corner.id}", bench, corner) for bench in spec.testbenches for corner in bench.corners]
    yield from ((_CORNER_VALUE, name) for name, _, corner in corners
                if any("value" in values for ref, values in corner.parameters.items() if ref in passive))
    yield from ((_VARIATION, name) for name, bench, corner in corners
                if any(field.startswith(("variations.", "source_resistance_ohm.", "source_inductance_h.", "load_scale."))
                       for field in _corner_fields(bench, corner, passive, packaged)[0]))
    yield from ((_FAULTED, name) for name, _, corner in corners if packaged & set(corner.faults))


def _corner_fields(bench, corner, passive: set[str], packaged: set[str]) -> tuple[list[str], list[str]]:
    excluded, unchanged = [], []
    sources = {source.id: source for source in bench.sources}
    for field, attribute in (("source_resistance_ohm", "resistance_ohm"), ("source_inductance_h", "inductance_h")):
        for sid, value in (getattr(corner, field) or {}).items():
            (unchanged if value == getattr(sources[sid], attribute) else excluded).append(f"{field}.{sid}")
    for sid, value in corner.sources.items():
        if value == sources[sid].value:
            unchanged.append(f"sources.{sid}")
    for lid, value in (corner.load_scale or {}).items():
        (unchanged if value == 1.0 else excluded).append(f"load_scale.{lid}")
    for ref, variation in corner.variations.items():
        fields = variation.model_dump(exclude_none=True)
        excluded.extend(f"variations.{ref}.{field}" for field in fields)
        if not fields:
            excluded.append(f"variations.{ref}")
    excluded.extend(f"parameters.{ref}.value" for ref, values in corner.parameters.items()
                    if ref in passive and "value" in values)
    excluded.extend(f"faults.{ref}" for ref in corner.faults if ref in packaged)
    return excluded, unchanged


def _fixture_sources(bench, corner) -> list[dict] | None:
    """The bench sources with this corner's overrides, or None where the compiler would refuse them."""
    normalized = []
    for source in bench.sources:
        data = source.model_dump(mode="json", exclude_none=True)
        for field, attribute in (("sources", "value"), ("source_resistance_ohm", "resistance_ohm"),
                                 ("source_inductance_h", "inductance_h")):
            values = getattr(corner, field) or {}
            if source.id in values:
                data[attribute] = values[source.id]
        normalized.append(data)
    try:
        validated = [Source.model_validate(data) for data in normalized]
    except ValidationError:
        return None
    # The compiler refuses any series lead on a current source, whatever its kind of impedance.
    leads = any(source.resistance_ohm is not None or source.inductance_h is not None or source.contact is not None
                for source in validated if source.kind == "current")
    return None if leads else normalized


def _excluded_corners(spec: SimulationSpec, parts: list[_Part]) -> list[dict]:
    passive = {ref for ref, binding in spec.bindings.items() if binding.model in PASSIVE_MODELS}
    packaged = {part.ref for part in parts if part.is_packaged}
    result = []
    for bench in spec.testbenches:
        for corner in bench.corners:
            excluded, unchanged = _corner_fields(bench, corner, passive, packaged)
            if not excluded:
                continue
            impedance_only = all(field.startswith(("source_resistance_ohm.", "source_inductance_h.")) for field in excluded)
            normalized = _fixture_sources(bench, corner) if impedance_only else None
            fixed = normalized is not None
            reason = ("Per-corner source impedance overrides are excluded from release corners; declare equivalent external cables "
                      "as separate fixed benches for release review or move exploratory sweeps to the companion diagnostic suite."
                      if fixed else "Exploratory overrides and faults are excluded from release corners; move these cases to the companion diagnostic suite.")
            if unchanged:
                reason += " Restated bench defaults are unchanged and were not flagged."
            result.append({"bench": bench.id, "corner": corner.id, "excluded_fields": excluded,
                           "unchanged_fields": unchanged, "policy_reason": reason, "equivalent_fixed_fixture": fixed,
                           "normalized_sources": normalized or [],
                           "remediation": "fixed_bench_or_diagnostic_suite" if fixed else "diagnostic_suite"})
    return result


def _temperature_reasons(spec: SimulationSpec, parts: list[_Part]) -> Iterator[Reason]:
    """The corners that give no result, because they are too hot or too cold for an intact part."""
    limited = [part for part in parts if part.is_packaged and part.binding.operating_limits]
    for bench in spec.testbenches:
        for corner in bench.corners or [None]:
            name, faults = (f"{bench.id}/{corner.id}", corner.faults) if corner else (bench.id, {})
            temperature_c = corner.temperature_c if corner else None
            yield from ((_OTHER_TEMPERATURE, f"{name} {part.ref}") for part in limited
                        if part.ref not in faults and not keeps_temperature(part.binding.operating_limits, temperature_c))


def _coverage_reasons(spec: SimulationSpec) -> Iterator[Reason]:
    """Assertions and requirements that prove nothing."""
    covered = set()
    for bench in spec.testbenches:
        if bench.digital is not None or bench.analysis not in ANALOG_ANALYSES:
            yield _NOT_ANALOG, bench.id
        if not bench.assertions:
            yield _NO_ASSERTIONS, bench.id
        for assertion in bench.assertions:
            covered.add(assertion.requirement)
            if not assertion.effect:
                yield _NO_EFFECT, bench.id
            elif assertion.effect != bench.analysis:
                yield _OTHER_EFFECT, f"{bench.id}/{assertion.id}"
            if assertion.minimum is None and assertion.maximum is None:
                yield _NO_BOUND, f"{bench.id}/{assertion.id}"
    yield from ((_NOT_ASSERTED, requirement) for requirement in spec.requirements if requirement not in covered)
    yield from ((_NO_SOURCE, requirement) for requirement, source in spec.requirements.items() if not source.strip())


def _design_reasons(design: dict, spec: SimulationSpec, parts: list[_Part]) -> Iterator[Reason]:
    """What the design itself lacks. Nothing here looks at the approvals, so anybody who can read the design may see it."""
    if spec.firmware is not None:
        yield ("firmware is unsupported for qualification",)
    if spec.couplings is not None:
        yield ("firmware coupling is exploratory and unsupported for qualification",)
    if spec.interconnect is not None:
        yield ("extracted interconnect is exploratory and unsupported for qualification",)
    for bench in spec.testbenches:
        issue = qualification_budget_issue(bench.model_dump(exclude_none=True))
        if issue is None:
            continue
        if issue["legacy_reason"] is not None:
            yield (f"bench {bench.id}: {issue['legacy_reason']}",)
        else:
            corners = [corner.id for corner in bench.corners] or [NOMINAL]
            yield (format_qualification_budget_issue([f"{bench.id}/{corner}" for corner in corners], issue),)
    if not spec.testbenches:
        yield ("no testbenches to qualify",)
    if len(inventory(spec)) > MAX_RUNS:
        yield ("run inventory exceeds the budget",)
    yield from _coverage_reasons(spec)
    yield from _override_reasons(spec, {part.ref for part in parts if part.is_packaged})
    yield from ((reason,) for reason in _exploratory_reasons(spec))
    refs = {c.get("ref") for c in design.get("components", []) if isinstance(c, dict)}
    required_refs = {c.get("ref") for c in design.get("components", [])
                     if isinstance(c, dict) and c.get("assembly") != "board-only"}
    yield from ((_NOT_BOUND, ref) for ref in sorted((ref for ref in required_refs if isinstance(ref, str) and ref not in spec.bindings),
                                                    key=_ref_order))
    for part in parts:
        yield from _model_reasons(part, refs)
    yield from _temperature_reasons(spec, parts)
    if not engineering.engineering_review_valid(design):
        yield (_NO_REVIEW,)


def _approval_reasons(spec: SimulationSpec, parts: list[_Part], approval: dict) -> Iterator[Reason]:
    """Where the approval of this design does not say what the design needs."""
    if len(approval["compiled_sha256"]) != len(inventory(spec)):
        yield ("approved compiled digests do not cover every run in order",)
    if set(approval["models"]) != set(spec.bindings):
        yield ("approval models must match the bindings exactly",)
    if set(approval["boundary_refs"]) != {ref for ref, binding in spec.bindings.items() if binding.model == PORT_MODEL}:
        yield ("boundary ports must match the approved boundary refs exactly",)
    allowed = {effect for scope in approval["effects"].values() for effect in scope}
    yield from ((_EFFECT_NOT_REVIEWED, f"{bench.id}/{assertion.id}") for bench in spec.testbenches
                for assertion in bench.assertions if assertion.effect and assertion.effect not in allowed)
    for part in parts:
        if part.manifest is None:
            continue
        if approval["models"].get(part.ref) != part.manifest["digest"]:
            yield _NOT_APPROVED, part.title
        if set(approval["effects"].get(part.ref, [])) != set(part.manifest["effects"]):
            yield _OTHER_MODEL_EFFECTS, part.title


def _lines(reasons: Iterable[Reason]) -> list[str]:
    """One line for each text with all its names, so that the reasons of a whole board stay readable."""
    grouped = {}
    for text, *names in reasons:
        grouped.setdefault(text, Counter()).update(names)
    return [text.format(", ".join(name if count == 1 else f"{name} ({count})" for name, count in names.items())) if names else text
            for text, names in grouped.items()]


def _spec(design: dict) -> tuple[SimulationSpec | None, str]:
    raw = design.get("simulation_spec") if isinstance(design, dict) else None
    if not isinstance(raw, dict):
        return None, "simulation_spec is missing or malformed"
    try:
        return SimulationSpec.model_validate(raw), ""
    except ValidationError:
        return None, "simulation_spec is invalid"


def _approval_for(design: dict) -> tuple[dict | None, str]:
    try:
        approvals = load_approvals()
    except (ValueError, TypeError) as error:
        return None, str(error)
    digest = design_digest(design)
    matching = [item for item in approvals if item["design_sha256"] == digest]
    return (matching[0], "") if len(matching) == 1 else (None, _NO_APPROVAL)


def has_operator_approval(design: dict) -> bool:
    """Whether the operator approved exactly this design; the approval itself stays private."""
    return _approval_for(design)[0] is not None


def _static(design: dict) -> tuple[list[str], dict | None, SimulationSpec | None]:
    """Every check that needs no solver. Returns all reasons, the matching approval and the spec."""
    return _static_with_records(design, _record_reasons)


def _automatic_static(design: dict) -> tuple[list[str], dict | None, SimulationSpec | None]:
    spec, refusal = _spec(design)
    if spec is None:
        return [refusal], None, None
    parts = _parts(design, spec)
    advisory = {_NO_REVIEW, _NOT_CHARACTERIZED, _NO_TEMPERATURE}
    reasons = (reason for reason in _design_reasons(design, spec, parts) if reason[0] not in advisory)
    return _lines(reasons), None, spec


def _prototype_record_reasons(part: _Part, spec: SimulationSpec, record: dict | None) -> Iterator[Reason]:
    if part.is_packaged and record is None:
        return
    yield from _record_reasons(part, spec, record)


def _prototype_static(design: dict) -> tuple[list[str], dict | None, SimulationSpec | None]:
    return _static_with_records(design, _prototype_record_reasons)


def _static_with_records(design: dict, record_reasons) -> tuple[list[str], dict | None, SimulationSpec | None]:
    spec, refusal = _spec(design)
    if spec is None:
        return [refusal], None, None
    approval, refusal = _approval_for(design)
    parts, records = _parts(design, spec), approval[CHARACTERIZED] if approval else {}
    reasons = [*_design_reasons(design, spec, parts),
               *((f"study {study.id} is exploratory and unsupported for qualification",) for study in spec.studies or []),
               *(reason for part in parts for reason in record_reasons(part, spec, records.get(part.ref))),
               *(_approval_reasons(spec, parts, approval) if approval else [(refusal,)])]
    return _lines(reasons), approval, spec


def prototype_review(design: dict) -> tuple[list[str], str]:
    """Return the public caveats and the identity of the same private operator decision."""
    approval, _ = _approval_for(design)
    identity = hashlib.sha256(json.dumps(approval, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return _exploratory_models(design, approval), identity


def exploratory_models(design: dict) -> list[str]:
    """Name uncharacterized packaged models and boundary ports for prototype review."""
    return prototype_review(design)[0]


def _exploratory_models(design: dict, approval: dict | None) -> list[str]:
    spec, _ = _spec(design)
    if spec is None:
        return []
    records = approval[CHARACTERIZED] if approval else {}
    return [f"{part.ref} {part.binding.model}: " +
            ("boundary port" if part.binding.model == PORT_MODEL else "missing characterization")
            for part in _parts(design, spec)
            if part.binding.model == PORT_MODEL or (part.is_packaged and part.ref not in records)]


def _excluded_studies(spec: SimulationSpec) -> list[str]:
    return [study.id for study in spec.studies or []]


def _bench_budget(bench):
    issue = qualification_budget_issue(bench.model_dump(exclude_none=True))
    if issue is None:
        return None
    corners = [corner.id for corner in bench.corners] or [NOMINAL]
    names = [f"{bench.id}/{corner}" for corner in corners]
    message = format_qualification_budget_issue(names, issue)
    legacy = issue["legacy_reason"]
    cause = f"bench {bench.id}: {legacy}" if legacy else message
    return issue, corners, names, message, cause


def _oversized_cases(spec: SimulationSpec) -> list[dict]:
    oversized = []
    keys = ("stage", "metric", "estimated", "cap", "unit", "estimated_points", "columns", "estimated_bytes", "cap_bytes")
    for bench in spec.testbenches:
        budget = _bench_budget(bench)
        if budget is None:
            continue
        issue, corners, names, message, _ = budget
        for corner, name in zip(corners, names, strict=True):
            oversized.append({"bench": bench.id, "corner": corner, "case": name,
                              **{key: issue[key] for key in keys}, "message": message})
    return oversized


def preflight(design: dict) -> dict:
    """Report automatic prerequisites and the studies outside the release matrix without running the solver."""
    blockers, _, spec = _automatic_static(design)
    if spec is None:
        return {"blockers": blockers, "packaged": [], "excluded_corners": []}
    parts = _parts(design, spec)
    oversized = _oversized_cases(spec)
    return {"blockers": blockers,
            **({"oversized_cases": oversized} if oversized else {}),
            **({"excluded_studies": _excluded_studies(spec)} if spec.studies else {}),
            "packaged": [{key: value for key, value in item.items() if key != "limitations"} for item in _packaged(parts)],
            "excluded_corners": _excluded_corners(spec, parts)}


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
    if run.get("status") != "simulated":
        notes = run.get("limitations")
        return [f"gave no result: {notes[0]}" if isinstance(notes, list) and notes else "gave no result"]
    problems = []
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
        "purpose": RELEASE,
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
            "passed": False, "blockers": [], "runs": [], "inventory": [], "packaged": [], "limitations": [_LIMITATION]}


def _format_mib(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.1f} MiB"


def _ended_result(case_name: str, end: Ended, allowance: _QualificationAllowance) -> dict:
    status = "limit_exceeded"
    if end.code == "OUTPUT_LIMIT":
        stage = end.stage or "solver binary plot stream"
        actual = end.actual_bytes
        size = f"{_format_mib(actual)} ({actual} bytes)" if actual is not None else "unknown"
        cap = end.cap_bytes or QUALIFICATION_DECLARED_PLOT_BYTES
        points = f", {end.needed_samples} points" if end.needed_samples is not None else ""
        message = (f"Simulation output exceeds the size limit for {case_name}: {stage}; "
                   f"actual/estimated {size}{points}; cap {_format_mib(cap)} ({cap} bytes).")
    elif end.code == "SAMPLE_LIMIT":
        message = (f"{case_name}: {end.stage or 'solver recorded sample cap'}; "
                   f"actual >= {end.needed_samples} samples; cap {end.room_samples or QUALIFICATION_MAX_SAMPLES} samples.")
    elif end.code == "MEMORY" and end.killed:
        status = "transient_killed"
        message = (f"{case_name}: {end.stage or 'waveform evaluation worker'}; evaluation worker ended with "
                   f"SIGKILL; configured evaluation cap {_format_mib(allowance.memory_bytes)}.")
    elif end.code == "MEMORY":
        stage = end.stage or "waveform evaluation memory"
        cap = end.cap_bytes or allowance.memory_bytes
        if end.allocation_failed:
            status = "error"
            rss_note = (f"; measured RSS {_format_mib(end.actual_bytes)} ({end.actual_bytes} bytes)"
                        if end.actual_bytes is not None else "")
            return {"status": status, "limitations": [
                (f"{case_name}: {stage}; memory allocation failed in evaluation worker{rss_note}; "
                 f"configured evaluation cap {_format_mib(cap)}.")]}
        if end.actual_bytes is not None:
            detail = f"measured RSS {_format_mib(end.actual_bytes)} ({end.actual_bytes} bytes); cap {_format_mib(cap)} ({cap} bytes)"
        elif end.needed_samples is not None and end.room_samples is not None:
            detail = f"estimated >= {end.needed_samples} samples; cap {end.room_samples} samples"
        elif end.room_samples is not None:
            detail = f"exceeded waveform room; cap {end.room_samples} samples"
        else:
            detail = f"memory allocation failed in evaluation worker; configured evaluation cap {_format_mib(cap)}"
        message = f"{case_name}: {stage}; {detail}."
    elif end.code == "DISK":
        message = f"{case_name}: temporary plot disk; total binary plot cap {_format_mib(allowance.max_total_plot_bytes)}."
    else:
        message = (f"{case_name}: {end.stage or 'qualification per-case time limit'}; elapsed {allowance.elapsed_s:.1f} s; "
                   f"caps {QUALIFICATION_RUN_SECONDS:.0f} s per case, {QUALIFICATION_TOTAL_SECONDS:.0f} s package budget.")
    return {"status": status, "limitations": [message]}


def qualify(design: dict, revision: str) -> dict:
    """Run every required analysis and return a bounded, fail-closed report."""
    return _qualify(design, revision, _automatic_static)


def qualify_first_article(design: dict, revision: str) -> dict:
    """Run every required analysis under the first-article policy."""
    return _qualify(design, revision, _prototype_static)


def _qualify(design: dict, revision: str, static_policy) -> dict:
    report = _report(design, revision)
    if static_policy is _prototype_static:
        report["release"] = "first_article"
    try:
        if not _text(revision, 200):
            report["blockers"].append("revision: missing")
        static, approval, spec = static_policy(design)
        report["blockers"].extend(static)
        report["packaged"] = _packaged(_parts(design, spec)) if spec else []
        if spec is not None:
            plan = inventory(spec)
            report["inventory"] = [{"bench": item["bench"], "corner": item["corner"]} for item in plan]
            if static_policy is _automatic_static and spec.studies:
                report["excluded_studies"] = _excluded_studies(spec)
        if static or spec is None or (static_policy is _prototype_static and approval is None):
            report["qualification_state"] = "not_run"
            causes = list(dict.fromkeys(static)) if static else ["operator approval is missing"]
            case_names = [f"{item['bench']}/{item['corner']}" for item in plan] if spec is not None else []
            budget_cases = {}
            if isinstance(spec, SimulationSpec):
                for bench in spec.testbenches:
                    budget = _bench_budget(bench)
                    if budget is not None:
                        _, _, names, _, cause = budget
                        budget_cases[cause] = names
            report["open"] = [{"message": f"{PREREQUISITE_NOT_RUN}: {cause}", "cause": cause,
                               "names": budget_cases.get(cause, case_names)}
                              for cause in causes]
            report["skipped"] = [{"cause": cause, "cases": budget_cases.get(cause, case_names)} for cause in causes]
            return report
        if static_policy is _automatic_static:
            version = _solver_version()
            if not _text(version, 200) or version.strip().lower() in {"unknown", "unavailable"}:
                report["blockers"].append("Cannot determine the current ngspice solver version.")
                report["qualification_state"] = "not_run"
                return report
            approval = {"solver_version": version}
        report["qualification_state"] = "ran"
        benches = {bench.id: bench for bench in spec.testbenches}
        package_deadline = time.monotonic() + QUALIFICATION_TOTAL_SECONDS
        for index, item in enumerate(plan):
            if time.monotonic() >= package_deadline:
                remaining = [f"{rest['bench']}/{rest['corner']}" for rest in plan[index:]]
                report["open"] = [{"message": f"{', '.join(remaining)} {NOT_RUN}", "cause": NOT_RUN, "names": remaining}]
                report["skipped"] = [{"cause": NOT_RUN, "cases": remaining}]
                report["blockers"].append(f"Cases {', '.join(remaining)} {NOT_RUN}")
                break
            settings = _settings(item)
            compiled = _compiled_digest(design, settings)
            run = _run_summary(settings, None, compiled)
            if compiled is None:
                run["blockers"].append("does not compile. Run this bench in Lab to see why.")
            elif static_policy is _prototype_static and compiled != approval["compiled_sha256"][index]:
                run["blockers"].append("compiled digest is not the approved digest")
            else:
                case_name = f"{item['bench']}/{item['corner']}"
                with _QualificationAllowance(package_deadline=package_deadline) as allowance:
                    try:
                        result = _service().run(design, settings, allowance)
                    except Ended as end:
                        if end.code not in {"OUTPUT_LIMIT", "SAMPLE_LIMIT", "MEMORY", "DISK", "LIMIT"}:
                            raise
                        result = _ended_result(case_name, end, allowance)
                    except Broken:
                        result = {"status": "error", "limitations": [f"{case_name}: solver process ended unexpectedly during qualification"]}
                    except Exception as error:  # noqa: BLE001 - qualification must fail closed
                        result = {"status": "error", "limitations": [type(error).__name__]}
                run = _run_summary(settings, result, compiled)
                run["blockers"].extend(_run_reasons(run, benches[item["bench"]], approval))
                if run["status"] == "simulated" and result.get("compiled_sha256") != compiled:
                    run["blockers"].append("solver compiled digest does not match the compiled digest")
            run["passed"] = not run["blockers"]
            report["runs"].append(run)
    except Ended:
        raise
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
    """Check every case still compiles; reasons() compares the digests with the archived runs."""
    static, _, spec = _automatic_static(design)
    if static or spec is None:
        return [f"simulation: {reason}" for reason in static]
    return [f"simulation: run {index} does not compile"
            for index, item in enumerate(inventory(spec), 1)
            if _compiled_digest(design, _settings(item)) is None]


def recheck_first_article(design: dict) -> list[str]:
    """Recompile against the first-article approval at download time."""
    return _recheck(design, _prototype_static)


def _recheck(design: dict, static_policy) -> list[str]:
    static, approval, spec = static_policy(design)
    if static or approval is None or spec is None:
        return [f"simulation: {reason}" for reason in static]
    reasons = []
    for index, item in enumerate(inventory(spec)):
        if _compiled_digest(design, _settings(item)) != approval["compiled_sha256"][index]:
            reasons.append(f"simulation: run {index + 1} compiled digest changed since approval")
    return reasons


def reasons(report: object, design: dict, revision: str) -> list[str]:
    """Re-derive every requirement from the spec; the supplied report is never trusted."""
    return _reasons(report, design, revision, _automatic_static)


def first_article_reasons(report: object, design: dict, revision: str) -> list[str]:
    """Re-derive the first-article requirements from the spec and approval."""
    return _reasons(report, design, revision, _prototype_static)


def _reasons(report: object, design: dict, revision: str, static_policy) -> list[str]:
    if not isinstance(report, dict):
        return ["simulation: report is malformed"]
    out = []
    if static_policy is _prototype_static:
        if report.get("release") != "first_article":
            out.append("simulation: report is not for first article")
    elif report.get("release") not in (None, "production"):
        out.append("simulation: report is not for production")
    if not _text(revision, 200) or report.get("revision") != revision:
        out.append("simulation: revision does not match the current revision")
    if report.get("design_sha256") != design_digest(design):
        out.append("simulation: design digest does not match the current design")
    if report.get("profile") != "general":
        out.append("simulation: profile is not general")
    if report.get("passed") is not True or report.get("blockers") != []:
        out.append("simulation: not passed or original blockers present")
    if report.get("qualification_state") not in (None, "ran"):
        out.append("simulation: qualification did not run")
    if report.get("open") or report.get("skipped"):
        out.append("simulation: open or skipped cases present")
    static, approval, spec = static_policy(design)
    if static or spec is None or (static_policy is _prototype_static and approval is None):
        return [*out, *(f"simulation: {reason}" for reason in static)]
    if static_policy is _automatic_static:
        if report.get("excluded_studies", []) != _excluded_studies(spec):
            out.append("simulation: excluded studies do not match the specification")
        version = _solver_version()
        if not _text(version, 200) or version.strip().lower() in {"unknown", "unavailable"}:
            return [*out, "simulation: cannot determine the current ngspice solver version"]
        approval = {"solver_version": version}
    expected = inventory(spec)
    if report.get("inventory") != [{"bench": item["bench"], "corner": item["corner"]} for item in expected]:
        out.append("simulation: declared inventory does not match the specification")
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
        compiled = (_compiled_digest(design, _settings(item)) if static_policy is _automatic_static
                    else approval["compiled_sha256"][index - 1])
        if not _digest(compiled) or run.get("compiled_sha256") != compiled:
            out.append(f"simulation: run {index} compiled digest does not match the current digest")
        out.extend(f"simulation: run {index} {problem}" for problem in _run_reasons(run, benches[item["bench"]], approval))
    return out
