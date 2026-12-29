"""The three joint studies of the packaged garage model: their inputs, their pinned models and some of their corners."""

import importlib
import json
import shutil
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from converter_designs import REGULATOR, current, solve

from tracecad.circuits.garage.parts import BULK_STORAGE
from tracecad.engine import Design
from tracecad.sim import models, service
from tracecad.sim.backends import ngspice
from tracecad.sim.devices import versions
from tracecad.sim.study.designs import screening
from tracecad.sim.study.space import Space
from tracecad.sim.study.testbench import case_design
from tracecad.sim.study_contracts import Study

SIMULATION_DIR = Path(__file__).resolve().parents[1] / "examples/garage-controller/simulation"
STUDIES = ("every-range", "rated-converter", "recovering-limit")


@pytest.fixture(scope="module")
def joint():
    sys.path.insert(0, str(SIMULATION_DIR))
    try:
        return importlib.import_module("joint")
    finally:
        sys.path.remove(str(SIMULATION_DIR))


@pytest.fixture(scope="module")
def design(joint):
    return joint.load_design()


def study_of(design, name="every-range"):
    return Study.model_validate(next(study for study in design["simulation_spec"]["studies"] if study["id"] == name))


def case_with(design, study="every-range", **changes):
    """The simulated design of a study with all inputs at nominal except these."""
    space = Space(study_of(design, study))
    return case_design(design, space.plan, space.values(space.vector(space.nominal) | changes))


def solved(design, vector):
    study = study_of(design)
    solution = service.solve(case_design(design, study, Space(study).values(vector)), {}, ngspice.MAX_TIMEOUT_SECONDS)
    return {check["name"]: check for check in solution.checks()}


def test_study_belongs_to_a_valid_design_with_pinned_models(joint, design):
    stored = Design.model_validate(json.loads(json.dumps(design))).model_dump(mode="json", exclude_none=True)
    assert tuple(study["id"] for study in stored["simulation_spec"]["studies"]) == STUDIES
    bindings = {binding["model"]: binding["digest"] for binding in design["simulation_spec"]["bindings"].values()}
    for kind, release in joint.MODELS.items():
        assert bindings[kind] == (versions(kind)[release].get("digest") or models.inspect(kind)["digest"])


def test_transfer_distinguishes_datasheet_rail_limits_from_assumed_usb_current(joint):
    checks = joint.transfer_bench()["assertions"]
    assert {check["id"]: check["requirement"] for check in checks} == {
        "rail-lowest": "supply", "rail-highest": "supply", "usb-carries-load": "usb-takeover",
    }
    spec = joint.load_design()["simulation_spec"]
    assert set(spec["requirements"]) == {"supply", "usb-takeover"}
    assert spec["assumed_requirements"] == ["usb-takeover"]


def test_the_studies_differ_only_in_the_rated_current_and_in_the_current_limit(joint, design):
    free, rated, recovering = (study_of(design, name) for name in STUDIES)
    assert free.model_dump(exclude={"id", "orderings"}) == rated.model_dump(exclude={"id", "orderings"})
    assert not free.orderings and [rule.gap for rule in rated.orderings] == [joint.RATED_OUTPUT_A]
    assert free.model_dump(exclude={"id", "corner"}) == recovering.model_dump(exclude={"id", "corner"})


# At the edge of the rule: peak limit, ramp per period and clock of a converter, and whether the rule allows it.
CONVERTERS = [(2.0, 0.96, 340e3, True), (1.85, 0.8, 460e3, True), (1.6, 0.8, 400e3, False), (1.7, 0.96, 400e3, False)]


@pytest.mark.parametrize("peak, ramp, clock, allowed", CONVERTERS)
def test_the_rule_reads_the_limit_that_a_whole_period_leaves(design, peak, ramp, clock, allowed):
    space = Space(study_of(design, "rated-converter"))
    changes = {"buck-peak-limit": peak, "buck-ramp": ramp, "buck-clock": clock}
    assert (peak - ramp >= 1.0) == allowed == (not space.violated(space.values(space.vector(space.nominal) | changes)))


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("peak, ramp, clock, allowed", CONVERTERS)
def test_four_full_period_examples_against_the_figure_8_10_operating_point(peak, ramp, clock, allowed):
    """Of these four examples, the two admitted ones match TI SNVSBD7B figure 8-10: 4.095 V at 4.51 V in and 1 A."""
    parameters = {**REGULATOR.parameters, "peak_limit": peak, "slope_compensation": ramp * clock, "switching_frequency": clock}
    output = solve(replace(REGULATOR, vin=4.51, parameters=parameters), {"analysis": "op", "loads": [current(1.0)]})["output"][0]
    assert output == pytest.approx(4.095, rel=0.006) if allowed else output < 0.9 * 4.095


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_full_period_rule_excludes_a_point_within_the_figure_8_10_tolerance(design):
    free, rated = (Space(study_of(design, name)) for name in STUDIES[:2])
    # Move both current limits 50.25% of the way from nominal to their lower bounds.
    position = tuple(-0.5025 if axis.id == "buck-limits" else 0.0 for axis in free.axes)
    assert free.contains(position) and not rated.contains(position)
    values = rated.values(rated.vector(position))
    assert values["buck-peak-limit"] == pytest.approx(1.799)
    assert values["buck-valley-limit"] == pytest.approx(1.14925)
    assert values["buck-clock"] == 400e3 and values["buck-slope-set"] == 0.32e6
    assert values["buck-peak-limit"] - values["buck-ramp"] == pytest.approx(0.999)

    parameters = {**REGULATOR.parameters, "peak_limit": values["buck-peak-limit"], "valley_limit": values["buck-valley-limit"],
                  "slope_compensation": values["buck-slope-set"], "switching_frequency": values["buck-clock"]}
    output = solve(replace(REGULATOR, vin=4.51, parameters=parameters), {"analysis": "op", "loads": [current(1.0)]})["output"][0]
    assert output == pytest.approx(4.095, rel=0.006)


def test_every_corner_describes_a_converter_that_can_exist(design):
    """One period of any clock takes the declared ramp off the limit, and the start threshold stays above the stop threshold."""
    space = Space(study_of(design))
    for row in screening(space.axes):
        values = space.values(space.vector(row))
        assert 0.64 * 0.999 < values["buck-ramp"] < 0.96 * 1.001
        assert values["buck-slope-set"] == pytest.approx(values["buck-ramp"] * values["buck-clock"], rel=1e-9)
        assert values["start-threshold"] >= values["buck-shutdown"] + 0.1 - 1e-9


@pytest.mark.parametrize(("ramp", "clock", "slope"), [
    (0.64, 340e3, 217600), (0.64, 460e3, 294400), (0.96, 340e3, 326400), (0.96, 460e3, 441600)])
def test_ramp_endpoints_reach_the_compiled_converter(design, ramp, clock, slope):
    parameter = next(p for p in study_of(design).parameters if p.id == "buck-ramp")
    assert (parameter.low, parameter.nominal, parameter.high) == pytest.approx((0.64, 0.8, 0.96))
    compiled = service._compile(case_with(design, **{"buck-ramp": ramp, "buck-clock": clock}), {})[2]
    assert compiled["models"]["U2"]["parameters"]["slope_compensation"] == slope


def test_copper_moves_through_the_range_that_its_extraction_declares(design):
    """The supply path carries direct current. The resistance at the highest frequency is about twice as large and not in it."""
    parameters = {parameter.id: parameter for parameter in study_of(design).parameters}
    networks = {network["id"]: network["provenance"] for network in design["simulation_spec"]["interconnect"]}
    for name, network, quantity in (("feed-resistance", "3v3", "resistance"), ("feed-inductance", "3v3", "inductance"),
                                    ("buck-copper", "buck-3v3", "resistance"), ("usb-copper", "usb-3v3", "resistance")):
        span = networks[network][quantity]
        assert (parameters[name].low, parameters[name].nominal, parameters[name].high) == (span["low"], 1.0, span["high"])
    for name, network in (("feed-resistance", "3v3"), ("buck-copper", "buck-3v3"), ("usb-copper", "usb-3v3")):
        assert 1.5 * parameters[name].high < networks[network]["fast_resistance"]


def test_published_bias_curves_agree_with_the_value_that_the_lab_uses(design):
    typical, _ = design["simulation_spec"]["testbenches"][0]["corners"]
    for ref, limit in BULK_STORAGE.items():
        assert dict(typical["variations"][ref]["bias"])[3.3] == pytest.approx(limit.nominal, abs=0.01)


@pytest.mark.parametrize("ambient, change, temperature", [(80.0, 1.0, 0.85), (-20.0, 1.0, 0.85), (80.0, -1.0, 1.15), (25.0, 1.0, 1.0)])
def test_every_loss_of_the_storage_multiplies_its_marked_value(design, ambient, change, temperature):
    case = case_with(design, ambient=ambient, **{"storage-220uf": -20.0, "storage-100uf": 20.0, "storage-temperature": change,
                                                 "ageing": 0.82, "test-condition": 0.81})
    compiled = service._compile(case, {})[2]["models"]
    left = temperature * 0.82 * 0.81
    for ref, marked in {"C16": 0.8 * 220e-6, "C25": 0.8 * 220e-6, "C28": 0.8 * 220e-6, "C17": 1.2 * 100e-6}.items():
        assert compiled[ref]["parameters"]["value"] == pytest.approx(marked * left, rel=1e-6, abs=0)


@pytest.mark.parametrize("divider, percent, upper, lower", [
    ("feedback-divider", 0.2375, {"R10": 100e3}, {"R11": 42.2e3}), ("monitor-divider", 1.55, {"R12": 100e3}, {"R13": 13.3e3, "R15": 33e3})])
def test_the_arms_of_a_divider_move_apart(design, divider, percent, upper, lower):
    compiled = service._compile(case_with(design, **{divider: percent}), {})[2]["models"]
    for arm, sign in ((upper, 1), (lower, -1)):
        for ref, marked in arm.items():
            assert compiled[ref]["parameters"]["value"] == pytest.approx(marked * (1 + sign * percent / 100), rel=1e-6, abs=0)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_typical_board_changes_to_usb_within_its_limits(design):
    study = study_of(design)
    checks = solved(design, Space(study).vector(Space(study).nominal))
    assert {check["status"] for check in checks.values()} == {"pass"}
    # 3.30 V from the USB regulator less 0.51 A through 40 mohm of the multiplexer and 51 and 96 mohm of copper.
    assert checks["rail-lowest"]["value"] == pytest.approx(3.30 - 0.5095 * 0.1874, abs=3e-3)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_search_0023_finishes_and_meets_its_checks(design):
    """The ramp is outside today's range on purpose; native ngspice 45.2 x86-64 stopped on this earlier case."""
    inputs = json.loads(Path(__file__).with_name("joint_search_0023.json").read_text())
    case = case_with(design, **inputs)
    assert service._compile(case, {})[2]["models"]["U2"]["parameters"]["slope_compensation"] == 590680.8605621372
    solution = service.solve(case, {}, timeout_s=60)
    assert solution.wave["x"][-1] == pytest.approx(solution.bench["duration_s"])
    checks = {check["name"]: check["status"] for check in solution.checks()}
    assert checks == {"rail-lowest": "pass", "rail-highest": "pass", "usb-carries-load": "pass"}


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("row", [0, 7, 20, 41])
def test_corners_of_the_study_can_be_solved(design, row):
    space = Space(study_of(design))
    checks = solved(design, space.vector(list(screening(space.axes))[row]))
    assert checks["usb-carries-load"]["status"] == "pass" and 2.9 < checks["rail-lowest"]["value"] < 3.5


def test_the_recovering_corner_differs_in_the_current_limit_only(joint, design):
    typical, recovering = design["simulation_spec"]["testbenches"][0]["corners"]
    assert recovering == typical | {"id": "recovering", "parameters": {"U2": joint.RECOVERING_LIMIT}}
    record = models.inspect("lmr36510a")["characterization"]["assumptions"]
    assert joint.RECOVERING_LIMIT == {name: record[name]["high"] for name in ("slope_recovery", "slope_after_period")}
    fixed, recovers = (service._compile(case_with(design, study), {})[2]["deck"] for study in ("every-range", "recovering-limit"))
    assert "buckreturned" not in fixed and "buckreturned" in recovers


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("case", ["extremes-0007", "search-1261", "search-1283"])
def test_cases_that_once_stopped_the_solver_finish_with_the_recovering_limit(design, case):
    """Native ngspice 45.2 x86-64 gave them up while the input of the converter still rose, see `test_converter_limit.py`."""
    inputs = json.loads(Path(__file__).with_name("joint_recovering_limit.json").read_text())[case]
    solution = service.solve(case_with(design, "recovering-limit", **inputs), {}, ngspice.MAX_TIMEOUT_SECONDS)
    assert solution.wave["x"][-1] == pytest.approx(solution.bench["duration_s"])
    assert {check["status"] for check in solution.checks()} == {"pass"}
