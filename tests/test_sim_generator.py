import json
import math
import shutil
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest
from test_sim_gate import REVISION, approval, base_design

from tracecad.sim import qualification, service

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
RESISTANCE, CAPACITANCE, GENERATOR_OHM = 950.0, 1e-9, 50.0
TAU = (RESISTANCE + GENERATOR_OHM) * CAPACITANCE
needs_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
SINE = {"gen_wave": "sine", "gen_amplitude": 1.0, "gen_frequency_hz": 100e3, "gen_net": "IN"}


def low_pass(analysis="tran", **bench):
    """J1 feeds IN, R1 leads to OUT, C1 holds OUT, and J2 looks at it."""
    parts = {"J1": {"1": "IN", "2": "GND"}, "R1": {"1": "IN", "2": "OUT"}, "C1": {"1": "OUT", "2": "GND"},
             "J2": {"1": "OUT", "2": "GND"}}
    timing = {"tran": {"duration_s": 50e-6, "step_s": 1e-6}, "op": {},
              "ac": {"sweep": {"start": 1e4, "stop": 1e6, "points": 5}}}[analysis]
    return {
        "name": "low-pass",
        "components": [{"ref": ref, "value": {"R1": "950", "C1": "1nF"}.get(ref, ""), "x": index * 5, "y": 0, "pins": pins}
                       for index, (ref, pins) in enumerate(parts.items())],
        "simulation_spec": {
            "version": 1, "ground": "GND",
            "bindings": {"J1": {"model": "port", "pin_map": {"input": "1", "ground": "2"}},
                         "J2": {"model": "port", "pin_map": {"output": "1", "ground": "2"}},
                         "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
                         "C1": {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}}},
            "testbenches": [{"id": "free", "analysis": analysis, **timing,
                             "probes": [{"id": "in", "kind": "voltage", "net": "IN"},
                                        {"id": "out", "kind": "voltage", "net": "OUT"}], **bench}]}}


def refusal(design, settings):
    with pytest.raises(ValueError) as caught:
        service.solve(design, settings)
    return str(caught.value).partition(":")[0]


def waves(design, settings):
    wave = service.solve(design, settings).wave
    return np.array(wave["x"]), {trace["name"]: np.array(trace["values"]) for trace in wave["traces"]}


@needs_ngspice
def test_sine_through_low_pass_matches_closed_form():
    times, traces = waves(low_pass(), SINE)
    omega = 2 * math.pi * SINE["gen_frequency_hz"]
    turn = omega * TAU
    expected = (np.sin(omega * times) - turn * np.cos(omega * times) + turn * np.exp(-times / TAU)) / (1 + turn**2)
    assert np.max(np.abs(traces["out"] - expected)) < 0.01 / math.hypot(1, turn)


@needs_ngspice
def test_a_delayed_sine_waits_at_its_offset():
    times, traces = waves(low_pass(), {**SINE, "gen_offset": 0.5, "gen_delay_s": 20e-6, "gen_resistance_ohm": 1e-3})
    waiting = times < 20e-6
    assert traces["in"][waiting] == pytest.approx(np.full(waiting.sum(), 0.5), abs=1e-6)
    assert np.max(traces["in"]) == pytest.approx(1.5, rel=1e-3)


@needs_ngspice
def test_square_through_low_pass_matches_closed_form():
    settings = {"gen_wave": "square", "gen_low": 0.0, "gen_high": 3.3, "gen_frequency_hz": 100e3, "gen_net": "IN",
                "gen_rise_s": 1e-9, "gen_fall_s": 1e-9}
    times, traces = waves(low_pass(), settings)
    half = 5e-6
    level, expected = 0.0, np.empty_like(times)
    for number in range(10):
        inside = (times >= number * half) & (times <= (number + 1) * half)
        target = 3.3 if number % 2 == 0 else 0.0
        expected[inside] = target + (level - target) * np.exp(-(times[inside] - number * half) / TAU)
        level = target + (level - target) * math.exp(-half / TAU)
    assert np.max(np.abs(traces["out"] - expected)) < 0.01 * 3.3


@needs_ngspice
def test_sweep_uses_the_amplitude_at_every_frequency():
    frequencies, traces = waves(low_pass("ac"), {"gen_wave": "sine", "gen_amplitude": 2.0, "gen_net": "IN"})
    assert traces["out"] == pytest.approx(2 / np.hypot(1, 2 * math.pi * frequencies * TAU), rel=1e-6)


@needs_ngspice
def test_single_pulse_points_and_current():
    times, traces = waves(low_pass(), {"gen_wave": "pulse", "gen_high": 2.0, "gen_delay_s": 10e-6, "gen_width_s": 20e-6, "gen_net": "IN"})
    assert np.max(np.abs(traces["out"][times < 9e-6])) < 1e-6
    assert np.interp(29e-6, times, traces["out"]) == pytest.approx(2, rel=1e-3)
    assert abs(traces["out"][-1]) < 1e-3
    times, traces = waves(low_pass(), {"gen_wave": "points", "gen_points": "0,0;40e-6,4;50e-6,4", "gen_net": "IN"})
    assert np.interp(20e-6, times, traces["out"]) == pytest.approx(4 * (20e-6 - TAU) / 40e-6, rel=1e-2)
    loaded = low_pass(loads=[{"net": "OUT", "resistance_ohm": 100.0}])
    _, traces = waves(loaded, {"gen_wave": "dc", "gen_output": "current", "gen_level": 0.01, "gen_net": "IN"})
    assert traces["out"][-1] == pytest.approx(1.0, rel=1e-4)


@needs_ngspice
def test_report_names_the_generator_and_the_design_stays():
    design = low_pass()
    before = deepcopy(design)
    report = service.run(design, {**SINE, "gen_ref": "J1", "gen_pad": "1"})
    assert report["status"] == "simulated", report["limitations"]
    assert design == before
    assert report["settings"] == {"bench": "free", "corner": "nominal", **SINE, "gen_ref": "J1", "gen_pad": "1"}
    assert report["generator"] == {"text": "100 kHz sine, 1 V amplitude, 50 ohm into J1.1", "net": "IN", "ref": "J1", "pad": "1"}
    square = {"gen_wave": "square", "gen_low": 0.0, "gen_high": 3.3, "gen_frequency_hz": 1e7, "gen_net": "OUT"}
    assert service.run(low_pass(duration_s=1e-6, step_s=1e-8), square)["generator"]["text"] == "10 MHz square, 0 to 3.3 V, 50 ohm into OUT"


def driven(**source):
    return low_pass(sources=[{"id": "feed", "net": "IN", "kind": "dc", "value": 5.0, **source}])


def test_conflict_names_the_source_it_would_fight():
    with pytest.raises(ValueError, match=r"^GENERATOR_CONFLICT: .*feed"):
        service.solve(driven(), SINE)
    assert refusal(driven(resistance_ohm=10.0), SINE) == "GENERATOR_CONFLICT"


def test_refusals_are_diagnostics_of_an_unavailable_report():
    report = service.run(driven(), SINE)
    assert report["status"] == "unavailable"
    [conflict] = [item for item in report["diagnostics"] if item["code"] == "GENERATOR_CONFLICT"]
    assert conflict["source"] == "feed"
    [missing] = [item for item in service.run(low_pass(), {**SINE, "gen_net": "NOWHERE"})["diagnostics"]
                 if item["code"].startswith("GENERATOR")]
    assert missing["code"] == "GENERATOR_TARGET"
    assert "source" not in missing


@needs_ngspice
def test_a_chip_without_a_model_on_the_driven_net_is_named():
    design = low_pass()
    chip = {"ref": "U1", "value": "", "x": 9, "y": 9, "pins": {"7": "IN", "8": "GND"}}
    design["components"].append(chip)
    design["simulation_spec"]["bindings"]["U1"] = {"model": "port", "pin_map": {"io": "7", "ground": "8"}}

    def named(settings):
        report = service.run(design, settings)
        assert report["status"] == "simulated"
        return [item["ref"] for item in report["diagnostics"] if item["code"] == "GENERATOR_UNMODELED_DRIVER"]

    assert named(SINE) == ["U1"]
    assert named({**SINE, "gen_ref": "U1", "gen_pad": "7"}) == []
    assert named({**SINE, "gen_net": "OUT"}) == []


@needs_ngspice
def test_generator_replaces_only_the_named_source():
    replaced = service.solve(driven(), {**SINE, "gen_replaces": "feed"})
    assert max(replaced.wave["traces"][0]["values"]) < 1.01
    beside = service.solve(driven(resistance_ohm=1e6), SINE)
    assert max(beside.wave["traces"][0]["values"]) < 1.01
    current = {"gen_wave": "dc", "gen_output": "current", "gen_level": 0.01, "gen_net": "IN"}
    assert service.solve(driven(), current).wave["traces"][0]["values"][-1] == pytest.approx(5)


@needs_ngspice
def test_replacement_ignores_the_corner_values_of_the_source():
    design = driven()
    design["simulation_spec"]["testbenches"][0]["corners"] = [
        {"id": "high", "sources": {"feed": 9.0}, "source_resistance_ohm": {"feed": 1e6}}]
    solution = service.solve(design, {"gen_wave": "dc", "gen_level": 1.0, "gen_net": "IN", "gen_replaces": "feed"})
    assert solution.wave["traces"][0]["values"][-1] == pytest.approx(1.0)


@pytest.mark.parametrize("change", [
    {"gen_net": "NOWHERE"}, {"gen_net": "GND"}, {"gen_net": None}, {"gen_net": None, "gen_ref": "J1", "gen_pad": "9"},
    {"gen_net": None, "gen_ref": "J1"}, {"gen_ref": "J2", "gen_pad": "1"}, {"gen_return": "NOWHERE"}, {"gen_replaces": "nobody"},
])
def test_missing_targets_are_refused(change):
    settings = {key: value for key, value in (SINE | change).items() if value is not None}
    assert refusal(low_pass(), settings) == "GENERATOR_TARGET"


SQUARE = {"gen_wave": "square", "gen_high": 1.0, "gen_frequency_hz": 1e5, "gen_net": "IN"}
PULSE = {"gen_wave": "pulse", "gen_high": 1.0, "gen_width_s": 1e-6, "gen_net": "IN"}


@pytest.mark.parametrize("settings", [
    {"gen_net": "IN"}, {"gen_wave": "noise", "gen_net": "IN"}, {"gen_wave": "sine", "gen_net": "IN"},
    {**SINE, "gen_frequency_hz": 0.0}, {**SINE, "gen_amplitude": math.nan}, {**SINE, "gen_amplitude": "1"},
    {**SINE, "gen_amplitude": True}, {**SINE, "gen_frequency_hz": 1e12}, {**SINE, "gen_resistance_ohm": 0.0},
    {**SINE, "gen_output": "power"}, {**SINE, "gen_width_s": 1e-6},
    {**SINE, "gen_output": "current", "gen_resistance_ohm": 50.0},
    {**SQUARE, "gen_duty_pct": 100.0}, {**SQUARE, "gen_rise_s": 12e-6}, {**SQUARE, "gen_delay_s": -1e-6},
    {**PULSE, "gen_width_s": 0.0}, {**PULSE, "gen_period_s": 0.5e-6}, {**PULSE, "gen_delay_s": 1.0},
    {"gen_wave": "points", "gen_points": "0,0", "gen_net": "IN"},
    {"gen_wave": "points", "gen_points": "0,0;1e-6,1;1e-6,2", "gen_net": "IN"},
    {"gen_wave": "points", "gen_points": "0,0;x,1", "gen_net": "IN"},
    {"gen_wave": "points", "gen_points": ";".join(f"{n}e-9,0" for n in range(4097)), "gen_net": "IN"},
])
def test_impossible_shapes_are_refused(settings):
    assert refusal(low_pass(), settings) == "GENERATOR_SHAPE"


@pytest.mark.parametrize(("key", "value", "code"), [
    ("gen_wave", ["sine"], "SHAPE"), ("gen_output", ["voltage"], "SHAPE"), ("gen_amplitude", [1], "SHAPE"),
    ("gen_frequency_hz", 10**400, "SHAPE"), ("gen_points", 5, "SHAPE"), ("gen_net", ["IN"], "TARGET"), ("gen_ref", ["J1"], "TARGET"),
    ("gen_pad", 1, "TARGET"), ("gen_return", {"a": 1}, "TARGET"), ("gen_replaces", ["s"], "TARGET"), ("gen_net", None, "TARGET"),
])
def test_values_of_a_wrong_type_are_refused_by_name(key, value, code):
    report = service.run(low_pass(), {**SINE, key: value})
    assert report["status"] == "unavailable"
    assert f"GENERATOR_{code}" in {item["code"] for item in report["diagnostics"]}


SWEPT = {"id": "swept", "analysis": "dc", "sweep": {"source": "feed", "start": 1.0, "stop": 5.0, "points": 5}}


@pytest.mark.parametrize("settings", [{"gen_level": 9.0}, {"gen_level": 0.009, "gen_output": "current"}])
def test_a_generator_cannot_replace_the_source_that_a_bench_sweeps(settings):
    design = low_pass()
    [bench] = design["simulation_spec"]["testbenches"]
    for key in ("duration_s", "step_s"):
        del bench[key]
    bench |= {**SWEPT, "sources": [{"id": "feed", "net": "IN", "kind": "dc", "value": 0.0}]}
    assert refusal(design, {"gen_wave": "dc", "gen_net": "IN", "gen_replaces": "feed", **settings}) == "GENERATOR_TARGET"


@needs_ngspice
def test_a_generator_beside_a_sweep_keeps_its_level():
    design = low_pass()
    [bench] = design["simulation_spec"]["testbenches"]
    for key in ("duration_s", "step_s"):
        del bench[key]
    bench |= {**SWEPT, "sources": [{"id": "feed", "net": "IN", "kind": "dc", "value": 0.0}]}
    swept, traces = waves(design, {"gen_wave": "dc", "gen_level": 0.001, "gen_output": "current", "gen_net": "OUT"})
    assert traces["out"] == pytest.approx(swept + 0.001 * RESISTANCE, rel=1e-6)


@pytest.mark.parametrize(("settings", "levels"), [
    ({"gen_wave": "square", "gen_low": 0.05, "gen_high": 0.1, "gen_frequency_hz": 1e5}, "50 to 100 mA"),
    ({"gen_wave": "square", "gen_low": 0.0, "gen_high": 3.3, "gen_frequency_hz": 1e5}, "0 to 3.3 A"),
    ({"gen_wave": "square", "gen_low": -2.0, "gen_high": 0.02, "gen_frequency_hz": 1e5}, "-2 to 0.02 A"),
    ({"gen_wave": "points", "gen_points": "0,-0.1;1e-6,0.02"}, "-100 to 20 mA"),
])
def test_both_levels_are_told_in_one_unit(settings, levels):
    report = service.compile_report(low_pass(), {**settings, "gen_output": "current", "gen_net": "IN"})
    assert f", {levels}, " in report["generator"]["text"]


def test_wave_in_time_needs_a_transient():
    assert refusal(low_pass("op"), SINE) == "GENERATOR_SHAPE"
    assert refusal(low_pass("ac"), SQUARE) == "GENERATOR_SHAPE"


def test_unknown_settings_are_still_refused():
    for settings in ({"gen_colour": 1}, {**SINE, "gen_colour": 1}, {"deck": ".end"}):
        assert refusal(low_pass(), settings) == "SETTINGS"


def test_benches_say_what_a_generator_needs_to_know():
    [bench] = service.inspect_design(driven())["benches"]
    assert bench == {"id": "free", "purpose": "release", "corners": ["nominal"], "analysis": "tran", "duration_s": 50e-6,
                     "step_s": 1e-6,
                     "sources": [{"id": "feed", "net": "IN", "value": 5.0, "resistance_ohm": None}],
                     "elements": [{"id": "feed", "kind": "source", "net": "IN", "summary": "5 V dc"}],
                     "probes": [{"id": "in", "kind": "voltage", "net": "IN"},
                                {"id": "out", "kind": "voltage", "net": "OUT"}]}


def test_settings_without_generator_compile_to_the_same_digest():
    design = json.loads((EXAMPLES / "amplifier/design.json").read_text())
    report = service.compile_report(design, {"bench": "operating-point"})
    explicit = service.compile_report(design, {"bench": "operating-point", "corner": "nominal"})
    assert "generator" not in report
    assert set(report["settings"]) == {"bench", "corner"}
    assert report["compiled_sha256"] == explicit["compiled_sha256"]
    assert len(report["compiled_sha256"]) == 64


def test_a_generator_never_repeats_the_digest_of_the_declared_bench():
    """Not even one that repeats the source it replaces."""
    design = driven(resistance_ohm=50.0)
    same = {"gen_wave": "dc", "gen_level": 5.0, "gen_net": "IN", "gen_replaces": "feed"}
    declared, replaced = (service.compile_report(design, settings) for settings in ({}, same))
    assert replaced["status"] == declared["status"] == "compiled"
    assert replaced["compiled_sha256"] != declared["compiled_sha256"]


@needs_ngspice
def test_a_result_with_a_generator_never_qualifies(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    design, declared = base_design(), {"bench": "dc"}
    generated = {**declared, "gen_wave": "dc", "gen_level": 3.3, "gen_net": "VIN", "gen_replaces": "VS", "gen_resistance_ohm": 1e-3}
    honest, replaced = (service.run(design, settings) for settings in (declared, generated))
    policy = tmp_path / "approvals.json"
    monkeypatch.setenv(qualification.APPROVALS_ENV, str(policy))

    def judged(approved_run):
        policy.write_text(json.dumps([approval(design, compiled_sha256=[approved_run["compiled_sha256"]],
                                               solver_version=approved_run["version"])]))
        policy.chmod(0o600)
        return qualification.qualify(design, REVISION)

    report = judged(honest)
    assert report["passed"], report["blockers"]
    assert qualification.reasons(report, design, REVISION) == []
    # A legacy operator file cannot replace the automatic production run with a generator.
    automatic = judged(replaced)
    assert automatic["passed"]
    assert automatic["runs"][0]["compiled_sha256"] == honest["compiled_sha256"] != replaced["compiled_sha256"]
    assert not qualification.qualify_first_article(design, REVISION)["passed"]

    judged(honest)
    report["runs"][0] |= {"settings": replaced["settings"], "compiled_sha256": replaced["compiled_sha256"]}
    assert qualification.reasons(report, design, REVISION)
