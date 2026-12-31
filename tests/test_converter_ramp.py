"""The slope compensation of the LMR36510A in its current record, and what that changes for released versions and their results."""

import shutil
from dataclasses import replace

import pytest
from converter_designs import PROBES, REGULATOR, current, design, solve, switching
from converter_reference import ripple_current

from tracecad.sim import models, service
from tracecad.sim.compiler import compile_circuit
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.devices import versions
from tracecad.sim.devices.buck_lmr36510 import _FIXED_LIMIT_NOTE, _VALUES_NOTE
from tracecad.sim.study.testbench import bench_problem

FORMS = pytest.mark.parametrize("converter", [REGULATOR, switching(REGULATOR, 0.5)], ids=["averaged", "switching"])
EARLIER = {"lmr36510a": "3", "lmr36510a_switching": "1"}
SAME_CIRCUIT = {"lmr36510a": ["3", "4", "5"], "lmr36510a_switching": ["1", "2", "3"]}


def pinned(converter, version: str) -> dict:
    circuit = design(converter, {"analysis": "tran", "duration_s": 1e-3, "step_s": 1e-6, "probes": PROBES, "loads": [current(0.5)],
                                 "sources": [converter.supply()], "initial_v": {"RAIL": converter.output_v}})
    circuit["simulation_spec"]["bindings"]["U4"]["digest"] = versions(converter.model)[version]["digest"]
    return circuit


def corrections(report: dict) -> list[dict]:
    return [item for item in report["diagnostics"] if item["code"] == "LIMITATION_CORRECTION"]


@FORMS
def test_the_ramp_is_eight_tenths_of_an_ampere_per_clock_period(converter):
    """TI: M = 0.625 in equation 5 of SNVSBD7B stands for 0.8 A, and the simulation model SNVMBX9 Rev. A has 0.79 A."""
    record = models.inspect(converter.model)["characterization"]
    slope, clock = record["assumptions"]["slope_compensation"], record["facts"]["switching_frequency"]["typ"]
    assert [slope[end] / clock for end in ("low", "nominal", "high")] == pytest.approx([0.64, 0.8, 0.96])


@FORMS
@pytest.mark.parametrize("settled", [False, True], ids=["declared", "settled"])
@pytest.mark.parametrize("forced_pwm", [0.0, 1.0], ids=["auto", "forced-pwm"])
def test_a_new_record_or_option_changes_no_default_circuit(converter, settled, forced_pwm):
    """First the stated range moved, then the option came. A design that is pinned to an earlier version gets the same lines."""
    converter, decks = replace(converter, parameters=converter.parameters | {"forced_pwm": forced_pwm}), []
    assert SAME_CIRCUIT[converter.model][-1] == list(versions(converter.model))[-1]
    for version in SAME_CIRCUIT[converter.model]:
        circuit = pinned(converter, version)
        if settled:
            del circuit["simulation_spec"]["testbenches"][0]["initial_v"]
        spec = SimulationSpec.model_validate(circuit["simulation_spec"]).model_dump(exclude_none=True)
        [bench] = spec["testbenches"]
        decks.append(compile_circuit({**circuit, "simulation_spec": spec}, bench, bench["corners"][0])["deck"])
    assert decks[0] == decks[1] == decks[2]


@FORMS
def test_an_earlier_version_keeps_its_record_and_gets_the_correction(converter):
    earlier, latest = (service.inspect_design(pinned(converter, version))
                       for version in (EARLIER[converter.model], list(versions(converter.model))[-1]))
    [notice] = corrections(earlier)
    assert notice["ref"] == "U4" and "twice the 0.80 A that follow from equation 5" in notice["message"]
    assert not corrections(latest)
    released, shown = (next(part for part in info["models"] if part["ref"] == "U4")["limitations"] for info in (earlier, latest))
    assert not any("Compensation, slope compensation and loss terms" in line for line in released)
    assert sum("0.8 A per clock period" in line for line in released) == sum("0.8 A per clock period" in line for line in shown) == 1


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@FORMS
@pytest.mark.parametrize("old", [True, False], ids=["earlier", "current"])
def test_correction_appears_once_in_live_archived_and_study_results(converter, old):
    version = EARLIER[converter.model] if old else list(versions(converter.model))[-1]
    circuit = pinned(converter, version)
    spec = circuit["simulation_spec"]
    spec["requirements"] = {"r": "Check output"}
    spec["testbenches"][0]["assertions"] = [{"id": "out", "requirement": "r", "probe": "output", "metric": "last", "minimum": 0}]
    spec["studies"] = [{"id": "s", "bench": "bench", "one_at_a_time": {}, "parameters": [{
        "id": "supply", "unit": "V", "nominal": converter.vin, "low": converter.vin - 1, "high": converter.vin + 1,
        "provenance": "assumption", "source": "Test supply", "targets": [{"kind": "source", "id": "supply"}],
    }]}]
    info = service.inspect_design(circuit)
    report = service.run(circuit, {})
    assert report["status"] == "simulated"
    assert len(corrections(report)) == len(corrections(info)) == int(old)
    assert not service.archived_diagnostics(report, circuit)
    archived = {**report, "diagnostics": []}
    assert len([item for item in service.archived_diagnostics(archived, circuit) if item["code"] == "LIMITATION_CORRECTION"]) == int(old)
    notes = [note for note in bench_problem(circuit, "s").limitations if "Correction to the range of the slope compensation" in note]
    assert len(notes) == int(old)
    if old:
        manifest = models._released(converter.model, versions(converter.model)[version]["digest"])
        original = manifest["limitations"]
        shown = next(model for model in info["models"] if model["ref"] == "U4")["limitations"]
        index = next(i for i, text in enumerate(original) if "Compensation, slope compensation and loss terms" in text)
        assert shown[index] == f"{_VALUES_NOTE} {_FIXED_LIMIT_NOTE}"
        assert shown[index] in report["limitations"]
        assert shown[:index] == original[:index] and shown[index + 1:] == original[index + 1:]


@pytest.mark.parametrize(("converter", "version", "digest"), [
    (REGULATOR, "3", "c9d8196bceaef8c47cb4c35598d5cfe799d695e56802d63ea6432cda07dceac9"),
    (switching(REGULATOR, 0.5), "1", "60e30148c654578127ac38b970910f3e53bf4ff85124364f0b5ebf5ca6daaeb3"),
], ids=["averaged-3", "switching-1"])
def test_an_older_result_that_names_no_models_is_still_recognised(converter, version, digest):
    circuit = pinned(converter, version)
    del circuit["simulation_spec"]["bindings"]["U4"]["digest"]
    result = {"settings": {"bench": "bench", "corner": "nominal"}, "compiled_sha256": digest}
    [notice] = service.archived_diagnostics(result, circuit)
    assert notice["code"] == "LIMITATION_CORRECTION" and f"version {version}:" in notice["message"]


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_the_limit_that_never_recovers_carries_less_than_equation_1():
    """The number in the limitation text. TI's equation 1: the valley limit and half of the ripple."""
    weakest = replace(REGULATOR, vin=4.5, top_ohm=46.4e3, capacitance=48e-6, parameters={"peak_limit": 1.6, "valley_limit": 1.0})
    allowed = 1.0 + ripple_current(4.5, weakest.output_v, weakest.inductance, 400e3) / 2
    held, lost = (solve(weakest, {"analysis": "op", "loads": [current(load)]})["output"][0] for load in (0.91, 0.93))
    assert allowed == pytest.approx(1.05, abs=0.005)
    assert held == pytest.approx(weakest.output_v, rel=0.01)
    assert lost < 0.99 * weakest.output_v
