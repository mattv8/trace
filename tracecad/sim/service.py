"""Common Lab, MCP and qualification entry points. Never expose solver input."""

import hashlib
import json
import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from . import device_loading, evaluation, generator, models, stress
from .allowance import Allowance, Course
from .connectivity import resolve_elements
from .contracts import (
    DiagnosticSuiteSpec,
    SimulationSpec,
    excess,
    validate_diagnostic_suite,
)
from .devices import current_limitations, known_fault, versions
from .devices.efuse import EFUSE_MODELS, OMITTED_BEHAVIOR_NOTE, inspect_efuse_controls
from .evaluation import DISPLAY_POINTS, Verdict, waveform_digest
from .firmware import replay
from .parameter_ranges import check_case_overrides, inspect_design_overrides
from .tools import THINNED_DISPLAY_NOTE

LIMIT = "Schematic simulation only. Ratings, layout and physical operation require independent review."
DISPLAY_REDUCTION_NOTE = f"{THINNED_DISPLAY_NOTE}; checks use full solver data."
Purpose = Literal["release", "diagnostic"]


def _hash(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _backends() -> list[dict]:
    return [
        {"name": "ngspice", "available": bool(shutil.which("ngspice")), "detail": "OP, DC, AC and transient"},
        {"name": "digital", "available": True, "detail": "Timed four-state logic; no electrical margins"},
    ]


@lru_cache(maxsize=1)
def _schema() -> dict:
    return SimulationSpec.model_json_schema()


def capabilities() -> dict:
    return {
        "backends": _backends(),
        "max_runs": 32, "display_points": DISPLAY_POINTS,
        "firmware": "Ordinary benches replay recorded voltages. Check experiments.firmware_couple for hosted closed-loop execution.",
        "schema": _schema(),
    }


def _corners(bench: dict) -> list[dict]:
    return bench.get("corners") or [{"id": "nominal"}]


def _release_notices(models_by_ref: dict[str, dict]) -> list[dict]:
    """Each known fault or correction once per identified part, separate from its released text."""
    notices = []
    for ref, model in sorted(models_by_ref.items()):
        name = model["kind"]
        if name not in models.DEVICES:
            continue
        version = model["version"]
        prefix = f"{ref}: {model['id']} version {version}: "
        if fault := known_fault(name, version):
            notices.append({"code": "KNOWN_FAULT", "ref": ref, "message": prefix + fault})
        if correction := versions(name)[version].get("limitation_correction"):
            notices.append({"code": "LIMITATION_CORRECTION", "ref": ref, "message": prefix + correction["message"]})
    return notices


def _unnamed_release_digest(name: str, age: int) -> str | None:
    """The digest of a part's last release from before results named their models, or of the one `age` releases before it.

    None means its current version.
    """
    releases = versions(name)
    unnamed = [(version, entry) for version, entry in releases.items() if not entry.get("named_in_results")]
    if not unnamed:
        return None
    version, entry = unnamed[-1 - age] if len(unnamed) > age else unnamed[-1]
    return entry.get("digest") if version != next(reversed(releases)) else None


def _legacy_digests(design: dict, report: dict) -> dict[str, str] | None:
    """Check the whole compilation, never a solver or a product of per-part versions."""
    spec = design["simulation_spec"]
    bindings = spec["bindings"]
    if not report.get("compiled_sha256") or any(b["model"].startswith("private-") for b in bindings.values()):
        return None
    # Before results named their models, packaged devices had three generations: the last release of that time and the two before it.
    # Only an exact compilation counts. A release that was replaced under the same version number cannot be found again.
    tried = []
    for age in range(3):
        candidate = dict(bindings)
        for ref, binding in bindings.items():
            if binding.get("digest") or binding["model"] not in models.DEVICES:
                continue
            if digest := _unnamed_release_digest(binding["model"], age):
                candidate[ref] = {**binding, "digest": digest}
        if candidate in tried:
            continue
        tried.append(candidate)
        try:
            _, _, compiled = _compile({**design, "simulation_spec": {**spec, "bindings": candidate}}, report["settings"])
        except (ValueError, ArithmeticError):
            continue
        if _hash(compiled) == report["compiled_sha256"]:
            return {ref: model["digest"] for ref, model in compiled["models"].items()}
    return None


def archived_diagnostics(report: dict, design: dict | None) -> list[dict]:
    """Later notices only. A revision pins bindings, but does not pin their defaults."""
    digests = report.get("models")
    uncertain = False
    if digests is None:
        bindings = ((design or {}).get("simulation_spec") or {}).get("bindings", {})
        digests = {ref: binding["digest"] for ref, binding in bindings.items() if binding.get("digest")}
        uncertain = design is None
        if any(ref not in digests and b["model"] in models.DEVICES and len(versions(b["model"])) > 1
               for ref, b in bindings.items()):
            reproduced = _legacy_digests(design, report)
            uncertain = reproduced is None
            if reproduced is not None:
                digests = reproduced
    released = {entry["digest"]: {"id": name, "kind": name, "version": version}
                for name in models.DEVICES for version, entry in versions(name).items() if entry.get("digest")}
    identified = {ref: released[digest] for ref, digest in digests.items() if digest in released}
    stored = {(item["code"], item.get("ref")) for item in report.get("diagnostics", [])}
    notices = [item for item in _release_notices(identified) if (item["code"], item["ref"]) not in stored]
    if uncertain:
        notices.append({"code": "UNKNOWN_MODEL_VERSION",
                        "message": "Some model versions could not be recovered. Later fault notices may be missing."})
    return notices


def _bench_info(bench: dict) -> dict:
    return {"id": bench["id"], "corners": [corner["id"] for corner in _corners(bench)],
            **{key: bench.get(key) for key in ("analysis", "duration_s", "step_s")},
            "probes": [{"id": probe["id"], "kind": probe["kind"],
                        **{key: probe[key] for key in ("net", "source", "ref", "observable") if key in probe}}
                       for probe in bench.get("probes", [])],
             "sources": [{key: source.get(key) for key in ("id", "net", "value", "resistance_ohm")} for source in bench.get("sources", [])]}


def _is_boundary_ref(ref: str, spec: dict) -> bool:
    return (ref in (spec.get("boundary_refs") or ())
            or bool(re.fullmatch(r"(?:J|CN|CON|X|TP)[0-9]+[A-Z]?", ref)))


def _probed_nets(benches: list[dict], ground: str, components: list[dict] = ()) -> set[str]:
    nets = set()
    pins = {component["ref"]: component["pins"] for component in components}
    for bench in benches:
        sources = {source["id"]: source for source in bench.get("sources", [])}
        for probe in bench.get("probes", []):
            kind = probe["kind"]
            if kind in {"voltage", "phase", "logic"}:
                nets.update((probe.get("net"), probe.get("return_net")))
            elif kind in {"current", "power"}:
                source = sources.get(probe.get("source"), {})
                nets.update((source.get("net"), source.get("return_net")))
            elif kind == "device_current":
                nets.update(pins.get(probe.get("ref"), {}).values())
    return {net for net in nets if net and net != ground}


def _port_only_coverage(design: dict, resolved: dict, probed_nets: set[str], spec: dict) -> dict:
    items = []
    for component in design.get("components") or ():
        ref = component["ref"]
        if resolved.get(ref, {}).get("kind") != "port":
            continue
        nets = {net for net in component["pins"].values() if net}
        items.append({"ref": ref, "nets": sorted(nets),
                      "role": "boundary" if _is_boundary_ref(ref, spec) else "unresolved",
                      "probed_rails": sorted(nets & probed_nets)})
    items.sort(key=lambda item: (2 if item["role"] == "boundary" else not bool(item["probed_rails"]), item["ref"]))
    return {"total": len(items), "boundary": sum(item["role"] == "boundary" for item in items),
            "unresolved": sum(item["role"] == "unresolved" for item in items),
            "on_probed_rails": sum(item["role"] == "unresolved" and bool(item["probed_rails"]) for item in items),
            "items": items}


def _bench_elements(bench: dict, corner: dict | None = None) -> list[dict]:
    corner = corner or {}
    elements = []
    used_ids = {item["id"] for kind in ("loads", "sources") for item in bench.get(kind, []) if item.get("id")}
    for kind in ("load", "source"):
        for index, element in enumerate(bench.get(f"{kind}s", []), 1):
            if kind == "source":
                unit = "A" if element["kind"] == "current" else "V"
                if element["kind"] == "pwl":
                    values = [point[1] for point in element["points"]]
                    value = f"{min(values):g}..{max(values):g}"
                else:
                    value = f'{corner.get("sources", {}).get(element["id"], element["value"]):g}'
                summary = f'{value} {unit} {element["kind"]}'
            else:
                parts = []
                scale = (corner.get("load_scale") or {}).get(element.get("id"), 1)
                if element.get("current"):
                    current = element["current"]
                    if current["kind"] == "pwl":
                        values = [point[1] * scale for point in current["points"]]
                        value = f"{min(values):g}..{max(values):g}"
                    else:
                        value = f'{current["value"] * scale:g}'
                    parts.append(f'{value} A {current["kind"]}')
                if element.get("resistance_ohm") is not None and scale:
                    parts.append(f'{element["resistance_ohm"] / scale:g} Ω')
                if element.get("capacitance_f") is not None:
                    parts.append(f'{element["capacitance_f"]:g} F')
                summary = ", ".join(parts)
                if not summary:
                    continue
            identifier = element.get("id")
            if not identifier:
                identifier = f"load-{index}"
                while identifier in used_ids:
                    identifier += "-"
                used_ids.add(identifier)
            elements.append({"id": identifier, "kind": kind,
                             "net": element["net"], "summary": summary})
    return elements


def _bench_coverage(design: dict, info: dict, bench: dict, resolved: dict) -> tuple[dict, list[dict]]:
    spec = design.get("simulation_spec") or {}
    probed = set() if bench.get("analysis") == "digital" else _probed_nets([bench], spec.get("ground", ""), design.get("components") or ())
    port_only = _port_only_coverage(design, resolved, probed, spec)
    affected = [item for item in port_only["items"] if item["role"] == "unresolved" and item["probed_rails"]]
    diagnostics = list(info["diagnostics"])
    if affected:
        refs = sorted(item["ref"] for item in affected)
        nets = sorted({net for item in affected for net in item["probed_rails"]})
        diagnostics.append({"code": "PORT_ONLY_PROBED",
                            "message": f"Unmodeled port-only bindings ({', '.join(refs)}) attach to probed rails "
                                       f"({', '.join(nets)}); pin mapping models no load current, regulation, clamping or switching."})
    return {**info["coverage"], "port_only": port_only}, diagnostics


def _suite(design: dict, diagnostic_spec: dict | DiagnosticSuiteSpec | None) -> DiagnosticSuiteSpec | None:
    """The companion suite, checked against its design. Without one only release benches exist."""
    if diagnostic_spec is None:
        return None
    try:
        spec = diagnostic_spec if isinstance(diagnostic_spec, DiagnosticSuiteSpec) else DiagnosticSuiteSpec.model_validate(diagnostic_spec)
        return validate_diagnostic_suite(spec, design)
    except ValueError as error:  # Pydantic's ValidationError is a ValueError too.
        failure = ValueError("DIAGNOSTIC_SUITE: the diagnostic suite does not fit this design")
        failure.add_note(str(error)[:500])
        raise failure from error


def _listed(release_benches: list[dict], suite: DiagnosticSuiteSpec | None) -> list[tuple[dict, Purpose]]:
    """Release benches first, then diagnostic ones."""
    diagnostic = [] if suite is None else [bench.model_dump(exclude_none=True) for bench in suite.testbenches]
    return [(bench, "release") for bench in release_benches] + [(bench, "diagnostic") for bench in diagnostic]


def inspect_design(design: dict, *, diagnostic_spec: dict | DiagnosticSuiteSpec | None = None,
                   diagnostic_suite_digest: str | None = None) -> dict:
    suite = _suite(design, diagnostic_spec)
    report = _inspect(design, suite, diagnostic_suite_digest)
    spec = design.get("simulation_spec") or {}
    bindings = spec.get("bindings", {})
    resolved = {}
    for component in design.get("components") or ():
        ref = component["ref"]
        if component.get("assembly") == "board-only" or ref not in bindings:
            continue
        try:
            resolved[ref] = models.resolve(component, bindings[ref])
        except ValueError:
            continue
    overrides, diagnostics = inspect_design_overrides(design, resolved, _listed(spec.get("testbenches", []), suite))
    report["coverage"]["parameter_overrides"] = overrides
    report["diagnostics"].extend(diagnostics)
    return report


def _inspect(design: dict, suite: DiagnosticSuiteSpec | None, diagnostic_suite_digest: str | None) -> dict:
    spec = design.get("simulation_spec") or {}
    bindings = spec.get("bindings", {})
    parts, diagnostics, missing, unverified, resolved = [], [], [], [], {}
    terminals = total = 0
    for component in design.get("components") or ():
        if component.get("assembly") == "board-only":
            continue
        ref = component["ref"]
        count = sum(bool(net) for net in component["pins"].values())
        total += count
        binding = bindings.get(ref)
        try:
            if not binding:
                raise ValueError("No model bound")
            model = models.resolve(component, binding)
        except ValueError as error:
            missing.append(ref)
            diagnostics.append({"code": "INVALID_BINDING" if binding else "MISSING_BINDING",
                                "ref": ref, "message": f"{ref}: {error}"})
            parts.append({"ref": ref, "model": str(error), "fidelity": "unsupported", "source": ""})
            continue
        terminals += count
        resolved[ref] = model
        for terminal in model.get("optional_open", ()):
            pad = binding["pin_map"][terminal]
            if not component["pins"][pad]:
                diagnostics.append({"code": "OPEN_TERMINAL", "ref": ref,
                                    "message": f"{ref} pad {pad} ({terminal}) is open; no termination is simulated."})
        if not model["verified"]:
            unverified.append(ref)
        controls = model.get("control_pins") or inspect_efuse_controls(design, ref, component, binding, model)
        if model["kind"] in EFUSE_MODELS:
            diagnostics.append({"code": "OMITTED_BEHAVIOR", "ref": ref,
                                "message": f"{ref}: {OMITTED_BEHAVIOR_NOTE}"})
        behavioral = model["kind"] in models.DEVICES or model["kind"] in {"digital", "regulator", "opamp", "comparator"}
        fidelity = "port" if model["kind"] == "port" else "behavioral" if behavioral else "spice"
        parts.append({"ref": ref, "model": model["id"], "fidelity": fidelity,
                      **{key: model[key] for key in ("digest", "source", "verified", "private", "effects")},
                      **({"state_codes": model["state_codes"]} if "state_codes" in model else {}),
                      "mpn": model.get("mpn"), "footprint": model.get("footprint"), "pins": binding["pin_map"],
                      **({"shared_pads": binding["shared_pads"]} if binding.get("shared_pads") else {}),
                      **({"control_pins": controls} if controls else {}),
                      "limitations": current_limitations(model)})
    board_only = {component["ref"] for component in design["components"]
                  if component.get("assembly") == "board-only"}
    for ref in sorted(bindings.keys() - {p["ref"] for p in parts}):
        message = ("board-only component; remove its binding with testbench_apply"
                   if ref in board_only else "component removed")
        diagnostics.append({"code": "EXTRA_BINDING", "ref": ref, "message": f"{ref}: {message}"})
    listed = _listed(spec.get("testbenches", []), suite)
    benches = [{**_bench_info(bench), "purpose": purpose, "elements": _bench_elements(bench)} for bench, purpose in listed]
    release = [bench for bench in benches if bench["purpose"] == "release"]
    first = next(iter(release or benches), None)
    defaults = {"bench": first["id"], "corner": first["corners"][0]} if first else {}
    if not benches:
        diagnostics.append({"code": "NO_BENCH", "message": "Declare a testbench to run this design."})
    diagnostics += _release_notices(resolved)
    if unverified:
        diagnostics.append({"code": "UNVERIFIED", "message": "Model approximations are exploratory; qualification requires independent evidence."})
    required = set(spec.get("requirements", {}))
    exercised = {a["requirement"] for b in spec.get("testbenches", []) for a in b.get("assertions", [])}
    coverage = {"resolved": len(parts) - len(missing), "total": len(parts), "missing": missing,
                "unlocked": sorted(ref for ref, b in bindings.items() if not b.get("digest")),
                "requirements": {"covered": len(required & exercised), "total": len(required)},
                "runs": sum(len(b["corners"]) for b in release),
                "unverified": unverified,
                "terminals": {"covered": terminals, "total": total},
                "port_only": _port_only_coverage(
                    design, resolved, _probed_nets([bench for bench, _ in listed], spec.get("ground", ""), design["components"]), spec)}
    report = {"profile": "general", "defaults": defaults, "benches": benches, "models": parts,
              "coverage": coverage, "diagnostics": diagnostics, "backends": _backends()}
    if suite is not None:
        report["diagnostic_suite"] = {"digest": diagnostic_suite_digest,
                                      "benches": [bench for bench in benches if bench["purpose"] == "diagnostic"],
                                      "requirements": suite.requirements}
    return report


def _select(benches: list[tuple[dict, Purpose]], settings: dict) -> tuple[dict, dict, Purpose]:
    if set(settings) - {"bench", "corner"} - generator.KEYS:
        raise ValueError("SETTINGS: select a declared bench and corner, and a generator if you want one")
    if not benches:
        raise ValueError("NO_BENCH: no testbench declared")
    if "bench" in settings:
        chosen = next((item for item in benches if item[0]["id"] == settings["bench"]), None)
    else:
        chosen = next((item for item in benches if item[1] == "release"), benches[0])
    if not chosen:
        raise ValueError("UNKNOWN_BENCH: select a declared testbench")
    bench, purpose = chosen
    corners = _corners(bench)
    corner = next((c for c in corners if c["id"] == settings.get("corner", corners[0]["id"])), None)
    if not corner:
        raise ValueError("UNKNOWN_CORNER: select a declared corner")
    return bench, corner, purpose


@dataclass(frozen=True)
class Case:
    """What one run compiles: the validated design, and its bench and corner with a generator applied."""

    design: dict
    bench: dict
    corner: dict
    generator: generator.Generator | None
    excess: str | None = None  # Why only a run with an allowance may solve it.
    purpose: Purpose = "release"
    diagnostic_suite_digest: str | None = None  # Set only for a diagnostic bench.


def prepare(design: dict, settings: dict, *, diagnostic_spec: dict | DiagnosticSuiteSpec | None = None,
            diagnostic_suite_digest: str | None = None) -> Case:
    return _prepare(design, settings, _suite(design, diagnostic_spec), diagnostic_suite_digest)


def _prepare(design: dict, settings: dict, suite: DiagnosticSuiteSpec | None, diagnostic_suite_digest: str | None) -> Case:
    if not design.get("simulation_spec"):
        raise ValueError("NO_SPEC: declare a simulation specification")
    spec = SimulationSpec.model_validate(design["simulation_spec"]).model_dump(exclude_none=True)
    bench, corner, purpose = _select(_listed(spec["testbenches"], suite), settings)
    design = {**design, "simulation_spec": {**spec, "requirements": suite.requirements, "assumed_requirements": None}
              if purpose == "diagnostic" else spec}
    digest = diagnostic_suite_digest if purpose == "diagnostic" else None
    too_much = excess(bench)
    bench = replay(design, bench)
    connected = None
    if generator.is_wanted(settings):
        bench, corner, connected = generator.apply(design, bench, corner, settings)
        too_much = too_much or connected.excess
    return Case(design, bench, corner, connected, too_much, purpose, digest)


def _compile(design: dict, settings: dict, suite: DiagnosticSuiteSpec | None = None,
             diagnostic_suite_digest: str | None = None) -> tuple[dict, dict, dict]:
    return _compile_case(_prepare(design, settings, suite, diagnostic_suite_digest))


def _compile_case(case: Case) -> tuple[dict, dict, dict]:
    bench, corner, compiled = _compile_bench(case)
    if case.purpose == "diagnostic":
        compiled.update(purpose=case.purpose, diagnostic_suite_digest=case.diagnostic_suite_digest)
    return bench, corner, compiled


def _compile_bench(case: Case) -> tuple[dict, dict, dict]:
    design, bench, corner = case.design, case.bench, case.corner
    spec = design["simulation_spec"]
    if not bench["probes"]:
        raise ValueError("NO_PROBES: select at least one observable")
    gates = {ref for ref, b in spec["bindings"].items() if b["model"] == "digital"}
    if gates != {g["ref"] for g in bench.get("digital", {}).get("gates", [])}:
        raise ValueError("DIGITAL_BINDING: every digital part needs exactly one gate")
    if bench["analysis"] == "digital":
        from .backends import digital

        parts = resolve_elements(design, corner)
        if (not gates or any(p.kind not in {"port", "digital"} for p in parts) or bench["sources"] or bench["loads"]
                or spec.get("interconnect")):
            raise ValueError("DIGITAL_ONLY: use transient analysis for electrical components and extracted copper")
        nets = {net for c in design["components"] for net in c["pins"].values() if net}
        if any(i.get("net") not in nets for i in bench["digital"]["events"] + bench["probes"]):
            raise ValueError("UNKNOWN_NET: every digital event and probe must target a circuit net")
        digital.validate(design, bench, corner)
        return bench, corner, {"models": {p.ref: p.manifest for p in parts},
                               "digital": bench, "bindings": spec["bindings"],
                               "pads": {c["ref"]: c["pins"] for c in design["components"]}}
    from .compiler import compile_circuit

    compiled = compile_circuit(design, bench, corner)
    if bench.get("digital"):
        from .backends.mixed import lower

        compiled = lower(design, bench, corner, compiled)
    if case.generator:
        compiled["generator"] = case.generator.report
    return bench, corner, compiled


def _echo(bench: dict, corner: dict, settings: dict) -> dict:
    return {"bench": bench["id"], "corner": corner["id"], **{key: settings[key] for key in settings if key in generator.KEYS}}


def _generated(compiled: dict) -> dict:
    return {"generator": compiled["generator"]} if "generator" in compiled else {}


def _device_provenance(design: dict, compiled: dict) -> dict:
    bindings = design["simulation_spec"]["bindings"]
    components_by_ref = {component["ref"]: component for component in design.get("components") or ()}
    provenance = {}
    for ref, model in compiled["models"].items():
        if not (((model.get("mpn") and model["kind"] in models.DEVICES)
                 or bindings[ref].get("shared_pads") or model["kind"] in EFUSE_MODELS)
                and not model.get("private") and not model["id"].startswith("private-")):
            continue
        controls = model.get("control_pins") or inspect_efuse_controls(
            design, ref, components_by_ref.get(ref, {}), bindings[ref], model)
        provenance[ref] = {
            "model": model["id"], "version": model["version"], "digest": model["digest"],
            "mpn": model.get("mpn"), "footprint": model.get("footprint"), "pins": bindings[ref]["pin_map"],
            "source": model["source"], "verified": model["verified"], "limitations": model["limitations"],
            **({"shared_pads": bindings[ref]["shared_pads"]} if bindings[ref].get("shared_pads") else {}),
            **({"control_pins": controls} if controls else {}),
        }
    return provenance


def _blocked(error: ValueError, info: dict, design: dict | None = None) -> dict:
    from .backends.ngspice import TimestepTooSmall

    message, notes = str(error)[:500], getattr(error, "__notes__", [])
    detail = {}
    if isinstance(error, TimestepTooSmall):
        if error.time_s is not None:
            detail["time_s"] = error.time_s
            message += f" at {error.time_s:.9g} s"
        net = getattr(error, "public_net", None)
        if net is None and design is not None and error.node is not None:
            from .connectivity import graph

            try:
                net = next((name for name, node in graph(design)["nodes"].items() if node == error.node), None)
            except (ValueError, KeyError, TypeError):
                net = None
        if net is not None:
            detail["net"] = net
            message += f" near net {net}"
    code = message.partition(":")[0]
    return {"status": "unavailable", "engine": "none", "settings": {}, "axis": "s", "x": [],
            "events": [], "checks": [], "traces": [], "limitations": [message, *notes, LIMIT],
            "coverage": info["coverage"], "diagnostics": [*info["diagnostics"], {
                "code": code if code.isupper() else "SIMULATION_ERROR", "message": message, **detail,
                **({"source": error.source} if isinstance(error, generator.Conflict) else {})}]}


def _unmodeled(design: dict, settings: dict, suite: DiagnosticSuiteSpec | None, diagnostic_suite_digest: str | None) -> list[dict]:
    from .placement import unmodeled_drivers

    case = _prepare(design, settings, suite, diagnostic_suite_digest)
    return [{"code": "GENERATOR_UNMODELED_DRIVER", "ref": ref,
             "message": f"{ref}.{pad} may also drive this net. It has no model, so the result ignores it."}
            for ref, pad in unmodeled_drivers(case)]


def compile_report(design: dict, settings: dict, *, diagnostic_spec: dict | DiagnosticSuiteSpec | None = None,
                   diagnostic_suite_digest: str | None = None) -> dict:
    try:
        suite = _suite(design, diagnostic_spec)
    except ValueError as error:
        return _blocked(error, inspect_design(design))
    info = _inspect(design, suite, diagnostic_suite_digest)
    try:
        bench, corner, compiled = _compile(design, settings, suite, diagnostic_suite_digest)
    except ValueError as error:
        return _blocked(error, info)
    resolved = {ref: {"parameters": model["parameters"], "pin_map": design["simulation_spec"]["bindings"][ref]["pin_map"],
                      "effects": model["effects"], "kind": model["kind"]} for ref, model in compiled["models"].items()}
    coverage, diagnostics = _bench_coverage(design, info, bench, compiled["models"])
    diagnostics += check_case_overrides(design, bench, corner, compiled["models"])
    return {"status": "compiled", "settings": _echo(bench, corner, settings), **_generated(compiled),
            "purpose": compiled.get("purpose", "release"), "diagnostic_suite_digest": compiled.get("diagnostic_suite_digest"),
            "design_sha256": _hash(design), "resolved": resolved,
            "analysis": bench["analysis"], "coverage": coverage, "diagnostics": diagnostics,
            "bench_elements": _bench_elements(bench, corner),
            "bench_elements_note": "Explicit bench loads and sources do not stand in for unmodeled behaviors of port-only parts.",
            "models": {ref: m["digest"] for ref, m in compiled["models"].items()},
            "compiled_sha256": _hash(compiled)}


@dataclass(frozen=True)
class Solution:
    """One solved bench with every solver sample, for analysis beyond the stored report."""

    bench: dict
    corner: dict
    compiled: dict
    wave: dict

    @property
    def compiled_sha256(self) -> str:
        return _hash(self.compiled)

    @property
    def waveform_sha256(self) -> str:
        return waveform_digest(self.wave)

    def checks(self) -> list[dict]:
        return evaluation.checks(self.bench, self.compiled, self.wave)


@contextmanager
def _with_notes(compiled: dict) -> Iterator[None]:
    try:
        yield
    except ArithmeticError as error:
        raise ValueError(str(error)) from error
    except ValueError as error:
        from .backends.ngspice import TimestepTooSmall

        if isinstance(error, TimestepTooSmall):
            error.public_net = getattr(compiled, "node_nets", {}).get(error.node)
        # What the compiler noted often says why the solver stopped.
        for note in compiled.get("limitations", []):
            error.add_note(note)
        raise


def solve(design: dict, settings: dict, timeout_s: float | None = None, *,
          allowance: Allowance | None = None, record: bool = False, diagnostic_spec: dict | DiagnosticSuiteSpec | None = None,
          diagnostic_suite_digest: str | None = None) -> Solution:
    """Solve the selected bench and corner, or raise ValueError with the reason it cannot run.

    With an allowance the run may take any number of samples, all of which end up in the memory of this process. `record`
    then leaves a record of all currents in its folder. `run` needs little memory for the same.
    """
    return _solve(design, settings, _suite(design, diagnostic_spec), diagnostic_suite_digest, timeout_s,
                  allowance=allowance, record=record)


def _solve(design: dict, settings: dict, suite: DiagnosticSuiteSpec | None, diagnostic_suite_digest: str | None,
           timeout_s: float | None = None, *, allowance: Allowance | None = None, record: bool = False) -> Solution:
    case = _prepare(design, settings, suite, diagnostic_suite_digest)
    if allowance is None and case.excess:
        raise ValueError(case.excess)
    bench, corner, compiled = _compile_case(case)
    with _with_notes(compiled):
        if allowance is not None:
            wave = _metered_wave(case, compiled, Course(allowance), record)
        elif bench["analysis"] == "digital":
            wave = evaluation.digital_wave(design, bench, corner)
        else:
            from .backends import ngspice

            wave = ngspice.run(compiled, bench, timeout_s=timeout_s)
        return Solution(bench, corner, compiled, wave)


def _metered_wave(case: Case, compiled: dict, course: Course, record: bool) -> dict:
    from . import metered  # Each worker of a study would load it for nothing.

    if case.bench["analysis"] == "digital":
        return metered.digital_wave(case.design, case.bench, case.corner, course)
    with metered.solved(compiled, _hash(compiled), case.bench, course, _recorded(case, compiled) if record else None) as solved:
        return solved.wave()


def _recorded(case: Case, compiled: dict) -> list[str] | None:
    from .record import vectors

    try:
        return vectors(case, compiled)
    except ValueError:
        return None  # Such a circuit has no currents to record.


def _judged(design: dict, settings: dict, suite: DiagnosticSuiteSpec | None, diagnostic_suite_digest: str | None) -> tuple[dict, dict, dict, Verdict]:
    case = _prepare(design, settings, suite, diagnostic_suite_digest)
    if case.excess:
        raise ValueError(case.excess)
    bench, corner, compiled = _compile_case(case)
    targets = stress.prepare_stress_targets(design, bench, corner, compiled["models"])
    with _with_notes(compiled):
        if bench["analysis"] == "digital":
            wave = evaluation.digital_wave(design, bench, corner)
            return bench, corner, compiled, evaluation.judge(bench, compiled, wave, targets)
        from .backends import ngspice

        plan = device_loading.plan_loading(compiled, bench, corner)
        wave, sensed = ngspice.run_sensed(compiled, bench, sensed=device_loading.sensed_vectors(plan))
        return bench, corner, compiled, evaluation.judge(
            bench, compiled, wave, targets, loading_plan=plan, sensed=sensed, corner=corner)


def _judged_within(allowance: Allowance, design: dict, settings: dict, record: bool, suite: DiagnosticSuiteSpec | None,
                   diagnostic_suite_digest: str | None) -> tuple[dict, dict, dict, Verdict]:
    from . import metered

    case = _prepare(design, settings, suite, diagnostic_suite_digest)
    course = Course(allowance)
    bench, corner, compiled = _compile_case(case)
    targets = stress.prepare_stress_targets(case.design, bench, corner, compiled["models"])
    with _with_notes(compiled):
        if bench["analysis"] == "digital":
            return bench, corner, compiled, metered.judged_digital(case.design, bench, corner, compiled, course, targets)
        plan = device_loading.plan_loading(compiled, bench, corner)
        with metered.solved(compiled, _hash(compiled), bench, course, _recorded(case, compiled) if record else None,
                            targets, loading_plan=plan, corner=corner) as solved:
            return bench, corner, compiled, solved.judged()


def enrich_checks(spec: dict, checks: list[dict]) -> list[dict]:
    """Attach declared requirement text and assumption status to report checks."""
    return [{**check, "requirement_text": spec["requirements"][check["requirement"]],
             "assumed": check["requirement"] in (spec.get("assumed_requirements") or [])}
            if check.get("requirement") in spec.get("requirements", {}) else check for check in checks]


def run(design: dict, settings: dict, allowance: Allowance | None = None, record: bool = False, *,
        diagnostic_spec: dict | DiagnosticSuiteSpec | None = None, diagnostic_suite_digest: str | None = None) -> dict:
    """The report of the selected bench and corner. A circuit that cannot run gives one that says why.

    Lab uses a project/host allowance and qualification uses fixed release bounds; studies, gates and closed loops run
    without an allowance. With one, the run ends when it is done or by the exception `Ended`. `record` then leaves
    `record.raw` and `record.json` in the folder of the allowance, for the currents of all pads.
    A diagnostic bench of `diagnostic_spec` runs only when named; its report says so with `purpose` and the suite digest.
    """
    try:
        suite = _suite(design, diagnostic_spec)
    except ValueError as error:
        return _blocked(error, inspect_design(design))
    info = _inspect(design, suite, diagnostic_suite_digest)
    try:
        bench, corner, compiled, verdict = (
            _judged(design, settings, suite, diagnostic_suite_digest) if allowance is None
            else _judged_within(allowance, design, settings, record, suite, diagnostic_suite_digest))
    except ValueError as error:
        return _blocked(error, info, design)
    wave = verdict.wave
    limitations = [LIMIT, *compiled.get("limitations", []), *wave["limitations"]]
    limitations.extend(note for m in compiled["models"].values() for note in current_limitations(m))
    if design["simulation_spec"].get("firmware"):
        limitations.append("Recorded GPIO replay, not live firmware execution or feedback.")
    if "generator" in compiled:
        limitations.append("A signal generator drives this run beside or instead of the declared sources. It never counts for qualification.")
    if info["coverage"]["unverified"]:
        limitations.append("Unverified models: results apply to the declared approximations only.")
    limitations = list(dict.fromkeys(limitations))
    if verdict.samples > len(wave["x"]):
        limitations.append(DISPLAY_REDUCTION_NOTE)
    check_spec = suite.model_dump() if compiled.get("purpose") == "diagnostic" and suite else design["simulation_spec"]
    checks = enrich_checks(check_spec, verdict.checks)
    coverage, diagnostics = _bench_coverage(design, info, bench, compiled["models"])
    diagnostics += check_case_overrides(design, bench, corner, compiled["models"])
    loading = list(getattr(verdict, "device_loading", ()) or ())
    probe_summaries = getattr(verdict, "probe_summaries", [])
    stress_advisories = getattr(verdict, "stress_advisories", [])
    report = {**wave, "status": "simulated", "waveform_sha256": verdict.waveform_sha256,
            "compiled_sha256": _hash(compiled),
            "models": {ref: model["digest"] for ref, model in compiled["models"].items()},
            "device_provenance": _device_provenance(design, compiled),
            "checks": checks, "probe_summaries": probe_summaries, "limitations": limitations,
            "device_loading": loading,
            **({"stress_advisories": stress_advisories} if stress_advisories else {}),
            "settings": _echo(bench, corner, settings), **_generated(compiled),
            "purpose": compiled.get("purpose", "release"), "diagnostic_suite_digest": compiled.get("diagnostic_suite_digest"),
            "coverage": coverage, "bench_elements": _bench_elements(bench, corner),
            "bench_elements_note": "Explicit bench loads and sources do not stand in for unmodeled behaviors of port-only parts.",
            "diagnostics": diagnostics + device_loading.loading_diagnostics(loading) + (
                _unmodeled(design, settings, suite, diagnostic_suite_digest) if "generator" in compiled else [])}
    places = getattr(verdict, "even_places", [])
    if places:
        from ..lab_results import MAX_REPORT

        empty = {**report, "x": [], "traces": [{**trace, "values": []} for trace in report["traces"]]}
        size = len(json.dumps(empty).encode("utf-8")) + 26 * len(report["x"]) * (len(report["traces"]) + 1)
        if size + 65_536 > MAX_REPORT:
            report["x"] = [report["x"][index] for index in places]
            report["traces"] = [{**trace, "values": [trace["values"][index] for index in places]}
                                for trace in report["traces"]]
            if DISPLAY_REDUCTION_NOTE not in report["limitations"]:
                report["limitations"].append(DISPLAY_REDUCTION_NOTE)
    return report
