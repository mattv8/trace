"""Refinement tightens the tolerance the solver actually gets."""

import re

import pytest
from coupling_fixtures import coupling, rc_design

from tracecad.sim import models, service
from tracecad.sim.backends import ngspice
from tracecad.sim.firmware.circuit import BenchCircuit
from tracecad.sim.firmware.distances import Errors, too_small
from tracecad.sim.firmware.history import GuestRun, PadChange
from tracecad.sim.firmware.locate import SolverFailure
from tracecad.sim.firmware.variants import NOMINAL, REFINED
from tracecad.sim.matrix import Case
from tracecad.sim.study import testbench
from tracecad.sim.study.engine import REFINEMENT
from tracecad.sim.study_contracts import Study

TRANSIENT_CASES = [
    pytest.param(True, {}, 1e-5, 1e-6, id="fuse-default"),
    pytest.param(True, {"method": "gear"}, 1e-6, 1e-7, id="fuse-gear"),
    pytest.param(True, {"reltol": 5e-5}, 1e-5, 1e-6, id="fuse-looser-request"),
    pytest.param(True, {"reltol": 1e-6}, 1e-6, 1e-7, id="fuse-tighter-request"),
    pytest.param(True, {"reltol": 1e-7}, 1e-7, 1e-7, id="fuse-at-floor"),
    pytest.param(True, {"reltol": None, "method": None}, 1e-5, 1e-6, id="fuse-null-options"),
    pytest.param(False, {}, None, 1e-4, id="no-thermal-part"),
]


def circuit(fuse, **bench):
    design = rc_design(**({"duration_s": 2e-3} | bench))
    if fuse:
        model = models.inspect("fuse0466")
        design["components"][0]["pins"]["3"] = "FUSED"
        design["components"].append({
            "ref": "F1", "value": "fuse", "pins": {"1": "3V3", "2": "FUSED"},
            "mpn": model["mpn"], "footprint": model["footprint"],
        })
        design["simulation_spec"]["bindings"]["F1"] = {"model": "fuse0466", "pin_map": {"p": "1", "n": "2"}}
    return design


def reltol(deck):
    option = re.search(r"^\.options (?:[^\n]* )?reltol=(\S+)", deck, re.MULTILINE)
    return float(option[1]) if option else None


def max_step(deck):
    directive = next(line for line in deck.splitlines() if line.startswith(".tran "))
    return float(directive.split()[-1])


def study_decks(design, monkeypatch):
    study = Study.model_validate({
        "id": "study", "bench": "b", "one_at_a_time": {}, "parameters": [{
            "id": "level", "nominal": 3.3, "low": 3.2, "high": 3.4, "provenance": "assumption",
            "source": "Simulated source range", "unit": "V", "targets": [{"kind": "source", "id": "supply"}],
        }],
    })

    def compile_only(varied, settings):
        return service._compile(varied, settings)[2]["deck"]

    monkeypatch.setattr(testbench, "solve_case", compile_only)
    return [testbench.evaluate(design, study, Case("test", {"level": 3.3, **axes})) for axes in ({}, {REFINEMENT: 4})]


@pytest.mark.parametrize(("fuse", "solver", "first", "finer"), TRANSIENT_CASES)
def test_study_refines_the_emitted_tolerance(fuse, solver, first, finer, monkeypatch):
    decks = study_decks(circuit(fuse, **({"solver": solver} if solver else {})), monkeypatch)
    assert reltol(decks[0]) == first
    assert reltol(decks[1]) == pytest.approx(finer, rel=1e-12, abs=0)
    assert [max_step(deck) for deck in decks] == [2e-6, 5e-7]


@pytest.mark.parametrize(("analysis", "sweep"), [
    ("op", None),
    ("dc", {"source": "supply", "start": 0.0, "stop": 5.0, "points": 3}),
    ("ac", {"start": 10.0, "stop": 1e3, "points": 3}),
])
def test_study_refines_tolerance_without_a_time_step(analysis, sweep, monkeypatch):
    design = circuit(False, analysis=analysis, duration_s=None, step_s=None, sweep=sweep, solver={"reltol": 5e-5})
    decks = study_decks(design, monkeypatch)
    assert reltol(decks[0]) == 5e-5
    assert reltol(decks[1]) == pytest.approx(5e-6, rel=1e-12, abs=0)


def observe_coupling(design, monkeypatch, *, corner="nominal", reltol_ratio=10,
                     supply=(3.3, 3.3, 3.3, 3.3, 3.3)):
    def samples(compiled, bench, *, timeout_s):
        end = bench["duration_s"]
        times = [0.0, end / 4, end / 2, 3 * end / 4, end]
        return {"x": times, "traces": [
            {"name": probe["id"], "values": list(supply) if probe["id"] == "chip-supply" else [0.0] * len(times)}
            for probe in bench["probes"]
        ]}

    monkeypatch.setattr(ngspice, "run", samples)
    observations = []
    run = GuestRun((PadChange(0, 18, "0", "N"),))
    for variant in (NOMINAL, REFINED):
        wired = BenchCircuit(design, coupling(reltol_ratio=reltol_ratio), corner, variant)
        bench = wired._driven_bench(wired._drivers(run), ())
        observations.append((wired, wired._observe(bench)))
    return observations


@pytest.mark.parametrize(("fuse", "solver", "first", "finer"), TRANSIENT_CASES)
def test_firmware_refines_the_emitted_tolerance(fuse, solver, first, finer, monkeypatch):
    (_, nominal), (_, refined) = observe_coupling(circuit(fuse, **({"solver": solver} if solver else {})), monkeypatch)
    assert reltol(nominal.solution.compiled["deck"]) == first
    assert reltol(refined.solution.compiled["deck"]) == pytest.approx(finer, rel=1e-12, abs=0)


def test_finer_firmware_accepts_a_null_binding_digest(monkeypatch):
    design = circuit(True)
    design["simulation_spec"]["bindings"]["R1"]["digest"] = None
    (_, nominal), (_, refined) = observe_coupling(design, monkeypatch)
    assert reltol(nominal.solution.compiled["deck"]) == 1e-5
    assert reltol(refined.solution.compiled["deck"]) == pytest.approx(1e-6, rel=1e-12, abs=0)


@pytest.mark.parametrize(("ratio", "finer"), [(4, 2.5e-6), (200, 1e-7)])
def test_firmware_honors_the_declared_tolerance_ratio_until_the_floor(ratio, finer, monkeypatch):
    (_, nominal), (_, refined) = observe_coupling(circuit(True), monkeypatch, reltol_ratio=ratio)
    assert reltol(nominal.solution.compiled["deck"]) == 1e-5
    assert reltol(refined.solution.compiled["deck"]) == pytest.approx(finer, rel=1e-12, abs=0)


def test_firmware_refinement_resolves_the_named_corner(monkeypatch):
    # The other corner cannot resolve. It is not part of either solve of "hot".
    design = circuit(True, corners=[
        {"id": "other", "parameters": {"R1": {"unrecognized": 1}}},
        {"id": "hot", "parameters": {"R1": {"value": 20_000}}},
    ])
    (_, nominal), (_, refined) = observe_coupling(design, monkeypatch, corner="hot")
    for observation, tolerance in ((nominal, 1e-5), (refined, 1e-6)):
        compiled = observation.solution.compiled
        assert compiled["models"]["R1"]["parameters"]["value"] == 20_000
        assert reltol(compiled["deck"]) == pytest.approx(tolerance, rel=1e-12, abs=0)


def test_finer_firmware_turns_a_binding_error_into_a_solver_failure():
    design = circuit(True)
    design["simulation_spec"]["bindings"]["R1"]["digest"] = "0" * 64
    with pytest.raises(SolverFailure, match="model digest mismatch"):
        wired = BenchCircuit(design, coupling(), "nominal", REFINED)
        wired._driven_bench([], ())


@pytest.mark.parametrize("probe", ["chip-supply", "chip-gpio34"])
def test_finer_firmware_can_check_a_probe_added_by_the_loop(probe, monkeypatch):
    design = circuit(True, assertions=[
        {"id": "level", "requirement": "range", "probe": probe, "metric": "max", "maximum": 3.6},
    ])
    design["simulation_spec"]["requirements"] = {"range": "Keep the voltage below 3.6 V"}
    (_, nominal), (_, refined) = observe_coupling(design, monkeypatch)
    assert nominal.solution.checks()[0]["status"] == refined.solution.checks()[0]["status"] == "pass"
    assert reltol(refined.solution.compiled["deck"]) == pytest.approx(1e-6, rel=1e-12, abs=0)


def test_firmware_tolerance_lookup_uses_the_actual_driven_loads(monkeypatch):
    # This loop has an output driver and no declared chip current, so no fallback load belongs on its bench.
    design = circuit(True, loads=[{"id": "chip-current", "net": "FUSED", "resistance_ohm": 100}])
    (_, nominal), (_, refined) = observe_coupling(design, monkeypatch)
    assert nominal.solution.bench["loads"] == refined.solution.bench["loads"]
    assert len(refined.solution.bench["loads"]) == 1


@pytest.mark.parametrize("fuse", [False, True], ids=["no-fuse", "fuse"])
def test_firmware_voltage_allowance_uses_the_requested_tolerance(fuse, monkeypatch):
    (_, nominal), (_, refined) = observe_coupling(circuit(fuse), monkeypatch)
    assert nominal.view.waves.error_v == pytest.approx(6602e-6, rel=1e-12, abs=0)
    assert refined.view.waves.error_v == pytest.approx(662e-6, rel=1e-12, abs=0)


def test_fuse_does_not_remove_doubt_about_a_rail_close_to_its_operating_limit(monkeypatch):
    # The rail stays above 3 V but comes within 1 mV of it while the chip is running.
    (wired, nominal), _ = observe_coupling(circuit(True), monkeypatch, supply=(3.3, 3.3, 3.001, 3.3, 3.3))
    doubts = too_small(wired._boundary, nominal.view, Errors(1e-6, 1e-6), 1e-6, None)
    assert any("lowest operating voltage" in doubt.text for doubt in doubts)
