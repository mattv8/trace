"""Pin drivers, pulsed loads, stored charge and solver settings, checked against closed forms."""

import math
from itertools import pairwise

import pytest
from pydantic import ValidationError

from tracecad.sim.contracts import Bench, SimulationSpec
from tracecad.sim.devices import DEVICES
from tracecad.sim.qualification import _exploratory_reasons
from tracecad.sim.service import DISPLAY_POINTS, run, solve


def _design(components: dict, bench: dict) -> dict:
    """A circuit of two-terminal passives: reference -> (model, value, first net, second net)."""
    parts = [{"ref": ref, "value": value, "pins": {"1": first, "2": second}}
             for ref, (_, value, first, second) in components.items()]
    bindings = {ref: {"model": kind, "pin_map": {"p": "1", "n": "2"}} for ref, (kind, *_) in components.items()}
    spec = {"version": 1, "ground": "GND", "bindings": bindings,
            "testbenches": [{"id": "b", "analysis": "tran", **bench}]}
    SimulationSpec.model_validate(spec)
    return {"name": "bench", "components": parts, "simulation_spec": spec}


def _solve(components: dict, bench: dict) -> tuple[list[float], dict[str, list[float]]]:
    report = run(_design(components, bench), {})
    assert report["status"] == "simulated", report["limitations"][0]
    return report["x"], {trace["name"]: trace["values"] for trace in report["traces"]}


def _at(times: list[float], values: list[float], moment: float) -> float:
    index = next(i for i, time in enumerate(times) if time >= moment)
    fraction = (moment - times[index - 1]) / (times[index] - times[index - 1])
    return values[index - 1] + fraction * (values[index] - values[index - 1])


VOLTAGE = {"id": "out", "kind": "voltage", "net": "OUT"}


def test_pad_follows_its_rail_and_holds_charge_when_released():
    pad = {"id": "gpio", "net": "OUT", "supply_net": "RAIL", "high_ohm": 1000.0, "low_ohm": 500.0, "edge_s": 1e-9,
           "states": [{"time_s": 0.0, "level": "0"}, {"time_s": 1e-3, "level": "1"}, {"time_s": 2e-3, "level": "Z"},
                      {"time_s": 3e-3, "level": "0"}]}
    times, traces = _solve(
        {"C1": ("capacitor", "1uF", "OUT", "GND"), "R1": ("resistor", "10k", "RAIL", "GND")},
        {"duration_s": 4e-3, "step_s": 5e-6, "pads": [pad], "probes": [VOLTAGE],
         "sources": [{"id": "rail", "net": "RAIL", "kind": "dc", "value": 2.5}]})
    charged = 2.5 * (1 - math.exp(-1))
    assert _at(times, traces["out"], 1e-3) == pytest.approx(0, abs=1e-3)
    assert _at(times, traces["out"], 2e-3) == pytest.approx(charged, rel=2e-3)
    assert _at(times, traces["out"], 3e-3) == pytest.approx(charged, rel=2e-3)
    assert _at(times, traces["out"], 4e-3) == pytest.approx(charged * math.exp(-2), rel=5e-3)


def test_pulsed_load_droops_its_supply_and_never_drives_it_negative():
    load = {"id": "mcu", "net": "OUT", "current": {
        "kind": "pulse", "value": 0.2, "low": 0.05, "delay_s": 1e-3, "rise_s": 1e-6, "fall_s": 1e-6,
        "width_s": 1e-3, "period_s": 3e-3, "knee_v": 1.0}}
    source = {"id": "supply", "net": "OUT", "kind": "pwl", "value": 3.0, "resistance_ohm": 2.0,
              "points": [[0.0, 3.0], [2.5e-3, 3.0], [2.6e-3, 0.0], [4e-3, 0.0]]}
    times, traces = _solve({"C1": ("capacitor", "1uF", "OUT", "GND")},
                           {"duration_s": 4e-3, "step_s": 5e-6, "loads": [load], "sources": [source],
                            "probes": [VOLTAGE]})
    assert _at(times, traces["out"], 0.9e-3) == pytest.approx(3.0 - 0.05 * 2, abs=1e-3)
    assert _at(times, traces["out"], 1.9e-3) == pytest.approx(3.0 - 0.2 * 2, abs=1e-3)
    assert min(traces["out"]) > -1e-3


def test_load_scale_corner_changes_only_the_named_load():
    loads = [{"id": "varied", "net": "OUT", "current": {"kind": "dc", "value": 0.1, "knee_v": 0.5}},
             {"id": "fixed", "net": "OUT", "resistance_ohm": 100.0}]
    bench = {"duration_s": 1e-3, "step_s": 1e-5, "loads": loads, "probes": [VOLTAGE],
             "corners": [{"id": "heavy", "load_scale": {"varied": 3.0}}],
             "sources": [{"id": "supply", "net": "OUT", "kind": "dc", "value": 5.0, "resistance_ohm": 1.0}]}
    _, traces = _solve({"R1": ("resistor", "100k", "OUT", "GND")}, bench)
    expected = (5.0 - 0.3) / (1 + 1 / 100 + 1 / 100_000)
    assert traces["out"][-1] == pytest.approx(expected, rel=1e-4)


def test_stored_charge_discharges_from_its_declared_voltage():
    times, traces = _solve({"C1": ("capacitor", "10uF", "OUT", "GND"), "R1": ("resistor", "1k", "OUT", "GND")},
                           {"duration_s": 2e-2, "step_s": 1e-5, "initial_v": {"OUT": 3.0}, "probes": [VOLTAGE],
                            "solver": {"method": "gear", "reltol": 1e-5}})
    assert traces["out"][0] == pytest.approx(3.0, abs=1e-3)
    assert _at(times, traces["out"], 1e-2) == pytest.approx(3.0 * math.exp(-1), rel=1e-3)


def test_recording_window_keeps_full_resolution_without_the_earlier_samples():
    bench = {"duration_s": 1e-2, "step_s": 1e-5, "probes": [VOLTAGE],
             "solver": {"record_from_s": 9e-3, "max_step_s": 1e-6},
             "sources": [{"id": "s", "net": "OUT", "kind": "sine", "value": 0.0, "amplitude": 1.0,
                          "frequency_hz": 5000.0}]}
    times, traces = _solve({"R1": ("resistor", "1k", "OUT", "GND")}, bench)
    assert 9e-3 <= times[0] <= 9e-3 + 1.01e-6
    assert max(later - earlier for earlier, later in pairwise(times)) <= 1.01e-6
    assert max(traces["out"]) == pytest.approx(1.0, rel=1e-3)


def test_solve_returns_every_sample_where_the_report_is_reduced():
    bench = {"duration_s": 1e-2, "step_s": 1e-6, "probes": [VOLTAGE],
             "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1.0}]}
    design = _design({"R1": ("resistor", "1k", "OUT", "GND")}, bench)
    solution = solve(design, {})
    assert len(solution.wave["x"]) >= 10_000
    report = run(design, {})
    assert len(report["x"]) == DISPLAY_POINTS
    assert report["waveform_sha256"] == solution.waveform_sha256
    assert report["compiled_sha256"] == solution.compiled_sha256


def test_check_without_a_start_is_unknown_when_the_beginning_was_not_recorded():
    bench = {"duration_s": 1e-2, "step_s": 1e-5, "probes": [VOLTAGE], "solver": {"record_from_s": 5e-3},
             "sources": [{"id": "s", "net": "OUT", "kind": "pwl", "value": 0.0,
                          "points": [[0.0, 0.0], [1e-3, 5.0], [1e-2, 5.0]]}],
             "assertions": [{"id": "whole", "requirement": "r", "probe": "out", "metric": "min", "minimum": 4.0},
                            {"id": "before", "requirement": "r", "probe": "out", "metric": "min", "minimum": 4.0,
                             "start": 1e-3},
                            {"id": "recorded", "requirement": "r", "probe": "out", "metric": "min", "minimum": 4.0,
                             "start": 6e-3}]}
    design = _design({"R1": ("resistor", "1k", "OUT", "GND")}, {"assertions": []} | bench | {"assertions": []})
    design["simulation_spec"]["requirements"] = {"r": "test"}
    design["simulation_spec"]["testbenches"][0]["assertions"] = bench["assertions"]
    assert [check["status"] for check in run(design, {})["checks"]] == ["unknown", "unknown", "pass"]


def test_a_single_recorded_sample_is_not_a_transient():
    bench = {"duration_s": 1e-3, "step_s": 1e-4, "probes": [VOLTAGE], "solver": {"record_from_s": 9.999999e-4},
             "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1.0}]}
    assert run(_design({"R1": ("resistor", "1k", "OUT", "GND")}, bench), {})["status"] == "unavailable"


@pytest.mark.parametrize("variation", [
    {"bias": [[0.0, 1.0], [5.0, 0.01]]}, {"temperature": [[-40.0, 0.9], [85.0, 0.8]]}, {"esl_h": 1e-9}])
def test_every_capacitor_variation_changes_the_solved_circuit(variation):
    bench = {"duration_s": 1e-3, "step_s": 1e-5, "probes": [VOLTAGE],
             "corners": [{"id": "varied", "temperature_c": 60.0, "variations": {"C1": variation}},
                         {"id": "nominal", "temperature_c": 60.0}],
             "sources": [{"id": "s", "net": "OUT", "kind": "pwl", "value": 0.0, "resistance_ohm": 10.0,
                          "points": [[0.0, 0.0], [1e-6, 1.0], [1.0, 1.0]]}]}
    design = _design({"C1": ("capacitor", "1uF", "OUT", "GND"), "R1": ("resistor", "1k", "OUT", "GND")}, bench)
    varied, nominal = (solve(design, {"corner": corner}) for corner in ("varied", "nominal"))
    assert varied.compiled["deck"] != nominal.compiled["deck"]
    assert varied.waveform_sha256 != nominal.waveform_sha256


def test_a_pad_alone_connects_its_net():
    pad = {"id": "gpio", "net": "OUT", "supply_net": "RAIL", "high_ohm": 100.0, "low_ohm": 100.0, "edge_s": 1e-9,
           "states": [{"time_s": 0.0, "level": "1"}]}
    design = _design({"R1": ("resistor", "10k", "RAIL", "GND")},
                     {"duration_s": 1e-3, "step_s": 1e-5, "pads": [pad], "probes": [VOLTAGE],
                      "sources": [{"id": "rail", "net": "RAIL", "kind": "dc", "value": 2.5}]})
    design["components"].append({"ref": "J1", "value": "port", "pins": {"1": "OUT"}})
    design["simulation_spec"]["bindings"]["J1"] = {"model": "port", "pin_map": {"p": "1"}}
    assert solve(design, {}).wave["traces"][0]["values"][-1] == pytest.approx(2.5, rel=1e-6)


def test_a_load_scaled_to_zero_does_not_hide_a_floating_net():
    bench = {"duration_s": 1e-3, "step_s": 1e-5, "probes": [VOLTAGE],
             "loads": [{"id": "only", "net": "OUT", "resistance_ohm": 100.0}],
             "corners": [{"id": "off", "load_scale": {"only": 0.0}}],
             "sources": [{"id": "rail", "net": "RAIL", "kind": "dc", "value": 2.5}]}
    design = _design({"R1": ("resistor", "10k", "RAIL", "GND")}, bench)
    design["components"].append({"ref": "J1", "value": "port", "pins": {"1": "OUT"}})
    design["simulation_spec"]["bindings"]["J1"] = {"model": "port", "pin_map": {"p": "1"}}
    assert run(design, {})["diagnostics"][-1]["code"] == "FLOATING"


@pytest.mark.parametrize("at, code", [({"ref": "R1", "pad": "2"}, "UNKNOWN_PAD"), ({"ref": "R9", "pad": "1"}, "UNKNOWN_PAD")])
def test_probe_at_a_pad_must_name_that_net(at, code):
    bench = {"duration_s": 1e-3, "step_s": 1e-5, "probes": [{**VOLTAGE, "at": at}],
             "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1.0}]}
    report = run(_design({"R1": ("resistor", "1k", "OUT", "GND")}, bench), {})
    assert report["status"] == "unavailable"
    assert report["diagnostics"][-1]["code"] == code


def test_probe_at_a_pad_without_interconnect_reads_the_net():
    bench = {"duration_s": 1e-3, "step_s": 1e-5, "probes": [{**VOLTAGE, "at": {"ref": "R1", "pad": "1"}}],
             "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": 1.0}]}
    _, traces = _solve({"R1": ("resistor", "1k", "OUT", "GND")}, bench)
    assert traces["out"][-1] == pytest.approx(1.0)


def test_unset_options_leave_saved_benches_unchanged():
    bench = Bench(id="b", analysis="tran", duration_s=1.0, step_s=0.1, loads=[{"net": "A", "resistance_ohm": 1.0}])
    dumped = bench.model_dump(exclude_none=True)
    assert set(dumped) == {"id", "analysis", "sources", "loads", "probes", "duration_s", "step_s", "corners",
                           "assertions"}
    assert dumped["loads"] == [{"net": "A", "resistance_ohm": 1.0}]


@pytest.mark.parametrize("change, message", [
    ({"analysis": "op", "initial_v": {"A": 1.0}}, "require a transient"),
    ({"analysis": "ac", "solver": {"method": "gear"}}, "steps, .* require a transient"),
    ({"analysis": "op", "solver": {"max_step_s": 0.01}}, "steps, .* require a transient"),
    ({"analysis": "dc", "solver": {"record_from_s": 0.0}}, "steps, .* require a transient"),
    ({"analysis": "digital", "solver": {"reltol": 1e-5}}, "digital bench has no solver settings"),
    ({"solver": {"max_step_s": 0.2}}, "largest solver step"),
    ({"solver": {"record_from_s": 1.0}}, "before the end"),
    ({"solver": {"max_step_s": 1e-6}}, "sample budget"),
    ({"solver": {"max_step_s": 1e-12, "record_from_s": 0.99999999}}, "solver step budget"),
    ({"corners": [{"id": "c", "load_scale": {"missing": 2.0}}]}, "unknown corner load"),
    ({"loads": [{"id": "c1", "net": "A", "capacitance_f": 1e-6}],
      "corners": [{"id": "c", "load_scale": {"c1": 2.0}}]}, "nothing to scale"),
    ({"analysis": "op", "loads": [{"net": "A", "current": {
        "kind": "pwl", "value": 0.0, "knee_v": 1.0, "points": [[0.0, 0.0], [1.0, 1.0]]}}]}, "require a transient"),
    ({"initial_v": {"A": 3.0}, "sources": [{"id": "s", "net": "A", "kind": "dc", "value": 5.0}]}, "ideal source"),
    ({"pads": [{"id": "p", "net": "A", "supply_net": "B", "high_ohm": 1.0, "low_ohm": 1.0, "edge_s": 1e-30,
                "states": [{"time_s": 0.0, "level": "1"}]}]}, "edge_s"),
    ({"pads": [{"id": "p", "net": "A", "supply_net": "B", "high_ohm": 1.0, "low_ohm": 1.0, "edge_s": 1e-9,
                "states": [{"time_s": 0.1, "level": "1"}]}]}, "state at time zero"),
])
def test_invalid_transient_settings_are_refused(change, message):
    with pytest.raises(ValidationError, match=message):
        Bench.model_validate({"id": "b", "analysis": "tran", "duration_s": 1.0, "step_s": 0.1, **change})


def test_ground_cannot_store_charge():
    spec = {"version": 1, "ground": "GND", "testbenches": [
        {"id": "b", "analysis": "tran", "duration_s": 1.0, "step_s": 0.1, "initial_v": {"GND": 3.0}}]}
    with pytest.raises(ValidationError, match="ground"):
        SimulationSpec.model_validate(spec)


def test_exploratory_bench_inputs_cannot_qualify_a_board():
    pad = {"id": "p", "net": "A", "supply_net": "B", "high_ohm": 1.0, "low_ohm": 1.0, "edge_s": 1e-9,
           "states": [{"time_s": 0.0, "level": "1"}]}
    spec = SimulationSpec.model_validate({"version": 1, "ground": "GND", "testbenches": [
        {"id": "cropped", "analysis": "tran", "duration_s": 1.0, "step_s": 0.1, "solver": {"record_from_s": 0.5}},
        {"id": "driven", "analysis": "tran", "duration_s": 1.0, "step_s": 0.1, "pads": [pad]},
        {"id": "plain", "analysis": "tran", "duration_s": 1.0, "step_s": 0.1}]})
    assert _exploratory_reasons(spec) == ["bench cropped does not record its whole transient",
                                          "bench driven drives pins with an exploratory pad model"]


def test_a_net_behind_a_lead_inductance_starts_at_its_own_voltage():
    """An inductance keeps its current for a moment and not the voltage behind it, so this source is no ideal one."""
    volts, henry, farad = 12.0, 1e-6, 10e-6
    bench = {"duration_s": 1e-6, "step_s": 1e-9, "initial_v": {"OUT": 0.0}, "solver": {"reltol": 1e-6},
             "sources": [{"id": "s", "net": "OUT", "kind": "dc", "value": volts, "inductance_h": henry}],
             "probes": [VOLTAGE, {"id": "i", "kind": "current", "source": "s"}]}
    wave = solve(_design({"C1": ("capacitor", "10uF", "OUT", "GND")}, bench), {}).wave
    rate = 1 / math.sqrt(henry * farad)
    (out, current) = (trace["values"] for trace in wave["traces"])
    for time, now, amps in zip(wave["x"], out, current, strict=True):
        assert now == pytest.approx(volts * (1 - math.cos(rate * time)), abs=1e-4)
        assert -amps == pytest.approx(volts / (rate * henry) * math.sin(rate * time), abs=1e-3)


def test_a_device_learns_which_nodes_start_at_a_declared_voltage(monkeypatch):
    """A device may not guess whether the voltage at its output is declared."""
    corners = []
    monkeypatch.setattr(DEVICES["fuse0466"], "context", staticmethod(lambda part, parts, corner: corners.append(corner) or {}),
                        raising=False)
    parts = {"R1": ("IN", "OUT"), "F1": ("OUT", "FED"), "C1": ("FED", "GND")}
    kinds = {"R1": "resistor", "F1": "fuse0466", "C1": "capacitor"}
    fuse = {"mpn": "0466.750NR", "footprint": "Fuse:Fuse_1206_3216Metric"}
    spec = {"version": 1, "ground": "GND",
            "bindings": {ref: {"model": kind, "pin_map": {"p": "1", "n": "2"}} for ref, kind in kinds.items()}}
    bench = {"id": "b", "analysis": "tran", "duration_s": 1e-6, "step_s": 1e-8, "probes": [VOLTAGE],
             "sources": [{"id": "s", "net": "IN", "kind": "dc", "value": 5.0}]}
    components = [{"ref": ref, "value": {"R1": "1k", "F1": "0.75A", "C1": "1uF"}[ref], "pins": {"1": first, "2": second},
                   **(fuse if ref == "F1" else {})} for ref, (first, second) in parts.items()]
    for start in ({"initial_v": {"FED": 1.0}}, {}):
        solve({"components": components, "simulation_spec": {**spec, "testbenches": [bench | start]}}, {})
    declared, settled = corners
    # Nets are numbered by name: FED 1, IN 2, OUT 3. The fuse joins OUT to the declared net, the resistor does not join IN.
    assert declared["held_nodes"] == {"1", "3"}
    assert declared["starts_cold"]
    assert not {"held_nodes", "starts_cold"} & set(settled)


THERMAL_V = 1.380649e-23 * 300.15 / 1.602176634e-19  # at 27 degC, the default temperature
SATURATION_A, JUNCTION_S, SERIES_OHM = 1e-14, 1e-12, 1000.0  # ngspice puts 1 pS across every junction


def _source_and_gain(junction_v: float) -> tuple[float, float]:
    """The source voltage that puts a diode behind a resistor at this voltage, and the small-signal gain there."""
    exponential = SATURATION_A * math.exp(junction_v / THERMAL_V)
    current = exponential - SATURATION_A + JUNCTION_S * junction_v
    return junction_v + SERIES_OHM * current, 1 / (1 + SERIES_OHM * (exponential / THERMAL_V + JUNCTION_S))


def _diode_error(analysis: str, junction_v: float, reltol: float) -> float:
    """Relative error of the diode's share of a DC sweep, or of its small-signal gain."""
    source_v, gain = _source_and_gain(junction_v)
    source = {"id": "s", "net": "IN", "kind": "dc", "value": source_v}
    bench = {"ac": {"sources": [source | {"ac": 1.0}], "sweep": {"start": 10.0, "stop": 1000.0, "points": 3}},
             "dc": {"sources": [source], "sweep": {"source": "s", "start": 0.5, "stop": source_v, "points": 5}}}[analysis]
    design = {"components": [{"ref": "R1", "value": "1k", "pins": {"1": "IN", "2": "OUT"}},
                             {"ref": "D1", "value": "diode", "pins": {"1": "OUT", "2": "GND"}}],
              "simulation_spec": {"version": 1, "ground": "GND", "bindings": {
                  "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
                  "D1": {"model": "diode", "pin_map": {"a": "1", "k": "2"}, "parameters": {"is": SATURATION_A, "n": 1.0}}},
                  "testbenches": [{"id": "b", "analysis": analysis, "probes": [VOLTAGE], "solver": {"reltol": reltol}, **bench}]}}
    result = solve(design, {}).wave["traces"][0]["values"][-1]
    return abs(result / (gain if analysis == "ac" else junction_v) - 1)


@pytest.mark.parametrize("analysis", ["ac", "dc"])
def test_the_point_of_a_nonlinear_part_is_as_exact_as_the_tolerance(analysis):
    points = (0.55, 0.6, 0.65, 0.7)
    coarse, fine = (max(_diode_error(analysis, point, reltol) for point in points) for reltol in (1e-2, 1e-6))
    assert fine < 1e-5
    assert coarse > 50 * fine
