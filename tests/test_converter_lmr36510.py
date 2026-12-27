"""The LMR36510A parameter set against the published figures of TI datasheet SNVSBD7B.

Values were read from the vector graphics of the figures (0.1 efficiency points, 0.1 mV) or from the
oscilloscope pictures (5 mV, 2 us). Tolerances cover the reading, one typical part against the
typical curves, and the assumed effective capacitance of the output capacitors. The compensation was
fitted to figures 8-17 and 8-19 and the switching losses to the efficiency above 0.3 A, so only the
other figures are independent evidence.
"""

import shutil
from dataclasses import replace
from hashlib import sha256

import numpy as np
import pytest
from converter_designs import (
    PROBES,
    RECOVERY,
    REGULATOR,
    Converter,
    current,
    design,
    mean,
    pulses,
    solve,
    switching,
    transient,
)

from tracecad.sim import models
from tracecad.sim.compiler import compile_circuit
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.devices import buck_lmr36510, versions

needs_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
LIMITS = pytest.mark.parametrize("limit", [{}, RECOVERY], ids=["fixed-limit", "recovering-limit"])
# Table 8-4: 22 uH with 99.65 milliohm and three or two 22 uF, 25 V capacitors at 3.3 V and 5 V.
OUTPUT_5V = replace(REGULATOR, vin=24.0)
OUTPUT_3V3 = replace(OUTPUT_5V, capacitance=48e-6, top_ohm=46.4e3)
OUTPUT_12V = replace(OUTPUT_5V, inductance=47e-6, winding_ohm=0.1, capacitance=23e-6, top_ohm=100e3, bottom_ohm=9.09e3)

# SHA-256 of UTF-8 decks emitted by v0.50.0 (7af56bc1cd500c8b259f25e3fe52c6c37d1875d9)
# with that release's converter_designs and compiler using the inputs below.
HISTORICAL_DECKS = {
    ("lmr36510a", False, 0.0): "39ba44013823e05c1a671d300394d343affaae1624a6de992e32f8c1f908a0e6",
    ("lmr36510a", False, 1.0): "2a83caa95521f07e23f11b2dbc9ce05d44ae90f719c26410bef5c870aea8e9af",
    ("lmr36510a", True, 0.0): "393d4525fe0c30fb0317d4c9ba3651543cab6cd450791ce7f610e59e6be947b9",
    ("lmr36510a", True, 1.0): "17e7d12d14a19f824f88ecb67f5808e17eacf53ef8a1b8629b1274cfdfe319b5",
    ("lmr36510a_switching", False, 0.0): "b93107d017a8606b8210c129bdcaa103c22a4578bf3fc3c330c743354f654b22",
    ("lmr36510a_switching", False, 1.0): "3686717f718dff575bd45f49a8794c558996285a97458cca50313d768c449268",
    ("lmr36510a_switching", True, 0.0): "104eb9d814e8dc295ca30ccec35f8b07bdc2e6dddb6835528eac1f78efce8f2f",
    ("lmr36510a_switching", True, 1.0): "d1869903f90dc3be6a6a795c7942615c022cac2933374379ee1ae7b0143a391a",
}


@pytest.mark.parametrize(("converter", "version"), [(REGULATOR, "3"), (switching(REGULATOR, 0.5), "1")],
                         ids=["averaged-v3", "switching-v1"])
@pytest.mark.parametrize("settled", [False, True], ids=["declared", "settled"])
@pytest.mark.parametrize("forced_pwm", [0.0, 1.0], ids=["auto", "forced-pwm"])
def test_released_converter_decks_match_v050(converter, version, settled, forced_pwm):
    converter = replace(converter, parameters=converter.parameters | {"forced_pwm": forced_pwm})
    circuit = design(converter, {"analysis": "tran", "duration_s": 1e-3, "step_s": 1e-6, "probes": PROBES,
                                 "loads": [current(0.5)], "sources": [converter.supply()],
                                 "initial_v": {"RAIL": converter.output_v}})
    circuit["simulation_spec"]["bindings"]["U4"]["digest"] = versions(converter.model)[version]["digest"]
    if settled:
        del circuit["simulation_spec"]["testbenches"][0]["initial_v"]
    spec = SimulationSpec.model_validate(circuit["simulation_spec"]).model_dump(exclude_none=True)
    [bench] = spec["testbenches"]
    deck = compile_circuit({**circuit, "simulation_spec": spec}, bench, bench["corners"][0])["deck"]
    assert sha256(deck.encode("utf-8")).hexdigest() == HISTORICAL_DECKS[converter.model, settled, forced_pwm]


def operating_point(converter: Converter, load_a: float) -> dict[str, float]:
    return {name: values[0] for name, values in solve(converter, {"analysis": "op", "loads": [current(load_a)]}).items()}


def test_every_parameter_is_a_cited_fact_or_a_labelled_assumption():
    manifests = [models.inspect(name) for name in ("lmr36510a", "lmr36510a_switching")]
    for manifest in manifests:
        facts, assumptions = (manifest["characterization"][key] for key in ("facts", "assumptions"))
        assert set(manifest["parameters"]) - {"initial_load"} == (set(facts) - set(buck_lmr36510.RATINGS)) | set(assumptions)
        assert not set(facts) & set(assumptions)
        assert all("SNVSBD7B" in fact["source"] for fact in facts.values())
        assert all(item["low"] <= item["nominal"] <= item["high"] for item in assumptions.values())
        for name, fact in facts.items():
            if name in manifest["parameters"]:
                assert manifest["parameters"][name] == fact["typ"]
    averaged, cycle_by_cycle = manifests
    assert averaged["characterization"] == cycle_by_cycle["characterization"]
    assert all(averaged[key] == cycle_by_cycle[key] for key in ("mpn", "footprint", "pin_map", "manufacturer"))
    assert averaged["effects"] == ["op", "tran", "ac"]
    assert cycle_by_cycle["effects"] == ["tran"]


# Figures 8-4, 8-6 and 8-8: input voltage, load and efficiency in percent.
@needs_ngspice
@pytest.mark.parametrize(("converter", "vin", "load", "efficiency", "tolerance"), [
    (OUTPUT_3V3, 12, 0.98, 89.6, 1.0), (OUTPUT_3V3, 24, 0.98, 86.9, 1.0), (OUTPUT_3V3, 48, 0.98, 80.6, 1.0),
    (OUTPUT_5V, 12, 0.98, 92.5, 1.0), (OUTPUT_5V, 24, 0.98, 90.5, 1.0), (OUTPUT_5V, 48, 0.98, 85.8, 1.0),
    (OUTPUT_12V, 24, 0.98, 95.8, 1.0), (OUTPUT_12V, 48, 0.98, 93.1, 1.0),
    (OUTPUT_3V3, 12, 0.01, 86.8, 4.0), (OUTPUT_5V, 24, 0.01, 81.3, 4.0),
])
def test_efficiency(converter, vin, load, efficiency, tolerance):
    point = operating_point(replace(converter, vin=vin), load)
    assert 100 * point["output"] * load / (vin * point["input"]) == pytest.approx(efficiency, abs=tolerance)


# Figure 8-7 at 24 V: output over its value at 0.3 A.
@needs_ngspice
@pytest.mark.parametrize(("load", "rise"), [(0.01, 0.0067), (0.1, 0.0033), (1.0, -0.0006)])
def test_load_regulation(load, rise):
    outputs = [operating_point(OUTPUT_5V, value)["output"] for value in (load, 0.3)]
    assert outputs[0] / outputs[1] - 1 == pytest.approx(rise, abs=0.0015)


# Figure 8-12, 3.3 V output with 100k and 43.2k.
@needs_ngspice
@pytest.mark.parametrize(("vin", "input_a"), [(12, 30.2e-6), (24, 28.0e-6), (48, 29.6e-6)])
def test_input_current_without_load(vin, input_a):
    converter = replace(OUTPUT_3V3, vin=vin, top_ohm=100e3, bottom_ohm=43.2e3)
    point = solve(converter, {"analysis": "op", "loads": [{"net": "RAIL", "resistance_ohm": 1e9}]})
    assert point["input"][0] == pytest.approx(input_a, rel=0.15)


# Figures 8-10 and 8-11: input voltage, load and output voltage in dropout.
@needs_ngspice
@pytest.mark.parametrize(("converter", "vin", "load", "output"), [
    (OUTPUT_5V, 4.51, 0.1, 4.439), (OUTPUT_5V, 4.51, 0.5, 4.289), (OUTPUT_5V, 4.51, 1.0, 4.095),
    (OUTPUT_12V, 11.44, 0.1, 11.323), (OUTPUT_12V, 11.44, 0.5, 11.192), (OUTPUT_12V, 11.44, 1.0, 11.020),
])
@LIMITS
def test_dropout(converter, vin, load, output, limit):
    assert operating_point(replace(converter, vin=vin, parameters=limit), load)["output"] == pytest.approx(output, rel=0.006)


# Figure 7-10: 151 kHz deep in dropout and 417 kHz with headroom, at 1 A.
@needs_ngspice
@pytest.mark.parametrize(("vin", "frequency"), [(4.5, 151e3), (9.0, 417e3)])
def test_switching_frequency(vin, frequency):
    converter = replace(switching(OUTPUT_5V, 1.0), vin=vin)
    period = converter.period
    wave = transient(converter, 900 * period, step=period / 40, record_from=700 * period, loads=[current(1.0)],
                     initial_v={"RAIL": min(converter.output_v, 0.93 * vin)})
    found = pulses(wave, 0.6 * vin)
    assert 1 / np.mean(np.diff(found[:, 0])) == pytest.approx(frequency, rel=0.08)


def load_transient(form: str, converter: Converter, light: float) -> tuple[float, float]:
    """Dip and overshoot in millivolts as the load steps to 1 A and back, at 24 V and 1 A/us."""
    period, settle = converter.period, 0.2e-3 if form == "averaged" else 0.8e-3
    release, edge = settle + 0.3e-3, (1 - light) * 1e-6
    load = {"net": "RAIL", "id": "load", "current": {"kind": "pwl", "value": light, "knee_v": 0.3, "points": [
        [0, light], [settle, light], [settle + edge, 1.0], [release, 1.0], [release + edge, light]]}}
    if form == "switching":
        converter = switching(converter, light)
    bench = {"initial_v": {"RAIL": converter.output_v}} if form == "switching" else {}
    wave = transient(converter, release + 0.35e-3, step=period / (40 if form == "switching" else 1), loads=[load], **bench)
    time, output = wave["x"], wave["output"]
    stepped, released = (time > settle) & (time < release), time > release
    held, rest = mean(wave, "output", release - 25e-6, release), mean(wave, "output", time[-1] - 25e-6, time[-1])
    return 1e3 * (held - output[stepped].min()), 1e3 * (output[released].max() - rest)


FORMS = pytest.mark.parametrize("form", ["averaged", "switching"])
FIGURE_LOADS = {
    "fig-8-16": (OUTPUT_3V3, 0.1, 99, 86),
    "fig-8-17-fitted": (OUTPUT_3V3, 0.5, 54, 57),
    "fig-8-18": (OUTPUT_5V, 0.1, 167, 167),
    "fig-8-19-fitted": (OUTPUT_5V, 0.5, 94, 97),
}


def figure_tolerance(value: float) -> float:
    return 0.12 * value + 5


# Figures 8-16 to 8-19: load before the step, dip and overshoot.
@needs_ngspice
@FORMS
@pytest.mark.parametrize(("converter", "light", "dip", "overshoot"), FIGURE_LOADS.values(), ids=FIGURE_LOADS.keys())
def test_load_transient(form, converter, light, dip, overshoot):
    assert load_transient(form, converter, light) == (pytest.approx(dip, abs=figure_tolerance(dip)),
                                                      pytest.approx(overshoot, abs=figure_tolerance(overshoot)))


@needs_ngspice
@FORMS
@pytest.mark.parametrize(("converter", "light", "dip", "overshoot"),
                         [row for name, row in FIGURE_LOADS.items() if name != "fig-8-18"],
                         ids=[name for name in FIGURE_LOADS if name != "fig-8-18"])
def test_load_transient_with_the_recovering_limit(form, converter, light, dip, overshoot):
    assert load_transient(form, replace(converter, parameters=RECOVERY), light) == (
        pytest.approx(dip, abs=figure_tolerance(dip)), pytest.approx(overshoot, abs=figure_tolerance(overshoot)))


@needs_ngspice
@FORMS
def test_the_recovering_limit_narrowly_misses_the_overshoot_of_figure_8_18(form):
    """TI: 167 mV each way, read in steps of 5 mV. The check asks for 141.96 mV or more. This miss is why the option is off by default."""
    converter, light, expected_dip, expected_overshoot = FIGURE_LOADS["fig-8-18"]
    allowed = figure_tolerance(expected_overshoot)
    dip, overshoot = load_transient(form, replace(converter, parameters=RECOVERY), light)
    assert dip == pytest.approx(expected_dip, abs=figure_tolerance(expected_dip))
    assert 141.75 < overshoot < expected_overshoot - allowed


@needs_ngspice
def test_start_up_takes_the_specified_soft_start():
    """Section 6.6: 3 to 6 ms, typically 4.5 ms. Figure 8-14 reaches 3.3 V about 4.2 ms after the output starts."""
    command = {"id": "command", "net": "START", "kind": "pwl", "value": 0, "points": [[0, 0], [1e-4, 0], [1.01e-4, 5]]}
    wave = transient(OUTPUT_3V3, 7e-3, step=5e-6, loads=[current(1.0)], sources=[OUTPUT_3V3.supply(), command])
    risen = np.maximum.accumulate(wave["output"])
    start, end = np.interp([0.02 * OUTPUT_3V3.output_v, 0.98 * OUTPUT_3V3.output_v], risen, wave["x"])
    assert end - start == pytest.approx(4.2e-3, rel=0.1)
    assert risen[-1] < 1.01 * OUTPUT_3V3.output_v
