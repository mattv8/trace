"""Studies of a declared testbench: every vector becomes one corner, judged by the bench's assertions."""

import hashlib
import json
from collections.abc import Iterable, Mapping
from copy import deepcopy
from functools import partial

from ..contracts import SimulationSpec
from ..matrix import Case, Outcome, Unavailable, solve_case
from ..service import solve
from ..study_contracts import Study, Target
from ..variations import NOMINAL_TEMPERATURE_C
from .engine import REFINEMENT, Problem
from .report import Objective
from .space import Space, interpolate

_CORNER = "study"
_TABLES = {"source": "sources", "source_resistance_ohm": "source_resistance_ohm",
           "source_inductance_h": "source_inductance_h", "load_scale": "load_scale"}
_DEFAULT_RELTOL, _FINEST_RELTOL = 1e-3, 1e-7
_RELTOL_SHRINK = 10


def testbench_problem(design: dict, study_id: str) -> Problem:
    """Read one declared study and check that its nominal case can run."""
    spec = SimulationSpec.model_validate(design["simulation_spec"])
    study = next((item for item in spec.studies or [] if item.id == study_id), None)
    if study is None:
        raise ValueError(f"the design declares no study {study_id}")
    nominal = Space(study)
    checks = solve(case_design(design, study, nominal.values(nominal.vector(nominal.nominal))), {}).checks()
    objectives = tuple(Objective(check["name"], bound, check[bound], check["unit"] or "")
                       for check in checks for bound in ("minimum", "maximum") if check[bound] is not None)
    bench = next(bench for bench in spec.testbenches if bench.id == study.bench)
    return Problem(name=study.id, plan=study, objectives=objectives, evaluate=partial(evaluate, design, study),
                   identity={"design_sha256": digest(design)}, refinable=bench.analysis == "tran")


def evaluate(design: dict, study: Study, case: Case) -> Outcome:
    """Solve one vector of a study; the case axes hold its parameter values."""
    vector = {name: value for name, value in case.axes.items() if name != REFINEMENT}
    try:
        varied = case_design(design, study, Space(study).values(vector))
    except ValueError as error:
        raise Unavailable(str(error)) from error
    if REFINEMENT in case.axes:
        _refine(varied["simulation_spec"]["testbenches"][0], case.axes[REFINEMENT])
    return solve_case(varied, {})


def case_design(design: dict, study: Study, values: Mapping[str, float]) -> dict:
    """The design with the studied bench alone, in the one corner that these values describe."""
    spec = {key: value for key, value in design["simulation_spec"].items() if key != "studies"}
    bench = deepcopy(next(bench for bench in spec["testbenches"] if bench["id"] == study.bench))
    corners = bench.get("corners") or [{"id": "nominal"}]
    corner = next(item for item in corners if study.corner in (None, item["id"])) | {"id": _CORNER}
    assignments = [(target, values[item.id]) for item in (*study.parameters, *study.derived) for target in item.targets]
    _assign(corner, assignments)
    scales = {target.id: value for target, value in assignments if target.kind == "source_scale"}
    bench["sources"] = [_scaled(source, scales.get(source["id"], 1)) for source in bench.get("sources", [])]
    bench["corners"] = [corner]
    return {**design, "simulation_spec": {**spec, "testbenches": [bench]}}


def digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _assign(corner: dict, assignments: Iterable[tuple[Target, float]]) -> None:
    for target, value in assignments:
        if target.kind == "temperature_c":
            corner["temperature_c"] = value
        elif target.kind == "parameter":
            corner.setdefault("parameters", {}).setdefault(target.ref, {})[target.name] = value
        elif target.kind == "variation":
            variation = corner.setdefault("variations", {}).setdefault(target.ref, {})
            variation.update(_variation(variation, target, value))
        elif target.kind != "source_scale":
            corner.setdefault(_TABLES[target.kind], {})[target.id] = value


def _variation(variation: dict, target: Target, value: float) -> dict:
    """The changed field of a passive variation; the `_change` fields bend the corner's own curve."""
    curve = {"bias_change": "bias", "temperature_change": "temperature"}.get(target.name)
    if curve is None:
        return {target.name: value}
    if curve not in variation:
        raise ValueError(f"{target.ref} has no {curve} curve in the studied corner")
    points = variation[curve]
    reference = points[0][1] if curve == "bias" else interpolate(points, NOMINAL_TEMPERATURE_C)
    return {curve: [[condition, reference + value * (ratio - reference)] for condition, ratio in points]}


def _scaled(source: dict, factor: float) -> dict:
    levels = {key: source[key] * factor for key in ("value", "low", "amplitude") if source.get(key) is not None}
    if source.get("points"):
        levels["points"] = [[time, level * factor] for time, level in source["points"]]
    return {**source, **levels} if factor != 1 else source


def _refine(bench: dict, divisor: float) -> None:
    solver = bench.get("solver") or {}
    bench["solver"] = {**solver, "max_step_s": solver.get("max_step_s", bench["step_s"]) / divisor,
                       "reltol": max(solver.get("reltol", _DEFAULT_RELTOL) / _RELTOL_SHRINK, _FINEST_RELTOL)}
