"""Studies of a declared testbench: every vector becomes one corner, judged by the bench's assertions."""

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from functools import partial

from ..bench import evaluate as judge_bench
from ..compiler import refinement_baseline
from ..contracts import FINEST_RELTOL, SimulationSpec, excess
from ..matrix import Case, Outcome, Unavailable, solve_case
from ..service import _compile, _release_notices
from ..study_contracts import Study, Target
from ..variations import NOMINAL_TEMPERATURE_C
from .engine import REFINEMENT, Problem
from .reach import refuse_idle
from .space import Space, interpolate
from .verdict import Objective

_CORNER = "study"
_TABLES = {"source": "sources", "parameter": "parameters", "variation": "variations"}
_CURVES = {"bias_change": "bias", "temperature_change": "temperature"}
_SOURCE_LEVELS = ("value", "low", "amplitude", "ac")
_PROBE_UNITS = {"voltage": "V", "current": "A", "device_current": "A", "phase": "deg", "power": "W"}
_RELTOL_SHRINK = 10
_NUMBER, _DIGITS = re.compile(r"\d+\.\d+(?:e[+-]?\d+)?|\d+e[+-]?\d+"), 12  # Of the 17 digits that a deck states.


def bench_problem(design: dict, study_id: str) -> Problem:
    """Read one declared study and check without a solver that its circuit follows every input."""
    if not design.get("simulation_spec"):
        raise ValueError("the design has no simulation_spec")
    spec = SimulationSpec.model_validate(design["simulation_spec"])
    study = next((item for item in spec.studies or [] if item.id == study_id), None)
    if study is None:
        raise ValueError(f"the design declares no study {study_id}")
    space, bench = Space(study), next(bench for bench in spec.testbenches if bench.id == study.bench)
    if too_much := excess(bench.model_dump(exclude_none=True)):
        raise ValueError(f"bench {bench.id}: {too_much}")
    nominal, _, compiled = _compile(case_design(design, study, space.values(space.vector(space.nominal))), {})
    units = _units(nominal, compiled["models"])
    _refuse_idle_targets(design, study, space)
    limits = [(assertion.id, bound, getattr(assertion, bound)) for assertion in bench.assertions for bound in ("minimum", "maximum")]
    return Problem(
        name=study.id, plan=study, evaluate=partial(evaluate, design, study), identity={"design_sha256": digest(design)},
        objectives=tuple(Objective(name, bound, limit, units[name]) for name, bound, limit in limits if limit is not None),
        refinable=bench.analysis != "digital",
        unbounded=tuple(assertion.id for assertion in bench.assertions if assertion.minimum is assertion.maximum is None),
        limitations=(*_model_notices(compiled["models"]), *_loops_left_out(spec, study), *compiled.get("limitations", [])))


def evaluate(design: dict, study: Study, case: Case) -> Outcome:
    """Solve one vector of a study; the case axes hold its parameter values."""
    vector = {name: value for name, value in case.axes.items() if name != REFINEMENT}
    try:
        varied = case_design(design, study, Space(study).values(vector))
        if REFINEMENT in case.axes:
            _refine(varied, case.axes[REFINEMENT])
    except ValueError as error:
        raise Unavailable(str(error)) from error
    return solve_case(varied, {})


def case_design(design: dict, study: Study, values: Mapping[str, float]) -> dict:
    """The design with the studied bench alone, in the one corner that these values describe."""
    return _varied(design, study, [(target, values[name]) for name, target in _targets(study)])


def digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _targets(study: Study) -> list[tuple[str, Target]]:
    return [(item.id, target) for item in (*study.parameters, *study.derived) for target in item.targets]


def _varied(design: dict, study: Study, settings: Sequence[tuple[Target, float]]) -> dict:
    """The normalised design with one bench in one corner, without couplings, because a study runs no firmware."""
    spec = SimulationSpec.model_validate(design["simulation_spec"]).model_dump(
        exclude_none=True, exclude={"studies", "couplings"})
    bench = next(bench for bench in spec["testbenches"] if bench["id"] == study.bench)
    corners = bench["corners"] or [{"id": "nominal", "sources": {}}]
    corner = next(item for item in corners if study.corner in (None, item["id"])) | {"id": _CORNER}
    for target, value in settings:
        if target.kind != "source_scale":
            _assign(corner, target, value)
    for target, factor in settings:  # A factor multiplies the value that is in force, so it comes last.
        if target.kind == "source_scale":
            _scale(bench, corner, target.id, factor)
    return {**design, "simulation_spec": {**spec, "testbenches": [{**bench, "corners": [corner]}]}}


def _assign(corner: dict, target: Target, value: float) -> None:
    """Set one value of a corner; a `_change` variation bends the corner's own curve instead."""
    path = [part for part in (_TABLES.get(target.kind, target.kind), target.id or target.ref, target.name) if part]
    table = corner
    for key in path[:-1]:
        table = table.setdefault(key, {})
    curve = _CURVES.get(target.name) if target.kind == "variation" else None
    if curve is None:
        table[path[-1]] = value
        return
    if curve not in table:
        raise ValueError(f"{target.ref} has no {curve} curve in the studied corner")
    points = table[curve]
    reference = points[0][1] if curve == "bias" else interpolate(points, NOMINAL_TEMPERATURE_C)
    table[curve] = [[condition, reference + value * (ratio - reference)] for condition, ratio in points]


def _scale(bench: dict, corner: dict, name: str, factor: float) -> None:
    """Multiply every level of a source, and the value that the corner puts in the place of its own."""
    source = next(source for source in bench["sources"] if source["id"] == name)
    source |= {key: source[key] * factor for key in _SOURCE_LEVELS if key in source}
    if "points" in source:
        source["points"] = [[time, level * factor] for time, level in source["points"]]
    if name in corner["sources"]:
        corner["sources"][name] *= factor


def _refine(design: dict, divisor: float) -> None:
    """Tighten the solver's tolerance, and its step where the analysis has one."""
    [bench] = design["simulation_spec"]["testbenches"]
    [corner] = bench["corners"]
    solver = bench.setdefault("solver", {})
    reltol = refinement_baseline(design, bench, corner)
    if bench["analysis"] == "tran":
        solver["max_step_s"] = solver.get("max_step_s", bench["step_s"]) / divisor
    elif reltol <= FINEST_RELTOL:
        raise ValueError(f"the bench already has the finest tolerance, {reltol:g}, so no finer one can check it")
    solver["reltol"] = max(reltol / _RELTOL_SHRINK, FINEST_RELTOL)


# What a study can tell before it solves anything

def _model_notices(models: Mapping[str, dict]) -> list[str]:
    """Group identical release notices without calling a wording correction an electrical fault."""
    parts: dict[tuple[str, str], list[str]] = {}
    for item in _release_notices(models):
        label = "Known fault of" if item["code"] == "KNOWN_FAULT" else "Limitation correction for"
        message = item["message"].removeprefix(f"{item['ref']}: ")
        parts.setdefault((label, message), []).append(item["ref"])
    return [f"{label} {', '.join(refs)}: {message}" for (label, message), refs in parts.items()]


def _loops_left_out(spec: SimulationSpec, study: Study) -> list[str]:
    return [f"The firmware loop {loop.id} of this bench was not part of this study: it drove no pin of {loop.ref} and drew no supply current."
            for loop in spec.couplings or [] if loop.bench == study.bench]


def _units(bench: dict, models: Mapping[str, dict]) -> dict[str, str]:
    """The unit of each assertion, as the bench would state it for a waveform that has no samples."""
    traces = [{"name": probe["id"], "values": [], "unit": (
        models[probe["ref"]]["states"][probe["observable"]] if probe["kind"] == "device_state"
        else _PROBE_UNITS.get(probe["kind"], ""))} for probe in bench["probes"]]
    return {check["name"]: check["unit"] or "" for check in judge_bench(bench, {"x": [], "traces": traces}, [])}


def _silence(bench: dict, source: dict) -> None:
    """Set the levels to zero that ngspice does not read in this analysis, although the deck contains them."""
    ignored = set() if bench["analysis"] == "ac" else {"ac"}
    if bench["analysis"] != "tran":
        ignored |= {"low", "amplitude", "points"}
    elif source["kind"] == "pwl":
        ignored.add("value")
    if source["id"] == bench.get("sweep", {}).get("source"):
        ignored.add("value")
    if "value" in ignored:
        [corner] = bench["corners"]
        corner["sources"].pop(source["id"], None)
    if "points" in ignored & source.keys():
        source["points"] = [[time, 0.0] for time, _ in source["points"]]
    source |= dict.fromkeys(ignored & source.keys() - {"points"}, 0.0)


def _refuse_idle_targets(design: dict, study: Study, space: Space) -> None:
    targets = _targets(study)
    described = [(name, " ".join(filter(None, (target.kind, target.id, target.ref, target.name)))) for name, target in targets]
    try:
        refuse_idle(space, described, lambda levels: _solver_input(
            _varied(design, study, [(target, level) for (_, target), level in zip(targets, levels, strict=True)])))
    except ValueError as idle:
        raise ValueError(f"{idle}. A change of a number in the circuit counts from its {_DIGITS}th digit on") from None


def _solver_input(design: dict) -> str:
    """What the solver would get, or why it would get nothing.

    Source levels that this analysis ignores do not count, and neither do differences that are only rounding, such as
    those that two inputs leave when they make up for each other.
    """
    [bench] = design["simulation_spec"]["testbenches"]
    for source in bench["sources"]:
        _silence(bench, source)
    try:
        compiled = _compile(design, {})[2]
    except ValueError as error:
        return str(error)
    return _NUMBER.sub(lambda number: f"{float(number[0]):.{_DIGITS}g}", json.dumps([compiled.get("deck"), compiled.get("guards")]))
