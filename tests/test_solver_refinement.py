"""Refinement tightens the tolerance the solver actually gets."""

import re

import pytest
from coupling_fixtures import coupling, rc_design

from tracecad.sim import models, service
from tracecad.sim.backends import ngspice
from tracecad.sim.firmware.circuit import BenchCircuit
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


def observe_coupling(design, monkeypatch, *, sense=(0, 0, 0, 0, 0)):
    def samples(compiled, bench, *, timeout_s):
        end = bench["duration_s"]
        times = [0.0, end / 4, end / 2, 3 * end / 4, end]
        return {"x": times, "traces": [
            {"name": probe["id"], "values": [3.3] * len(times) if probe["id"] == "chip-supply" else list(sense)}
            for probe in bench["probes"]
        ]}

    monkeypatch.setattr(ngspice, "run", samples)
    observations = []
    for variant in (NOMINAL, REFINED):
        wired = BenchCircuit(design, coupling(), "nominal", variant)
        observations.append(wired._observe(wired._driven_bench([], ())))
    return observations


@pytest.mark.parametrize(("fuse", "solver", "first", "finer"), TRANSIENT_CASES)
def test_firmware_refines_the_emitted_tolerance(fuse, solver, first, finer, monkeypatch):
    nominal, refined = observe_coupling(circuit(fuse, **({"solver": solver} if solver else {})), monkeypatch)
    assert reltol(nominal.solution.compiled["deck"]) == first
    assert reltol(refined.solution.compiled["deck"]) == pytest.approx(finer, rel=1e-12, abs=0)


def test_finer_firmware_observation_flags_a_small_turnaround(monkeypatch):
    # A 20 µV reversal in the undefined band is below the first allowance (68 µV) but above the finer one (8.6 µV).
    nominal, refined = observe_coupling(circuit(True), monkeypatch, sense=(0, 1.6, 1.59998, 3.3, 3.3))
    assert not any("turns around" in doubt.text for doubt in nominal.view.doubts)
    assert any("turns around" in doubt.text for doubt in refined.view.doubts)
    assert nominal.view.waves.error_v == pytest.approx(68e-6, rel=1e-12, abs=0)
    assert refined.view.waves.error_v == pytest.approx(8.6e-6, rel=1e-12, abs=0)
