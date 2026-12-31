"""Joint studies on real ngspice against closed forms, an independent grid and analytic propagation."""

import itertools
import json
import math
import os
import shutil
import time
from copy import deepcopy
from dataclasses import replace
from functools import partial
from pathlib import Path
from statistics import fmean

import pytest

from tracecad.sim import models
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.devices import known_fault, versions
from tracecad.sim.matrix import (
    Unavailable,
    evaluate_cases,
    product_cases,
    run_matrix,
    solve_case,
)
from tracecad.sim.service import solve
from tracecad.sim.study import designs, engine
from tracecad.sim.study.command import main
from tracecad.sim.study.engine import Execution, Problem, run_study
from tracecad.sim.study.space import Space
from tracecad.sim.study.statistics import fraction
from tracecad.sim.study.testbench import bench_problem, case_design
from tracecad.sim.study.verdict import Objective
from tracecad.sim.study_contracts import Plan, Study

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")

EXAMPLES = Path(__file__).parents[1] / "examples"
TWO = Execution(workers=2)
KINDS = {"R": "resistor", "C": "capacitor", "L": "inductor"}
UNIFORM = {"kind": "uniform", "justification": "Chosen for this test, because its moments are known exactly."}


def parameter(name, nominal, low, high, *targets, unit="%", **extra):
    return {"id": name, "unit": unit, "nominal": nominal, "low": low, "high": high, "targets": list(targets),
            "provenance": "assumption", "source": "invented for this test", **extra}


def variation(ref, name="tolerance_pct"):
    return {"kind": "variation", "ref": ref, "name": name}


def circuit(parts, bench, study, **corner):
    """Passives as reference -> (value, first net, second net); the studied corner holds shared settings."""
    study = {"id": "study", "bench": "bench", **study}
    return {"name": "study-test",
            "components": [{"ref": ref, "value": value, "pins": {"1": first, "2": second}}
                           for ref, (value, first, second) in parts.items()],
            "simulation_spec": {
                "version": 1, "ground": "GND", "requirements": {"r": "test"}, "studies": [study],
                "bindings": {ref: {"model": KINDS[ref[0]], "pin_map": {"p": "1", "n": "2"}} for ref in parts},
                "testbenches": [{"id": "bench", "corners": [{"id": "base", **corner}], **bench}]}}


def assertion(metric="last", **bounds):
    return {"id": "out", "requirement": "r", "probe": "out", "metric": metric, **bounds}


def run(design):
    return run_study(bench_problem(design, "study"), TWO)


# Divider: the extremes are vertices, and dependence decides how bad they get

REFERENCE_V = (4.95, 5.0, 5.05)


def divider(study, **bounds):
    bench = {"analysis": "op", "sources": [{"id": "ref", "net": "IN", "kind": "dc", "value": 5.0}],
             "probes": [{"id": "out", "kind": "voltage", "net": "OUT"}],
             "assertions": [assertion(**(bounds or {"minimum": 2.46, "maximum": 2.6}))]}
    low, nominal, high = REFERENCE_V
    extra = study.pop("extra", {})
    parameters = [parameter("top", 0.0, -1.0, 1.0, variation("R1"), **extra),
                  parameter("bottom", 0.0, -1.0, 1.0, variation("R2"), **extra),
                  parameter("reference", nominal, low, high, {"kind": "source", "id": "ref"}, unit="V", **extra)]
    return circuit({"R1": ("10k", "IN", "OUT"), "R2": ("10k", "OUT", "GND")}, bench, {"parameters": parameters, **study})


def divided(reference, top, bottom):
    return reference * (1 + bottom / 100) / (2 + (top + bottom) / 100)


def test_vertices_reach_the_closed_form_extremes_that_single_changes_miss():
    report = run(divider({"one_at_a_time": {}, "extremes": {}}))
    lowest, highest = report.finding("out.minimum"), report.finding("out.maximum")
    assert lowest.worst.value == pytest.approx(divided(4.95, 1.0, -1.0), abs=1e-9)
    assert highest.worst.value == pytest.approx(divided(5.05, -1.0, 1.0), abs=1e-9)
    assert lowest.worst.margin < 0 < lowest.worst_by_stage["one-at-a-time"].margin
    assert report.status == "fail" and highest.worst.margin > 0
    assert lowest.sensitivities[0].axis == "reference"
    assert all(item.monotone for item in lowest.sensitivities)
    assert report.record(lowest.worst.case).vector == {"top": 1.0, "bottom": -1.0, "reference": 4.95}
    assert {effect.axis for effect in lowest.restored} == {"top", "bottom", "reference"} and not lowest.interior


@pytest.mark.parametrize("together, opposed, lowest", [
    (["top", "bottom"], [], divided(4.95, 1.0, 1.0)), (["top"], ["bottom"], divided(4.95, 1.0, -1.0))])
def test_dependence_between_parts_decides_the_worst_case(together, opposed, lowest):
    report = run(divider({"extremes": {}, "correlations": [
        {"id": "lot", "together": together, "opposed": opposed, "reason": "one reel"}]}))
    assert report.axes == ("lot", "reference") and report.combination.runs == 4  # In the order of their names.
    assert report.finding("out.minimum").worst.value == pytest.approx(lowest, abs=1e-9)


# RC delay: temperature moves both parts through their own laws

TAU_S = 1e4 * 1e-7


def rc_delay(study):
    bench = {"analysis": "tran", "duration_s": 3e-3, "step_s": 5e-6,
             "sources": [{"id": "step", "net": "IN", "kind": "pwl", "value": 0.0,
                          "points": [[0.0, 0.0], [1e-4, 0.0], [1.0001e-4, 1.0], [1.0, 1.0]]}],
             "probes": [{"id": "out", "kind": "voltage", "net": "OUT"}, {"id": "in", "kind": "voltage", "net": "IN"}],
             "assertions": [assertion("delay", threshold=0.5, reference="in", minimum=5.5e-4, maximum=9e-4)]}
    corner = {"variations": {"R1": {"tempco_ppm": 100.0}, "C1": {"temperature": [[-40.0, 0.9], [25.0, 1.0], [85.0, 0.8]]}}}
    return circuit({"R1": ("10k", "IN", "OUT"), "C1": ("100nF", "OUT", "GND")}, bench, study, **corner)


def test_delay_follows_parts_and_temperature_together():
    report = run(rc_delay({"extremes": {}, "parameters": [
        parameter("resistor", 0.0, -5.0, 5.0, variation("R1")), parameter("capacitor", 0.0, -10.0, 10.0, variation("C1")),
        parameter("ambient", 25.0, -40.0, 85.0, {"kind": "temperature_c"}, unit="C")]}))
    for record in report.records:
        if record.stage == "refinement":
            continue
        ambient, inputs = record.vector["ambient"], record.vector
        capacitor = {-40.0: 0.9, 25.0: 1.0, 85.0: 0.8}[ambient] * (1 + inputs["capacitor"] / 100)
        resistor = (1 + 1e-4 * (ambient - 25)) * (1 + inputs["resistor"] / 100)
        assert record.result.metrics["out"] == pytest.approx(TAU_S * math.log(2) * resistor * capacitor, rel=2e-3)
    assert report.finding("out.minimum").worst.value == pytest.approx(TAU_S * math.log(2) * 1.006 * 0.95 * 0.8 * 0.9, rel=2e-3)
    finding = report.finding("out.minimum")
    points, finer = (int(report.record(case).result.provenance["samples"]) for case in (finding.worst.case, f"refinement-{finding.worst.case}"))
    assert finer > 3.5 * points and abs(finding.refined.change) < 1e-6


def nearly_fixed_delay(minimum):
    """An RC delay solved in steps as long as the edge that starts it, so that finer steps move it visibly."""
    design = rc_delay({"one_at_a_time": {}, "parameters": [parameter("resistor", 0.0, -1e-4, 1e-4, variation("R1"))]})
    [bench] = design["simulation_spec"]["testbenches"]
    bench["step_s"] = 1e-4
    bench["assertions"] = [assertion("delay", threshold=0.5, reference="in", minimum=minimum)]
    return design


def test_a_bound_that_only_the_finer_steps_break_fails_the_study(tmp_path, capsys):
    """The normal steps leave a margin of about 0.2 us, and finer steps take twice as much away."""
    finding = run(nearly_fixed_delay(6e-4)).finding("out.minimum")
    normal, finer = 6e-4 + finding.worst.margin, 6e-4 + finding.refined.margin
    assert finer < normal - 1e-7
    design = nearly_fixed_delay((normal + finer) / 2)
    report = run(design)
    assert report.status == "fail" and report.finding("out.minimum").worst.margin > 0 > report.finding("out.minimum").refined.margin
    (tmp_path / "design.json").write_text(json.dumps(design))
    assert main([str(tmp_path / "design.json"), "--study", "study", "--workers", "2"]) == 1
    assert capsys.readouterr().out.startswith("FAIL")


# LC filter at a fixed ripple frequency: the resonance lies inside the box, so every vertex looks fine

RIPPLE_HZ, HENRY, FARAD, LOAD_OHM = 40e3, 10e-6, 1.9e-6, 20.0
GAIN_LIMIT = 6.0


def filter_gain(inductor, capacitor, esr, winding=0.05):
    w = 2 * math.pi * RIPPLE_HZ
    shunt = 1 / (1 / LOAD_OHM + 1 / (esr + 1 / (1j * w * FARAD * (1 + capacitor / 100))))
    return abs(shunt / (shunt + winding + 1j * w * HENRY * (1 + inductor / 100)))


def lc_filter(study):
    bench = {"analysis": "ac", "sweep": {"start": RIPPLE_HZ, "stop": 3 * RIPPLE_HZ, "points": 3},
             "sources": [{"id": "ripple", "net": "IN", "kind": "dc", "value": 0.0, "ac": 1.0}],
             "loads": [{"net": "OUT", "resistance_ohm": LOAD_OHM}],
             "probes": [{"id": "out", "kind": "voltage", "net": "OUT"}],
             "assertions": [assertion("at", at=RIPPLE_HZ, maximum=GAIN_LIMIT)]}
    parameters = [parameter("inductor", 0.0, -20.0, 20.0, variation("L1")),
                  parameter("capacitor", 0.0, -20.0, 20.0, variation("C1")),
                  parameter("esr", 0.05, 0.02, 0.2, variation("C1", "esr_ohm"), unit="ohm", scale="log")]
    return circuit({"L1": ("10uH", "IN", "OUT"), "C1": ("1.9uF", "OUT", "GND")}, bench,
                   {"parameters": parameters, **study}, variations={"L1": {"esr_ohm": 0.05}})


@pytest.fixture(scope="module")
def filter_report():
    # One start per bound is enough for this single resonance and halves the time.
    return run(lc_filter({"one_at_a_time": {}, "extremes": {}, "search": {"max_runs": 150, "starts": 1}}))


def test_search_finds_the_resonance_that_every_vertex_misses(filter_report):
    finding = filter_report.finding("out.maximum")
    assert max(filter_gain(*vertex) for vertex in itertools.product((-20, 20), (-20, 20), (0.02, 0.2))) < GAIN_LIMIT
    assert finding.worst_by_stage["extremes"].margin > 0 > finding.worst.margin
    grid = max(filter_gain(inductor / 10, capacitor / 10, 0.02)
               for inductor in range(-200, 201) for capacitor in range(-200, 201))
    assert finding.worst.value == pytest.approx(grid, rel=5e-3)
    assert filter_report.record(finding.worst.case).vector["esr"] == pytest.approx(0.02, rel=1e-6)
    assert filter_report.search.converged > 0
    assert {"inductor", "capacitor"} & set(finding.interior)
    for record in filter_report.records:
        assert record.result.metrics["out"] == pytest.approx(filter_gain(*record.vector.values()), rel=1e-6)


def test_the_trace_shows_how_the_worst_margin_was_reached(filter_report):
    improvements = filter_report.finding("out.maximum").improvements
    margins = [margin for _, margin in improvements]
    assert margins == sorted(margins, reverse=True) and margins[-1] == filter_report.finding("out.maximum").worst.margin
    assert improvements[0][0] == 1 and "worse point may still exist" in filter_report.search.statement


def grid_case(design, case):
    study = Study.model_validate(design["simulation_spec"]["studies"][0])
    return solve_case(case_design(design, study, {**case.axes, "esr": 0.02}), {})


def test_a_brute_force_grid_on_the_solver_finds_nothing_worse(filter_report):
    steps = [-20.0 + 4.0 * index for index in range(11)]
    grid = run_matrix(product_cases({"inductor": steps, "capacitor": steps}), partial(grid_case, lc_filter({"extremes": {}})),
                      workers=2, timeout_s=60, worst_is={"out": "max"})
    assert len(grid.results) == 121 and grid.worst["out"].value > GAIN_LIMIT
    assert grid.worst["out"].value <= filter_report.finding("out.maximum").worst.value


# Sampling

def exact_share(limit, steps=400):
    """Share of the uniform box below the limit, by quadrature over both resistors; the reference is exact."""
    centres = [-1 + (index + 0.5) * 2 / steps for index in range(steps)]
    low, _, high = REFERENCE_V
    return fmean(min(max((limit / divided(1.0, top, bottom) - low) / (high - low), 0.0), 1.0)
                 for top in centres for bottom in centres)


def test_monte_carlo_agrees_with_analytic_propagation():
    limit = 2.485
    report = run(divider({"sampling": {"kind": "monte_carlo", "samples": 160, "seed": 11}, "extra": {"distribution": UNIFORM}},
                         minimum=limit, maximum=2.6))
    sampling, moments = report.sampling, report.sampling.metrics["out"]
    # First-order propagation: relative variances of a uniform variable are half-width squared over three.
    deviation = 2.5 * math.sqrt((0.01 ** 2 + 2 * (0.01 / 2) ** 2) / 3)
    assert sampling.interpretation == "probability" and sampling.samples == 160
    assert abs(moments.mean - 2.5) < 4 * moments.mean_error
    assert moments.deviation == pytest.approx(deviation, rel=4 / math.sqrt(2 * 160))
    assert sampling.failing.low <= exact_share(limit) <= sampling.failing.high
    assert f"{sampling.failing.low:.3g}" in sampling.statement


def test_the_interval_covers_the_exact_share_as_often_as_it_claims():
    """The estimator alone, over many seeds: the share of intervals that contain the truth is at least nominal."""
    study = Study.model_validate(divider({"extremes": {}, "extra": {"distribution": UNIFORM}})
                                 ["simulation_spec"]["studies"][0])
    space, limit, exact = Space(study), 2.485, exact_share(2.485)
    covered = 0
    for seed in range(400):
        vectors = [space.vector_at_shares(point) for point in designs.monte_carlo(space.axes, 60, seed)]
        count = sum(divided(v["reference"], v["top"], v["bottom"]) < limit for v in vectors)
        found = fraction(count, count, 60)
        covered += found.low <= exact <= found.high
    assert covered / 400 >= 0.94


def test_samples_without_distributions_claim_no_probability():
    report = run(divider({"sampling": {"kind": "latin_hypercube", "samples": 24, "seed": 1}}))
    sampling = report.sampling
    assert sampling.interpretation == "coverage" and sampling.samples == 24
    assert sampling.failing is None and not sampling.failing_by_assertion and not sampling.metrics
    assert "no probability" in sampling.statement and "top, bottom, reference" in sampling.statement
    data = json.loads(report.to_json())
    assert data["sampling"]["failing"] is None and "%" not in data["sampling"]["statement"]


def test_a_missing_distribution_on_one_parameter_is_enough_to_refuse():
    design = divider({"sampling": {"kind": "monte_carlo", "samples": 8, "seed": 1}, "extra": {"distribution": UNIFORM}})
    del design["simulation_spec"]["studies"][0]["parameters"][1]["distribution"]
    report = run(design)
    assert report.sampling.interpretation == "coverage" and "bottom" in report.sampling.statement


# Evidence

def test_equal_seeds_give_equal_reports_with_any_number_of_workers():
    def content(seed, workers=2):
        study = {"sampling": {"kind": "latin_hypercube", "samples": 8, "seed": seed}, "search": {"max_runs": 16}}
        data = json.loads(run_study(bench_problem(divider(study), "study"), Execution(workers)).to_json())
        for case in data["cases"]:
            del case["elapsed_s"]
        del data["study"]["sampling"]["seed"], data["sampling"]["seed"], data["identity"]["design_sha256"]
        return data

    assert content(5) == content(5, workers=1) != content(6)


@pytest.mark.parametrize("workers", [1, 2])
def test_no_case_remembers_the_one_before_it(workers):
    """A worker solves several cases in turn. A curve that one of them has bent must not stay bent for the next."""
    warm = {"temperature_c": 75.0, "variations": {"R1": {"temperature": [[25.0, 1.0], [75.0, 0.6], [100.0, 0.5]]}}}
    change = parameter("change", 0.5, 0.0, 1.0, variation("R1", "temperature_change"), unit="")
    design = on_reference({"parameters": [change], "one_at_a_time": {"levels_per_side": 2}}, **warm)
    records = run_study(bench_problem(design, "study"), Execution(workers)).records
    assert len(records) == 6
    for record in records:
        assert record.result.metrics["out"] == pytest.approx(5 / (2 - 0.4 * record.vector["change"]))


def test_a_case_that_cannot_run_keeps_the_study_from_passing():
    """Above 6 V the capacitor leaves its data, so those cases show nothing and are named."""
    bench = {"analysis": "op", "sources": [{"id": "in", "net": "IN", "kind": "dc", "value": 5.0}],
             "probes": [{"id": "out", "kind": "voltage", "net": "IN"}], "assertions": [assertion(minimum=1.0)]}
    design = circuit({"C1": ("1uF", "IN", "GND")}, bench, {"one_at_a_time": {"levels_per_side": 2}, "parameters": [
        parameter("supply", 5.0, 3.0, 8.0, {"kind": "source", "id": "in"}, unit="V")]},
        variations={"C1": {"bias": [[0.0, 1.0], [6.0, 0.5]]}})
    report = run(design)
    assert report.status == "incomplete" and report.finding("out.minimum").worst.margin > 0
    assert len(report.problems) == 2 and all("BIAS: C1" in problem for problem in report.problems)
    assert report.summary().startswith("INCOMPLETE")


@pytest.mark.parametrize("analysis", ["op", "dc", "ac"])
def test_a_bench_without_time_steps_is_solved_again_with_a_finer_tolerance(analysis):
    spread = parameter("spread", 0.0, -20.0, 20.0, variation("R2"))
    report = run(on_reference({"parameters": [spread]}, analysis, {"ac": 1.0}))
    [finding] = report.findings
    circuits = [report.record(case).result.provenance["compiled_sha256"] for case in (finding.worst.case, f"refinement-{finding.worst.case}")]
    assert report.status == "pass" and finding.refined.case == finding.worst.case and len(set(circuits)) == 2


def test_the_finest_tolerance_cannot_be_checked_by_a_finer_one():
    design = on_reference({"parameters": [LEVEL]})
    design["simulation_spec"]["testbenches"][0]["solver"] = {"reltol": 1e-7}
    report = run(design)
    assert report.status == "incomplete" and any("finest tolerance" in problem for problem in report.problems)


def test_an_assertion_without_a_bound_keeps_the_study_from_passing():
    design = divider({"one_at_a_time": {}}, minimum=2.0)
    design["simulation_spec"]["testbenches"][0]["assertions"].append({**assertion(), "id": "free"})
    report = run(design)
    assert report.status == "incomplete" and report.finding("out.minimum").worst.margin > 0
    [problem] = report.problems
    assert "free" in problem and not report.failures


def test_a_bench_without_any_bound_is_refused(monkeypatch):
    monkeypatch.setenv("PATH", "")
    design = divider({"one_at_a_time": {}}, minimum=2.0)
    del design["simulation_spec"]["testbenches"][0]["assertions"][0]["minimum"]
    with pytest.raises(ValueError, match="bound"):
        bench_problem(design, "study")


def test_a_measurement_that_fails_is_missing_and_not_a_broken_bound():
    """With 51 times the resistance the output never crosses the threshold, so there is no delay to judge."""
    design = rc_delay({"one_at_a_time": {}, "parameters": [parameter("resistor", 0.0, 0.0, 5e3, variation("R1"))]})
    design["simulation_spec"]["testbenches"][0]["assertions"] = [assertion("delay", threshold=0.5, reference="in", minimum=5.5e-4)]
    report = run(design)
    assert report.status == "incomplete" and not report.failures
    assert any("out: measurement unavailable" in problem for problem in report.problems)


def lost(case, stage, how):
    """A supply whose evaluation of one stage kills its worker or never ends."""
    if case.id.startswith(stage):
        os._exit(3) if how == "dies" else time.sleep(60)
    return {"out": 2.0 + case.axes["x"]}, [], {"solver": "test-1", "compiled_sha256": case.id}


@pytest.mark.parametrize("how", ["dies", "hangs"])
@pytest.mark.parametrize("stage", ["one-at-a-time-0002", "refinement"])
def test_a_worker_that_is_lost_is_missing_evidence(stage, how):
    plan = Plan.model_validate({"parameters": [parameter("x", 0.0, -1.0, 1.0)], "one_at_a_time": {}})
    problem = Problem("made-up", plan, (Objective("out", "minimum", 0.0),), partial(lost, stage=stage, how=how), refinable=True)
    report = run_study(problem, Execution(workers=2, timeout_s=1.0 if how == "hangs" else 60.0))
    assert report.status == "incomplete" and any(stage in problem for problem in report.problems)


@pytest.mark.parametrize("wrong", [
    {"workers": 0}, {"workers": 2.0}, {"workers": True}, {"workers": 65}, {"timeout_s": 0.0}, {"timeout_s": -1.0},
    {"timeout_s": math.nan}, {"timeout_s": math.inf}])
def test_an_execution_that_could_never_end_is_refused(wrong, monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(ValueError, match="workers|case limit"):
        run_study(bench_problem(divider({"one_at_a_time": {}}), "study"), Execution(**wrong))


def nothing_to_see(case):
    raise Unavailable("the licence server is down")


@pytest.mark.parametrize("methods", [{}, {"search": {"max_runs": 40}}, {"sampling": {"kind": "monte_carlo", "samples": 20, "seed": 1}}])
@pytest.mark.parametrize("cap", [1.25, 1.37])
def test_inputs_that_always_make_up_for_each_other_are_refused(methods, cap):
    """A source and its scale follow opposite curves, so their product stays 1, also where the ordering ends their way. Rounding is no effect."""
    source, scale = {"kind": "source", "id": "ref"}, {"kind": "source_scale", "id": "ref"}
    design = divider({"one_at_a_time": {}, **methods})
    [study] = design["simulation_spec"]["studies"]
    study["parameters"] = [parameter("source", 1.0, 0.5, 2.0, source, scale="log"), parameter("factor", 1.0, 0.5, 2.0, scale, scale="log"),
                           parameter("cap", cap, cap - 0.05, cap + 0.05, variation("R1"))]
    study["orderings"] = [{"lower": "source", "upper": "cap"}]
    study["correlations"] = [{"id": "calibrated", "together": ["source"], "opposed": ["factor"], "reason": "one calibrated set point"}]
    with pytest.raises(ValueError, match="circuit: calibrated changed nothing at any of") as refused:
        bench_problem(design, "study")
    levels = str(refused.value).partition("tried: ")[2].partition(" and ")[0].split(", ")
    assert len(levels) == len(set(levels)) >= 4 and "source 0.5 with factor 2" in levels
    study["correlations"][0] = {"id": "calibrated", "together": ["source", "factor"], "reason": "both of one lot"}
    assert bench_problem(design, "study").name == "study"


def test_an_input_that_changes_a_millionth_still_counts():
    design = divider({"one_at_a_time": {}})
    design["simulation_spec"]["studies"][0]["parameters"] = [parameter("top", 0.12345, 0.12335, 0.12355, variation("R1"))]
    assert bench_problem(design, "study").name == "study"
    design["simulation_spec"]["studies"][0]["parameters"] = [parameter("top", 0.12345, 0.12345 - 1e-11, 0.12345 + 1e-11, variation("R1"))]
    with pytest.raises(ValueError, match=r"top changed nothing.*\. A change of a number in the circuit counts from its 12th digit on$"):
        bench_problem(design, "study")


def test_a_study_stops_at_once_when_its_nominal_case_shows_nothing(monkeypatch):
    seen = []
    monkeypatch.setattr(engine, "evaluate_cases", lambda crew, cases: seen.extend(cases) or evaluate_cases(crew, cases))
    problem = bench_problem(divider({"extremes": {}, "search": {}}), "study")
    report = run_study(replace(problem, evaluate=nothing_to_see))
    assert [case.id for case in seen] == ["nominal-0001"] and report.status == "incomplete"
    assert any("nominal-0001" in problem and "licence server" in problem for problem in report.problems)


def test_the_nominal_case_is_solved_once_and_under_the_time_limit(monkeypatch):
    design = rc_delay({"one_at_a_time": {}, "parameters": [parameter("resistor", 0.0, -5.0, 5.0, variation("R1"))]})
    design["simulation_spec"]["testbenches"][0]["step_s"] = 5e-8
    with monkeypatch.context() as nowhere:
        nowhere.setenv("PATH", "")  # Without a solver, so nothing can be solved before the study runs.
        problem = bench_problem(design, "study")
    report = run_study(problem, Execution(timeout_s=0.05))
    assert report.status == "incomplete" and any("case limit of 0.05 s" in problem for problem in report.problems)


def test_command_line_reports_replays_and_notices_a_changed_circuit(tmp_path, capsys):
    design_file, report_file = tmp_path / "design.json", tmp_path / "report.json"
    design = divider({"extremes": {}})
    design_file.write_text(json.dumps(design))
    arguments = [str(design_file), "--study", "study", "--report", str(report_file)]
    assert main([*arguments, "--workers", "2"]) == 1
    assert "FAIL out.minimum" in capsys.readouterr().out
    recorded = json.loads(report_file.read_text())
    replay = [*arguments, "--replay", recorded["findings"][0]["worst"]["case"]]
    assert main(replay) == 0
    assert "DIFFERENT" not in capsys.readouterr().out

    def replays_with_a_difference(design, report, *names):
        design_file.write_text(json.dumps(design))
        report_file.write_text(json.dumps(report))
        assert main(replay) == 1
        shown = capsys.readouterr().out
        assert all(f"{name} DIFFERENT" in shown for name in names)

    changed = deepcopy(design)
    changed["components"][0]["value"] = "10.1k"
    replays_with_a_difference(changed, recorded, "design", "circuit", "waveform", "outcome")
    narrowed = deepcopy(design)
    narrowed["simulation_spec"]["studies"][0]["parameters"][0].update(nominal=10.0, low=9.0, high=11.0)
    replays_with_a_difference(narrowed, recorded, "design", "study", "inputs")
    forged = deepcopy(recorded)
    for case in forged["cases"]:
        case["provenance"].update(solver="ngspice-0", waveform_sha256="fake")
    replays_with_a_difference(design, forged, "solver", "waveform")
    (tmp_path / "bare.json").write_text("{}")
    for refused in (["--study", "missing"], ["--study", "study", "--replay", "extremes-0001"],
                    ["--study", "study", "--report", str(tmp_path / "missing" / "report.json")], ["--study", "study", "--report", str(tmp_path)]):
        with pytest.raises(SystemExit) as stop:
            main([str(design_file), *refused])
        assert stop.value.code == 2
    with pytest.raises(SystemExit) as stop:
        main([str(tmp_path / "bare.json"), "--study", "study"])
    assert stop.value.code == 2 and "no simulation_spec" in capsys.readouterr().err


# Inputs that reach the circuit

def on_reference(study, analysis="op", source=None, **corner):
    """A divider of two equal resistors behind the source `ref`."""
    bench = {"op": {"analysis": "op"}, "tran": {"analysis": "tran", "duration_s": 1e-3, "step_s": 1e-5},
             "dc": {"analysis": "dc", "sweep": {"source": "ref", "start": 0.0, "stop": 5.0, "points": 3}},
             "ac": {"analysis": "ac", "sweep": {"start": 10.0, "stop": 1e3, "points": 3}}}[analysis]
    bench |= {"sources": [{"id": "ref", "net": "IN", "kind": "dc", "value": 5.0, **(source or {})}],
              "probes": [{"id": "out", "kind": "voltage", "net": "OUT"}], "assertions": [assertion(minimum=0.0)]}
    return circuit({"R1": ("10k", "IN", "OUT"), "R2": ("10k", "OUT", "GND")}, bench, {"one_at_a_time": {}, **study}, **corner)


FACTOR = parameter("factor", 1.0, 0.5, 2.0, {"kind": "source_scale", "id": "ref"}, unit="")
LEVEL = parameter("level", 6.0, 4.0, 8.0, {"kind": "source", "id": "ref"}, unit="V")


def outputs(report):
    return [record.result.metrics["out"] for record in report.records if record.stage != "refinement"]


@pytest.mark.parametrize("source, corner, nominal", [
    ({}, {}, 2.5), ({}, {"sources": {"ref": 6.0}}, 3.0), ({"kind": "pulse", "low": 1.0, "width_s": 1.0, "period_s": 2.0}, {}, 2.5)])
def test_a_factor_scales_the_level_that_is_in_force(source, corner, nominal):
    """A corner that sets the source to 6 V used to win over the factor, so that every case saw 6 V."""
    report = run(on_reference({"parameters": [FACTOR]}, source=source, **corner))
    assert outputs(report) == pytest.approx([nominal, nominal / 2, 2 * nominal]) and report.status == "pass"


def test_a_level_and_a_factor_on_one_source_multiply():
    report = run(on_reference({"parameters": [FACTOR, LEVEL], "extremes": {}}))
    for record in report.records:
        assert record.result.metrics["out"] == pytest.approx(record.vector["factor"] * record.vector["level"] / 2)
    assert (min(outputs(report)), max(outputs(report))) == (pytest.approx(1.0), pytest.approx(8.0))


def test_a_factor_scales_the_small_signal_too():
    """The source has no other level, so nothing else can show that the factor reached the circuit."""
    report = run(on_reference({"parameters": [FACTOR]}, "ac", {"value": 0.0, "ac": 0.2}))
    assert outputs(report) == pytest.approx([0.1, 0.05, 0.2])


@pytest.mark.parametrize("levels, doubled", [
    ({"kind": "dc", "value": 1.0, "ac": 0.2}, {"value": 2.0, "ac": 0.4}),
    ({"kind": "current", "value": 1.0}, {"value": 2.0}),
    ({"kind": "sine", "value": 1.0, "amplitude": 0.2, "frequency_hz": 30.0}, {"value": 2.0, "amplitude": 0.4}),
    ({"kind": "pulse", "value": 1.0, "low": 0.2, "width_s": 0.1, "period_s": 1.0}, {"value": 2.0, "low": 0.4}),
    ({"kind": "pwl", "value": 1.0, "points": [[0.0, 0.2], [1.0, 1.0]]}, {"value": 2.0, "points": [[0.0, 0.4], [1.0, 2.0]]})])
def test_a_factor_scales_the_levels_of_every_kind_of_source_and_nothing_else(levels, doubled):
    design = on_reference({"parameters": [FACTOR]}, "tran", levels)
    study = Study.model_validate(design["simulation_spec"]["studies"][0])
    [bench] = case_design(design, study, {"factor": 2.0})["simulation_spec"]["testbenches"]
    assert bench["sources"] == [{"id": "ref", "net": "IN", **levels, **doubled}]


OPENED = {"faults": {"R2": "open"}}
RAMP = {"kind": "pwl", "points": [[0.0, 1.0], [1.0, 2.0]]}
TOLERANCE = parameter("spread", 0.0, -20.0, 20.0, variation("R2"))
BOTH = parameter("spread", 0.0, -20.0, 20.0, variation("R1"), variation("R2"))
DRIFT = parameter("drift", 0.0, -100.0, 100.0, variation("R2", "tempco_ppm"), unit="ppm/K")
AMBIENT = parameter("ambient", 25.0, 0.0, 85.0, {"kind": "temperature_c"}, unit="degC")


@pytest.mark.parametrize("design, named", [
    (on_reference({"parameters": [LEVEL, TOLERANCE]}, **OPENED), ("spread", "R2")),
    (on_reference({"parameters": [LEVEL, BOTH]}, **OPENED), ("spread", "R2")),
    (on_reference({"parameters": [DRIFT, LEVEL]}), ("drift", "R2")),
    (on_reference({"parameters": [LEVEL]}, "tran", RAMP), ("level", "ref")),
    (on_reference({"parameters": [LEVEL]}, "dc"), ("level", "ref")),
    (on_reference({"parameters": [FACTOR]}, "dc", {"ac": 1.0}), ("factor", "ref")),
    (on_reference({"parameters": [FACTOR]}, "op", {"kind": "pulse", "value": 0.0, "low": 1.0, "width_s": 1.0, "period_s": 2.0}), ("factor", "ref")),
    (on_reference({"parameters": [FACTOR]}, "ac", {"kind": "sine", "value": 0.0, "amplitude": 1.0, "frequency_hz": 50.0}), ("factor", "ref")),
    (on_reference({"parameters": [FACTOR]}, "op", {**RAMP, "value": 0.0}), ("factor", "ref")),
], ids=["opened part", "one of two parts opened", "drift without a temperature", "value of a ramp", "value of a swept source",
        "factor on a swept source", "pulse without a transient", "sine without a transient", "ramp without a transient"])
def test_an_input_that_changes_nothing_is_refused_by_name(design, named, monkeypatch):
    monkeypatch.setenv("PATH", "")  # The refusal needs no solver.
    with pytest.raises(ValueError, match="changed nothing") as refused:
        bench_problem(design, "study")
    assert all(name in str(refused.value) for name in named)


def test_every_kind_of_target_reaches_the_circuit(monkeypatch):
    monkeypatch.setenv("PATH", "")
    curves = {"L1": {"bias": [[0.0, 1.0], [1.0, 0.75]]}, "R1": {"temperature": [[0.0, 1.1], [25.0, 1.0], [85.0, 0.8]]}}
    bench = {"analysis": "tran", "duration_s": 1e-3, "step_s": 1e-5,
             "sources": [{"id": "in", "net": "IN", "kind": "dc", "value": 5.0, "resistance_ohm": 1.0, "inductance_h": 1e-6}],
             "loads": [{"id": "load", "net": "OUT", "resistance_ohm": 1e3}],
             "probes": [{"id": "out", "kind": "voltage", "net": "OUT"}], "assertions": [assertion(minimum=0.0)]}
    targets = {"level": ({"kind": "source", "id": "in"}, 5.0, 4.0, 6.0), "factor": ({"kind": "source_scale", "id": "in"}, 1.0, 0.9, 1.1),
               "lead-ohm": ({"kind": "source_resistance_ohm", "id": "in"}, 1.0, 0.5, 2.0),
               "lead-henry": ({"kind": "source_inductance_h", "id": "in"}, 1e-6, 5e-7, 2e-6),
               "load": ({"kind": "load_scale", "id": "load"}, 1.0, 0.5, 2.0), "ambient": ({"kind": "temperature_c"}, 25.0, 0.0, 85.0),
               "value": ({"kind": "parameter", "ref": "R2", "name": "value"}, 1e3, 900.0, 1100.0),
               "spread": (variation("C1"), 0.0, -10.0, 10.0), "ageing": (variation("C1", "derating"), 0.9, 0.8, 1.0),
               "drift": (variation("C1", "tempco_ppm"), 0.0, -100.0, 100.0), "esr": (variation("C1", "esr_ohm"), 0.1, 0.05, 0.2),
               "esl": (variation("C1", "esl_h"), 1e-9, 5e-10, 2e-9), "bend": (variation("L1", "bias_change"), 1.0, 0.5, 1.5),
               "warmth": (variation("R1", "temperature_change"), 1.0, 0.5, 1.5)}
    parts = {"R1": ("1k", "IN", "OUT"), "L1": ("1mH", "IN", "OUT"), "C1": ("1uF", "OUT", "GND"), "R2": ("1k", "OUT", "GND")}
    parameters = [parameter(name, nominal, low, high, target, unit="") for name, (target, nominal, low, high) in targets.items()]
    design = circuit(parts, bench, {"one_at_a_time": {}, "parameters": parameters}, variations=curves)
    assert len(bench_problem(design, "study").plan.parameters) == len(targets)


def follows(name, of, points, *targets):
    return {"id": name, "unit": "V", "of": of, "curve": points, "targets": list(targets), "provenance": "assumption",
            "source": "invented for this test"}


def test_an_input_may_act_only_between_its_bounds():
    """The supply dips at 10 degC alone, which no bound shows. The study used to be refused."""
    supply = follows("supply", "ambient", [[0.0, 5.0], [10.0, 4.0], [25.0, 5.0], [50.0, 5.0]], {"kind": "source", "id": "ref"})
    ambient = parameter("ambient", 25.0, 0.0, 50.0, unit="degC")
    report = run(on_reference({"parameters": [ambient], "derived": [supply], "one_at_a_time": {"levels_per_side": 5}}))
    assert min(outputs(report)) == pytest.approx(2.0) and max(outputs(report)) == pytest.approx(2.5)


def test_two_inputs_that_cancel_each_other_are_refused(monkeypatch):
    monkeypatch.setenv("PATH", "")
    inputs = [parameter("level", 1.0, 0.5, 2.0, {"kind": "source", "id": "ref"}, unit="V", scale="log"),
              parameter("factor", 1.0, 0.5, 2.0, {"kind": "source_scale", "id": "ref"}, unit="", scale="log")]
    pair = {"id": "calibrated", "together": ["level"], "opposed": ["factor"], "reason": "one set point"}
    with pytest.raises(ValueError, match="calibrated changed nothing"):
        bench_problem(on_reference({"parameters": inputs, "correlations": [pair]}), "study")
    assert bench_problem(on_reference({"parameters": inputs}), "study")


def test_an_input_may_act_only_together_with_another_one():
    """A temperature coefficient changes nothing at 25 °C, but the study varies the temperature as well."""
    report = run(on_reference({"parameters": [DRIFT, AMBIENT], "extremes": {}}))
    alone, corners = outputs(report)[:5], outputs(report)[5:]
    assert report.status == "pass" and set(alone) == {2.5} and len(set(corners)) == len(corners) == 4


def test_an_input_that_moves_no_margin_is_named():
    """The temperature reaches the deck, but neither resistor has any data on it."""
    summary = run(on_reference({"parameters": [LEVEL, AMBIENT]})).summary()
    [line] = [line for line in summary.splitlines() if "changed no margin" in line]
    assert "ambient" in line and "level" not in line


def test_copper_without_capacitance_cannot_vary_it():
    design = json.loads((EXAMPLES / "interconnect/plane-feed/design.json").read_text())
    [network] = design["simulation_spec"]["interconnect"]
    network["shunts"], span = [], network["provenance"]["capacitance"]
    target = {"kind": "interconnect_scale", "id": network["id"], "name": "capacitance"}
    design["simulation_spec"]["studies"] = [{"id": "study", "bench": "load-step", "one_at_a_time": {}, "parameters": [
        parameter("copper", 1.0, span["low"], span["high"], target, unit="")]}]
    with pytest.raises(ValueError, match="copper changed nothing.*capacitance"):
        bench_problem(design, "study")


# Designs as people write them

def test_a_study_changes_nothing_about_the_design_that_declares_it():
    studied = divider({"one_at_a_time": {}})
    plain = {**studied, "simulation_spec": {key: value for key, value in studied["simulation_spec"].items() if key != "studies"}}
    assert solve(studied, {}).compiled_sha256 == solve(plain, {}).compiled_sha256
    assert "studies" not in SimulationSpec.model_validate(plain["simulation_spec"]).model_dump(exclude_none=True)


@pytest.mark.parametrize("target, message", [
    (variation("R9"), "study binding"), ({"kind": "source", "id": "other"}, "study source"), ({"kind": "load_scale", "id": "x"}, "study load"),
    ({"kind": "interconnect_scale", "id": "x", "name": "resistance"}, "study interconnect")])
def test_targets_that_the_circuit_does_not_have_are_refused(target, message):
    with pytest.raises(ValueError, match=message):
        bench_problem(on_reference({"parameters": [parameter("x", 1.0, 0.5, 2.0, target)]}), "study")


def test_a_mistyped_network_is_refused_when_the_design_is_loaded():
    design = json.loads((EXAMPLES / "interconnect/plane-feed/design.json").read_text())
    [network] = design["simulation_spec"]["interconnect"]
    for name, known in ((network["id"], True), (network["id"] + "x", False)):
        copper = parameter("copper", 1.0, 0.5, 2.0, {"kind": "interconnect_scale", "id": name, "name": "resistance"}, unit="")
        design["simulation_spec"]["studies"] = [{"id": "study", "bench": "load-step", "one_at_a_time": {}, "parameters": [copper]}]
        if known:
            assert SimulationSpec.model_validate(design["simulation_spec"]).studies
        else:
            with pytest.raises(ValueError, match="unknown study interconnect"):
                SimulationSpec.model_validate(design["simulation_spec"])


def test_fields_that_are_null_count_as_missing():
    scale = parameter("load", 1.0, 0.5, 2.0, {"kind": "load_scale", "id": "load"}, unit="")
    design = on_reference({"parameters": [scale]}, "tran", load_scale=None, temperature_c=None)
    [bench] = design["simulation_spec"]["testbenches"]
    bench |= {"solver": {"max_step_s": None, "reltol": None}, "loads": [{"id": "load", "net": "OUT", "resistance_ohm": 1e4}]}
    bench["assertions"][0]["minimum"] = 1.0
    report = run(design)
    assert report.status == "pass" and report.finding("out.minimum").refined.margin == pytest.approx(5 / 4 - 1)


@pytest.mark.parametrize("coupled, is_told", [("power-on", False), ("studied", True)])
def test_a_result_says_that_the_firmware_loop_of_its_bench_was_left_out(coupled, is_told):
    """A loop on another bench of the design does not matter."""
    design = json.loads((EXAMPLES / "coupling/oscillator.json").read_text())
    spec = design["simulation_spec"]
    studied = {**deepcopy(spec["testbenches"][0]), "id": "studied", "duration_s": 1e-3, "corners": [],
               "assertions": [{"id": "rail", "requirement": "period", "probe": "rail", "metric": "last", "minimum": 1.0}]}
    spec["testbenches"].append(studied)
    spec["couplings"][0]["bench"] = coupled
    supply = parameter("supply", 1.0, 0.9, 1.1, {"kind": "source_scale", "id": "supply"}, unit="")
    spec["studies"] = [{"id": "study", "bench": "studied", "one_at_a_time": {}, "parameters": [supply]}]
    report = run(design)
    told = [line for line in json.loads(report.to_json())["limitations"] if "firmware loop oscillator" in line]
    assert len(told) == is_told and all(line in report.summary() for line in told)
    assert report.status == "pass"


def test_a_result_names_every_known_fault_of_its_parts_once():
    """Two fuses in the released version that never opens, and one in the present version."""
    design = on_reference({"parameters": [FACTOR]})
    package = {key: value for key, value in models.inspect("fuse0466").items() if key in ("mpn", "footprint")}
    nets = {"F1": ("OUT", "A"), "F2": ("A", "B"), "F3": ("B", "LOAD")}
    design["components"] += [{"ref": "R3", "value": "10k", "pins": {"1": "LOAD", "2": "GND"}},
                             *({"ref": ref, "value": "fuse", "pins": {"1": first, "2": second}, **package} for ref, (first, second) in nets.items())]
    bindings = design["simulation_spec"]["bindings"]
    old = {"model": "fuse0466", "pin_map": {"p": "1", "n": "2"}, "digest": versions("fuse0466")["1"]["digest"]}
    bindings |= {"R3": bindings["R1"], "F1": old, "F2": old, "F3": {key: value for key, value in old.items() if key != "digest"}}
    report = run(design)
    [told] = [line for line in json.loads(report.to_json())["limitations"] if known_fault("fuse0466", "1") in line]
    assert "F1, F2: fuse0466 version 1" in told and "F3" not in told and told in report.summary()
    assert report.status == "pass"


def test_a_result_repeats_what_a_run_of_the_circuit_says_about_itself():
    """Here that its lead is one constant inductance. In other circuits it is a net whose charge at the start nobody declared."""
    design = on_reference({"parameters": [FACTOR]}, "tran", {"resistance_ohm": 1.0, "inductance_h": 1e-6})
    notes = solve(design, {}).compiled["limitations"]
    assert notes and set(notes) <= set(run(design).limitations)


@pytest.mark.parametrize("probe, metric", [
    ({"kind": "voltage", "net": "OUT"}, {"metric": "last"}), ({"kind": "current", "source": "ref"}, {"metric": "last"}),
    ({"kind": "power", "source": "ref"}, {"metric": "energy"}), ({"kind": "voltage", "net": "OUT"}, {"metric": "rise_time"})])
def test_bounds_have_the_units_of_a_solved_bench(probe, metric):
    design = on_reference({"parameters": [FACTOR]}, "tran", RAMP)
    design["simulation_spec"]["testbenches"][0] |= {
        "probes": [{"id": "out", **probe}], "assertions": [{**assertion(minimum=-1e9), **metric}]}
    [objective] = bench_problem(design, "study").objectives
    [check] = solve(case_design(design, Study.model_validate(design["simulation_spec"]["studies"][0]), {"factor": 1.0}), {}).checks()
    assert objective.unit == check["unit"] != ""


def test_the_unit_of_a_device_state_comes_from_its_model():
    design = on_reference({"parameters": [FACTOR]}, "tran")
    package = {key: value for key, value in models.inspect("fuse0466").items() if key in ("mpn", "footprint")}
    design["components"] += [{"ref": "F1", "value": "fuse", "pins": {"1": "OUT", "2": "LOAD"}, **package},
                             {"ref": "R3", "value": "10k", "pins": {"1": "LOAD", "2": "GND"}}]
    spec = design["simulation_spec"]
    spec["bindings"] |= {"F1": {"model": "fuse0466", "pin_map": {"p": "1", "n": "2"}}, "R3": spec["bindings"]["R1"]}
    spec["testbenches"][0] |= {"probes": [{"id": "out", "kind": "device_state", "ref": "F1", "observable": "temperature"}],
                               "assertions": [assertion("max", maximum=100.0)]}
    [objective] = bench_problem(design, "study").objectives
    [check] = solve(design, {}).checks()
    assert objective.unit == check["unit"] != ""


# Every kind of target

def test_each_target_sets_its_corner_value():
    design = circuit({"C1": ("1uF", "IN", "GND"), "R1": ("1k", "IN", "GND")}, {
        "analysis": "op", "sources": [{"id": "in", "net": "IN", "kind": "pwl", "value": 1.0, "points": [[0.0, 1.0], [1.0, 2.0]],
                                       "resistance_ohm": 1.0}],
        "loads": [{"id": "mcu", "net": "IN", "resistance_ohm": 100.0}],
        "probes": [{"id": "out", "kind": "voltage", "net": "IN"}], "assertions": [assertion(minimum=0.1)]},
        {"extremes": {}, "parameters": [
            parameter("ambient", 25.0, 0.0, 50.0, {"kind": "temperature_c"}, unit="C"),
            parameter("level", 1.0, 0.5, 2.0, {"kind": "source_scale", "id": "in"}, unit=""),
            parameter("lead", 1.0, 0.5, 2.0, {"kind": "source_resistance_ohm", "id": "in"}, unit="ohm"),
            parameter("load", 1.0, 0.5, 2.0, {"kind": "load_scale", "id": "mcu"}, unit=""),
            parameter("loss", 1.0, 0.5, 1.5, variation("C1", "bias_change"), unit=""),
            parameter("drift", 1.0, 0.0, 2.0, variation("C1", "temperature_change"), unit=""),
            parameter("esl", 1e-9, 5e-10, 2e-9, variation("C1", "esl_h"), unit="H")]},
        variations={"C1": {"bias": [[0.0, 0.9], [5.0, 0.5]], "temperature": [[0.0, 0.8], [25.0, 1.0], [50.0, 0.9]]}})
    study = Study.model_validate(design["simulation_spec"]["studies"][0])
    values = {"ambient": 0.0, "level": 2.0, "lead": 0.5, "load": 2.0, "loss": 1.5, "drift": 0.5, "esl": 2e-9}
    [bench] = case_design(design, study, values)["simulation_spec"]["testbenches"]
    [corner] = bench["corners"]
    assert corner["temperature_c"] == 0.0 and corner["load_scale"] == {"mcu": 2.0}
    assert corner["source_resistance_ohm"] == {"in": 0.5}
    assert bench["sources"][0]["points"] == [[0.0, 2.0], [1.0, 4.0]] and bench["sources"][0]["value"] == 2.0
    capacitor = corner["variations"]["C1"]
    assert capacitor["bias"] == [[0.0, 0.9], [5.0, pytest.approx(0.3)]] and capacitor["esl_h"] == 2e-9
    assert capacitor["temperature"] == [[0.0, pytest.approx(0.9)], [25.0, 1.0], [50.0, pytest.approx(0.95)]]
    assert design["simulation_spec"]["testbenches"][0]["sources"][0]["value"] == 1.0
    assert solve(case_design(design, study, values), {}).checks()[0]["value"] == pytest.approx(
        2.0 / (0.5 * (1 / 1000 + 1 / 50) + 1), rel=1e-6)


def test_extracted_copper_varies_within_its_declared_range():
    """The board example: more inductance in the feed deepens the dip of a load step."""
    design = json.loads((EXAMPLES / "interconnect/plane-feed/design.json").read_text())
    network = design["simulation_spec"]["interconnect"][0]
    span = network["provenance"]["inductance"]
    target = {"kind": "interconnect_scale", "id": network["id"], "name": "inductance"}
    copper = parameter("copper", 1.0, span["low"], span["high"], target, unit="")
    bench = next(bench for bench in design["simulation_spec"]["testbenches"] if bench["id"] == "load-step")
    design["simulation_spec"]["studies"] = [{"id": "study", "bench": bench["id"], "one_at_a_time": {}, "parameters": [copper]}]
    report = run(design)
    [finding] = [item for item in report.findings if item.objective.bound == "minimum"][:1]
    levels = dict(finding.sensitivities[0].levels)
    assert levels[1.0] < levels[0.0] < levels[-1.0] and not report.problems

    design["simulation_spec"]["studies"][0]["parameters"][0]["high"] = 2 * span["high"]
    assert any("INTERCONNECT_SCALE" in problem for problem in run(design).problems)
