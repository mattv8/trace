"""Simulates every declared case of a general design for a package run, and lists what its owner should know.

The list holds the cases that failed or gave no result, those that did not run, and what the results leave out or only
assume. Nothing here decides about the package: the project owner does, with this list in front of them.
"""

import math
import re
import time
from collections.abc import Iterable, Iterator
from typing import NamedTuple

from pydantic import ValidationError

from ..qualification import LIMITATION, design_digest
from . import models
from .contracts import Assertion, Binding, Corner, SimulationSpec
from .devices import known_fault

BUDGET_S = 300
NOMINAL = "nominal"
RELEASE = "release"  # Every run here belongs to a release bench of the design; diagnostic benches never run in a package.
PASSIVE_MODELS = frozenset({"resistor", "capacitor", "inductor"})
_UNREADABLE = "The simulation_spec of this design is missing or invalid, so nothing was simulated."


class _Cause(NamedTuple):
    """Why something is on the list, for one name and for several. `{n}` stands for the number of names."""

    one: str
    many: str
    failed: bool = False


Finding = tuple[_Cause, str | None]  # The cause, and the name that it applies to if there is one.

_OUT_OF_TIME = f"did not run, because the package run stops simulating after {BUDGET_S // 60} minutes."
_NO_TIME = _Cause(f"1 case {_OUT_OF_TIME}", f"{{n}} cases {_OUT_OF_TIME}")
NOT_RUN = _OUT_OF_TIME  # The text that the open list gives a case that the time budget left out.
_NO_BENCH = _Cause(*["No bench simulates this design."] * 2)
_NO_ASSERTIONS = _Cause("1 bench checks nothing.", "{n} benches check nothing.")
_NO_BOUND = _Cause("1 check has no minimum or maximum.", "{n} checks have no minimum or maximum.")
_NOT_ASSERTED = _Cause("1 requirement is not checked by any bench.", "{n} requirements are not checked by any bench.")
_NO_SOURCE = _Cause("1 requirement does not say where it comes from.", "{n} requirements do not say where they come from.")
_NO_MODEL = _Cause("1 part has no simulation model.", "{n} parts have no simulation model.")
_NO_PART = _Cause("1 model belongs to a part that is not in the design.", "{n} models belong to parts that are not in the design.")
_UNRESOLVED = _Cause("1 part model can't be loaded.", "{n} part models can't be loaded.")
_KNOWN_FAULT = _Cause("1 part model has a known fault.", "{n} part models have a known fault.")
_PACKAGED = _Cause("1 part model comes from a datasheet. Nobody compared it with the real part.",
                   "{n} part models come from datasheets. Nobody compared them with the real parts.")
_GENERIC = _Cause("1 part model stands for no particular product.", "{n} part models stand for no particular product.")
_DIGITAL_MODEL = _Cause("1 part model describes logic and timing only, no voltages or currents.",
                        "{n} part models describe logic and timing only, no voltages or currents.")
_PRIVATE = _Cause("1 part model is private, so nobody else can check it.", "{n} part models are private, so nobody else can check them.")
_DIGITAL_BENCH = _Cause("1 bench checks logic and timing only, no voltages or currents.",
                        "{n} benches check logic and timing only, no voltages or currents.")
_BINDING_VALUE = _Cause("1 part uses another value than the parts list.", "{n} parts use another value than the parts list.")
_CORNER_VALUE = _Cause("1 case uses other part values than the parts list.", "{n} cases use other part values than the parts list.")
_VARIATION = _Cause("1 case changes the source or the load.", "{n} cases change the source or the load.")
_BROKEN_PART = _Cause("1 case breaks a part on purpose.", "{n} cases break a part on purpose.")
_CROPPED = _Cause("1 bench does not record the whole run.", "{n} benches do not record the whole run.")
_PADS = _Cause("1 bench drives pins with a simplified pad model.", "{n} benches drive pins with a simplified pad model.")
_REPLAY = _Cause(*["The firmware is a recording of its outputs. It does not react to the circuit."] * 2)
_COUPLING = _Cause("1 closed loop of firmware and circuit is not part of the package run.",
                   "{n} closed loops of firmware and circuit are not part of the package run.")
_COPPER = _Cause(*["The resistance and inductance of the copper are calculated from the layout, not measured."] * 2)
_STUDY = _Cause("1 study is not part of the package run.", "{n} studies are not part of the package run.")


def inventory(spec: SimulationSpec) -> list[dict]:
    """Every case the spec declares, in order. A bench without corners has one."""
    return [{"bench": bench.id, "corner": corner} for bench in spec.testbenches
            for corner in [corner.id for corner in bench.corners] or [NOMINAL]]


def _case_name(case: dict) -> str:
    return f"{case['bench']}/{case['corner']}"


def _ref_order(ref: str) -> list[int | str]:
    """C2 comes before C10."""
    return [int(piece) if piece.isdecimal() else piece.lower() for piece in re.split(r"(\d+)", ref)]


def _model_finding(ref: str, binding: Binding, component: dict | None) -> Finding | None:
    """The one thing to know about the model of a part, the most serious first."""
    if component is None:
        return _NO_PART, f"{ref} {binding.model}"
    try:
        manifest = models.resolve(component, binding.model_dump(mode="json", exclude_none=True))
    except (ValueError, TypeError, KeyError, OSError):
        return _UNRESOLVED, f"{ref} {binding.model}"
    kind = manifest["kind"]
    if manifest["private"]:
        cause = _PRIVATE
    elif kind == "digital":
        cause = _DIGITAL_MODEL
    elif kind not in models.DEVICES:
        return None
    elif known_fault(kind, manifest["version"]):
        cause = _KNOWN_FAULT
    else:
        cause = _PACKAGED if manifest["mpn"] else _GENERIC
    return cause, f"{ref} {kind}"


def _is_bounded(assertion: Assertion) -> bool:
    return assertion.minimum is not None or assertion.maximum is not None


def _coverage_findings(spec: SimulationSpec) -> Iterator[Finding]:
    """Benches, checks and requirements that prove nothing."""
    if not spec.testbenches:
        yield _NO_BENCH, None
    checked = set()
    for bench in spec.testbenches:
        if not bench.assertions:
            yield _NO_ASSERTIONS, bench.id
        for assertion in bench.assertions:
            checked.add(assertion.requirement)
            if not _is_bounded(assertion):
                yield _NO_BOUND, f"{bench.id}/{assertion.id}"
    yield from ((_NOT_ASSERTED, requirement) for requirement in spec.requirements if requirement not in checked)
    yield from ((_NO_SOURCE, requirement) for requirement, source in spec.requirements.items() if not source.strip())


def _part_findings(spec: SimulationSpec, components: dict[str, dict]) -> Iterator[Finding]:
    yield from ((_NO_MODEL, ref) for ref in sorted(components.keys() - spec.bindings.keys(), key=_ref_order))
    for ref in sorted(spec.bindings, key=_ref_order):
        if finding := _model_finding(ref, spec.bindings[ref], components.get(ref)):
            yield finding


def _listed_values(spec: SimulationSpec, components: dict[str, dict]) -> dict[str, float | None]:
    """The value of each passive part in the parts list, or None if it states no number."""
    values = {}
    for ref in sorted(spec.bindings, key=_ref_order):
        binding = spec.bindings[ref]
        if binding.model in PASSIVE_MODELS:
            try:
                resolved = models.resolve(components.get(ref), {"model": binding.model, "pin_map": binding.pin_map})
                values[ref] = resolved["parameters"]["value"]
            except ValueError:
                values[ref] = None
    return values


def _differs(value: float | None, listed: float | None) -> bool:
    return value is not None and (listed is None or not math.isclose(value, listed))


def _corner_findings(corner: Corner, name: str, listed: dict[str, float | None], packaged: set[str]) -> Iterator[Finding]:
    if corner.variations or any(_differs(corner.parameters.get(ref, {}).get("value"), value) for ref, value in listed.items()):
        yield _CORNER_VALUE, name
    if corner.source_resistance_ohm or corner.source_inductance_h or corner.load_scale:
        yield _VARIATION, name
    if packaged & corner.faults.keys():
        yield _BROKEN_PART, name


def _condition_findings(spec: SimulationSpec, components: dict[str, dict]) -> Iterator[Finding]:
    """Where a bench or a case differs from the board as it is drawn."""
    listed = _listed_values(spec, components)
    packaged = {ref for ref, binding in spec.bindings.items() if binding.model in models.DEVICES}
    yield from ((_BINDING_VALUE, ref) for ref, value in listed.items() if _differs(spec.bindings[ref].parameters.get("value"), value))
    for bench in spec.testbenches:
        if bench.digital is not None or bench.analysis == "digital":
            yield _DIGITAL_BENCH, bench.id
        if bench.solver is not None and bench.solver.record_from_s:
            yield _CROPPED, bench.id
        if bench.pads:
            yield _PADS, bench.id
        for corner in bench.corners:
            yield from _corner_findings(corner, _case_name({"bench": bench.id, "corner": corner.id}), listed, packaged)


def _scope_findings(spec: SimulationSpec) -> Iterator[Finding]:
    """What the results rest on beside the circuit, and what the package run leaves out."""
    if spec.firmware is not None:
        yield _REPLAY, spec.firmware.target
    yield from ((_COUPLING, coupling.id) for coupling in spec.couplings or [])
    yield from ((_COPPER, network.id) for network in spec.interconnect or [])
    yield from ((_STUDY, study.id) for study in spec.studies or [])


def _design_findings(design: dict, spec: SimulationSpec) -> Iterator[Finding]:
    """Every gap and assumption that shows without running anything."""
    components = {component["ref"]: component for component in design.get("components", [])}
    yield from _coverage_findings(spec)
    yield from _part_findings(spec, components)
    yield from _condition_findings(spec, components)
    yield from _scope_findings(spec)


def _run_findings(spec: SimulationSpec, runs: list[dict]) -> Iterator[Finding]:
    """What went wrong in the cases that ran."""
    benches = {bench.id: bench for bench in spec.testbenches}
    for run in runs:
        bench, corner = run["settings"]["bench"], run["settings"]["corner"]
        if run["status"] != "simulated":
            reason = run["limitations"][0] if run["limitations"] else "the simulation names no reason."
            yield _Cause(f"1 case gave no result: {reason}", f"{{n}} cases gave no result: {reason}", failed=True), _case_name(run["settings"])
            continue
        verdicts = {check["name"]: check["status"] for check in run["checks"]}
        for assertion in benches[bench].assertions:
            verdict = verdicts.get(assertion.id)
            if verdict != "pass" and _is_bounded(assertion):  # A check without a bound is a gap of the design.
                problem = f"Check {assertion.id} of bench {bench} {'fails' if verdict == 'fail' else 'gives no clear result'} in"
                yield _Cause(f"{problem} 1 case.", f"{problem} {{n}} cases.", failed=True), corner


def _entries(findings: Iterable[Finding]) -> list[dict]:
    """One entry for each cause with all its names, so that the list of a whole board stays readable."""
    grouped: dict[_Cause, dict[str, None]] = {}
    for cause, name in findings:
        grouped.setdefault(cause, {}).update({} if name is None else {name: None})
    return [{"message": cause.one if len(names) == 1 else cause.many.replace("{n}", str(len(names))),
             "names": list(names), "failed": cause.failed} for cause, names in grouped.items()]


def _as_text(entry: dict) -> str:
    return f"{entry['message']} Affected: {', '.join(entry['names'])}." if entry["names"] else entry["message"]


def _spec(design: dict) -> SimulationSpec | None:
    try:
        return SimulationSpec.model_validate(design.get("simulation_spec"))
    except ValidationError:
        return None


def preflight(design: dict) -> dict:
    """The gaps and assumptions that a package run would list, without running anything."""
    spec = _spec(design)
    return {"open": [_as_text(entry) for entry in _entries(_design_findings(design, spec))] if spec else [_UNREADABLE]}


def _finite(value: object) -> float | None:
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return value if is_number and math.isfinite(value) else None


def _run_summary(settings: dict, result: dict) -> dict:
    """What the report keeps of one run, bounded and without its samples."""
    checks = [{"name": check["name"][:200], "status": check["status"][:50],
               "value": _finite(check.get("value")), "margin": _finite(check.get("margin"))} for check in result.get("checks", [])]
    return {
        "settings": settings,
        "purpose": RELEASE,
        "compiled_sha256": result.get("compiled_sha256"),
        "status": result["status"][:200],
        "engine": result.get("engine", "")[:200],
        "version": result.get("version", "")[:200],
        "waveform_sha256": result.get("waveform_sha256"),
        "checks": checks,
        "limitations": [note[:500] for note in result.get("limitations", [])[:20]],
        "passed": result["status"] == "simulated" and bool(checks) and all(check["status"] == "pass" for check in checks),
    }


def _run(design: dict, case: dict) -> dict:
    from . import service

    try:
        return _run_summary(case, service.run(design, case))
    except Exception as error:  # noqa: BLE001 - one broken case must not hide the others
        # The text of an unexpected error can hold solver input, so only its type is told.
        return _run_summary(case, {"status": "error", "limitations": [f"unexpected error {type(error).__name__}."]})


def _run_cases(design: dict, cases: list[dict]) -> list[dict]:
    """The runs of these cases in order, until the time is up."""
    began = time.monotonic()
    runs = []
    for case in cases:
        if time.monotonic() - began >= BUDGET_S:
            break
        runs.append(_run(design, case))
    return runs


def qualify(design: dict, revision: str) -> dict:
    """Simulate every declared case, whatever the design lacks, and report what the owner should know."""
    report = {"revision": revision, "design_sha256": design_digest(design), "profile": "general", "passed": False,
              "blockers": [_UNREADABLE], "open": [{"message": _UNREADABLE, "names": [], "failed": False}],
              "runs": [], "inventory": [], "limitations": [LIMITATION]}
    spec = _spec(design)
    if spec is None:
        return report
    cases = inventory(spec)
    runs = _run_cases(design, cases)
    entries = _entries([
        *_run_findings(spec, runs),
        *((_NO_TIME, _case_name(case)) for case in cases[len(runs):]),
        *_design_findings(design, spec),
    ])
    return {**report, "passed": not entries, "blockers": [_as_text(entry) for entry in entries], "open": entries,
            "runs": runs, "inventory": cases}
