import json
import math
import runpy
import shutil
import tracemalloc
from pathlib import Path

import numpy as np
import pytest
from recorded import plot, record, repeated

from tracecad.sim import record as records
from tracecad.sim import service
from tracecad.sim.backends import recording
from tracecad.sim.placement import place
from tracecad.sim.record import moments, traces

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
MICROAMPERE = 1e-6


def example(name):
    return json.loads((EXAMPLES / name).read_text())


def circuit(parts, bench, **bindings):
    """`parts` are ref: (model, value, {terminal: net}); pads count from 1 in the order of the terminals."""
    components, bound = [], {}
    for index, (ref, (model, value, terminals)) in enumerate(parts.items()):
        pads = {terminal: str(number) for number, terminal in enumerate(terminals, 1)}
        components.append({"ref": ref, "value": value, "x": index * 5, "y": 0, "pins": {pads[key]: net for key, net in terminals.items()}})
        bound[ref] = {"model": model, "pin_map": pads, **({"parameters": bindings[ref]} if ref in bindings else {})}
    nets = sorted({net for _, _, terminals in parts.values() for net in terminals.values()} - {"GND"})
    bench = {"id": "b", "probes": [{"id": net, "kind": "voltage", "net": net} for net in nets], **bench}
    return {"name": "c", "components": components, "simulation_spec": {"version": 1, "ground": "GND", "bindings": bound, "testbenches": [bench]}}


def port(net):
    return ("port", "", {"p": net, "g": "GND"})


def assert_balanced(design, found):
    """Kirchhoff's law from the outside: the pads of a net feed nothing into it together."""
    nets = {}
    for part in design["components"]:
        for pad, net in part["pins"].items():
            if net:
                nets.setdefault(net, []).append((part["ref"], pad))
    for net, pins in nets.items():
        if net in found.missing:
            assert found.missing[net].strip()
            assert not found.pads.keys() & set(pins)
            continue
        currents = [found.pads[pin] for pin in pins]
        largest = max(np.max(np.abs(current)) for current in currents)
        assert np.max(np.abs(sum(currents))) <= MICROAMPERE + 1e-6 * largest, net


def assert_reproduced(design, settings, found):
    solution = service.solve(design, settings)
    assert found.waveform_sha256 == solution.waveform_sha256
    assert found.x.tolist() == solution.wave["x"]
    return solution


BENCHES = [
    (path, bench["id"])
    for path in ("studies/undervoltage-cutoff.json", "studies/hold-up.json", "studies/input-filter.json", "converters/step-down-1v8.json",
                 "converters/lmr36510a-5v.json", "amplifier/design.json", "interconnect/plane-feed/design.json",
                 "interconnect/routed-return/design.json", "coupling/oscillator.json", "coupling/pump.json",
                 "power-transients/hot-plug-input.json", "power-transients/fuse-coordination.json",
                 "power-transients/coin-cell-beacon.json", "power-mux/dual-adapter.json", "power-mux/backup-supply.json",
                 "power-mux/usb-battery.json", "converters/step-down-1v8-switching.json")
    for bench in example(path)["simulation_spec"]["testbenches"] if bench["id"] != "load-step" or "switching" not in path
]


@pytest.mark.parametrize(("path", "bench"), BENCHES)
def test_examples_keep_their_wave_and_balance_every_net(path, bench):
    design, settings = example(path), {"bench": bench}
    found = record(design, settings)
    assert_reproduced(design, settings, found)
    assert_balanced(design, found)
    assert found.missing == {}
    assert max(np.max(np.abs(current)) for current in found.pads.values()) > 1e-12


@pytest.fixture(scope="module")
def garage():
    return runpy.run_path(str(EXAMPLES / "garage-controller/simulation/loader.py"))["load_design"]()


@pytest.mark.parametrize("bench", ["door-command", "input-inrush"])
def test_garage_board_keeps_its_wave_and_balances_every_net(garage, bench):
    settings = {"bench": bench}
    found = record(garage, settings)
    assert_reproduced(garage, settings, found)
    assert_balanced(garage, found)
    assert found.missing == {}
    assert max(np.max(np.abs(current)) for current in found.pads.values()) > 1e-12


def test_plane_feed_currents_match_the_independent_prototype():
    found = record(example("interconnect/plane-feed/design.json"), {"bench": "load-step"})
    out_of_copper = {ref: -found.pads[ref, "1"] for ref in ("J2", "C1")}
    assert np.max(found.pads["J1", "1"]) == pytest.approx(1.0653, abs=5e-5)
    assert np.max(out_of_copper["J2"]) == pytest.approx(1.1007, abs=5e-5)
    assert (np.min(out_of_copper["C1"]), np.max(out_of_copper["C1"])) == pytest.approx((-0.771, 0.740), abs=5e-4)
    assert set(found.pad_volts) == {("J1", "1"), ("J2", "1"), ("C1", "1")}
    assert np.max(np.abs(found.pad_volts["J1", "1"] - found.nets["V5"])) == 0


STEP = {"analysis": "tran", "duration_s": 20e-6, "step_s": 50e-9}


def test_current_signs_against_ohms_law():
    design = circuit({"J1": port("IN"), "R1": ("resistor", "100", {"p": "IN", "n": "OUT"}), "R2": ("resistor", "400", {"p": "OUT", "n": "GND"})},
                     {"analysis": "op", "sources": [{"id": "s", "net": "IN", "kind": "dc", "value": 5.0}]})
    found = record(design, {})
    ampere = {pin: float(value[0]) for pin, value in found.pads.items()}
    assert ampere == pytest.approx({("J1", "1"): 0.01, ("J1", "2"): -0.01, ("R1", "1"): -0.01, ("R1", "2"): 0.01,
                                    ("R2", "1"): -0.01, ("R2", "2"): 0.01})
    assert (found.analysis, found.axis, found.x.tolist()) == ("op", "V", [0.0])
    assert found.connections["source:s"][0] == pytest.approx(0.01)


@pytest.mark.parametrize(("model", "terminals", "expected"), [
    ("npn", {"c": "A", "b": "B", "e": "GND"}, {"c": -1, "b": -1, "e": 1}),
    ("pnp", {"c": "GND", "b": "B", "e": "A"}, {"c": 1, "b": 1, "e": -1}),
    ("nmos", {"d": "A", "g": "B", "s": "GND"}, {"d": -1, "g": 0, "s": 1}),
    ("pmos", {"d": "GND", "g": "B", "s": "A"}, {"d": 1, "g": 0, "s": -1}),
])
def test_transistor_terminals_against_measured_resistors(model, terminals, expected):
    """Resistors in series with collector and base state the true currents."""
    base = {"npn": 5.0, "nmos": 5.0, "pnp": 0.0, "pmos": 0.0}[model]
    design = circuit({"J1": port("VA"), "J2": port("VB"), "RA": ("resistor", "1k", {"p": "VA", "n": "A"}),
                      "RB": ("resistor", "10k", {"p": "VB", "n": "B"}), "X1": (model, "", terminals)},
                     {**STEP, "sources": [{"id": "a", "net": "VA", "kind": "dc", "value": 5.0},
                                          {"id": "b", "net": "VB", "kind": "sine", "value": base, "amplitude": 0.5, "frequency_hz": 1e5}]},
                     X1={"vto": 1.0 if model == "nmos" else -1.0, "kp": 0.001} if "mos" in model else {"is": 1e-14, "bf": 100.0})
    found = record(design, {})
    assert found.missing == {}
    assert_balanced(design, found)
    pads = {terminal: found.pads["X1", str(number)] for number, terminal in enumerate(terminals, 1)}
    through = (found.nets["VA"] - found.nets["A"]) / 1e3, (found.nets["VB"] - found.nets["B"]) / 1e4
    side = {"A": through[0], "B": through[1], "GND": -through[0] - through[1]}
    for terminal, net in terminals.items():
        assert pads[terminal] == pytest.approx(-side[net], abs=1e-7)
        assert expected[terminal] * pads[terminal][-1] >= -1e-12


def test_ideal_blocks_switch_and_biased_parts():
    design = circuit({
        "J1": port("VCC"), "J2": port("CTRL"),
        "U1": ("regulator", "", {"in": "VCC", "gnd": "GND", "out": "V3"}), "R1": ("resistor", "33", {"p": "V3", "n": "GND"}),
        "S1": ("switch", "", {"p": "V3", "n": "SW", "cp": "CTRL", "cn": "GND"}), "L1": ("inductor", "10uH", {"p": "SW", "n": "OUT"}),
        "C1": ("capacitor", "1uF", {"p": "OUT", "n": "GND"}), "D1": ("diode", "", {"a": "OUT", "k": "GND"})},
        {**STEP, "sources": [{"id": "v", "net": "VCC", "kind": "dc", "value": 5.0},
                             {"id": "c", "net": "CTRL", "kind": "pulse", "value": 5.0, "low": 0.0, "width_s": 5e-6, "period_s": 10e-6,
                              "rise_s": 1e-7, "fall_s": 1e-7}],
         "loads": [{"net": "OUT", "current": {"kind": "dc", "value": 0.01, "knee_v": 0.5}}],
         "corners": [{"id": "n", "variations": {"C1": {"bias": [[0, 1], [10, 0.5]], "esr_ohm": 0.01, "esl_h": 1e-9},
                                                "L1": {"bias": [[0, 1], [5, 0.5]], "esr_ohm": 0.05}}}]})
    found = record(design, {})
    assert found.missing == {}
    assert_balanced(design, found)
    assert np.max(np.abs(found.pads["L1", "1"] + found.pads["L1", "2"])) < MICROAMPERE
    assert found.pads["C1", "1"] == pytest.approx(-found.pads["C1", "2"], abs=1e-5)


def test_gate_outputs_and_a_driver_balance():
    design = circuit({"J1": port("VCC"), "U1": ("digital", "", {"a": "IN", "out": "OUT", "vp": "VCC", "vn": "GND"}),
                      "U2": port("IN"), "R1": ("resistor", "1k", {"p": "OUT", "n": "GND"})},
                     {**STEP, "sources": [{"id": "v", "net": "VCC", "kind": "dc", "value": 3.3, "resistance_ohm": 0.1}],
                      "digital": {"gates": [{"ref": "U1", "kind": "not", "delay_s": 1e-7, "vil": 0.8, "vih": 2.0, "resistance_ohm": 50.0}]},
                      "pads": [{"id": "pin", "net": "IN", "supply_net": "VCC", "high_ohm": 30.0, "low_ohm": 20.0, "edge_s": 1e-8,
                                "states": [{"time_s": 0, "level": "0"}, {"time_s": 5e-6, "level": "1"}]}],
                      "loads": [{"net": "IN", "capacitance_f": 1e-9}]})
    found = record(design, {})
    assert found.missing == {}
    assert_balanced(design, found)
    into_net, into_supply = found.connections["driver:pin"], found.connections["driver:pin:supply"]
    peak = np.argmax(into_net)
    assert into_net[peak] == pytest.approx((found.nets["VCC"][peak] - found.nets["IN"][peak]) / 30, rel=0.02)
    assert into_supply[peak] == pytest.approx(-into_net[peak], rel=0.02)


def test_a_sweep_and_a_common_ground_far_from_zero():
    design = circuit({"J1": port("IN"), "R1": ("resistor", "1k", {"p": "IN", "n": "A"}), "D1": ("diode", "", {"a": "A", "k": "GND"})},
                     {"analysis": "dc", "sources": [{"id": "s", "net": "IN", "kind": "dc", "value": 0.0}],
                      "sweep": {"source": "s", "start": -1.0, "stop": 5.0, "points": 61}})
    found = record(design, {})
    assert (found.axis, len(found.x)) == ("V", 61)
    assert_balanced(design, found)
    assert -found.pads["D1", "1"] == pytest.approx((found.nets["IN"] - found.nets["A"]) / 1e3, abs=1e-9)


def test_small_signals_stay_complex():
    design = circuit({"J1": port("IN"), "R1": ("resistor", "1k", {"p": "IN", "n": "OUT"}), "C1": ("capacitor", "1nF", {"p": "OUT", "n": "GND"})},
                     {"analysis": "ac", "sources": [{"id": "s", "net": "IN", "kind": "dc", "value": 0.0, "ac": 2.0}],
                      "sweep": {"start": 1e4, "stop": 1e6, "points": 5}})
    found = record(design, {})
    impedance = 1e3 + 1 / (2j * math.pi * found.x * 1e-9)
    assert found.axis == "Hz"
    assert np.iscomplexobj(found.pads["C1", "2"])
    assert np.max(np.abs(found.pads["C1", "2"] * impedance / 2 - 1)) < 1e-9
    assert np.max(np.abs(found.nets["OUT"] / (2 - 2e3 / impedance) - 1)) < 1e-9


def test_small_signals_of_transistors_follow_from_kirchhoff():
    design = circuit({"J1": port("VCC"), "J2": port("IN"), "RC": ("resistor", "1k", {"p": "VCC", "n": "C"}),
                      "RB": ("resistor", "10k", {"p": "IN", "n": "B"}), "RE": ("resistor", "100", {"p": "E", "n": "GND"}),
                      "Q1": ("npn", "", {"c": "C", "b": "B", "e": "E"})},
                     {"analysis": "ac", "sources": [{"id": "v", "net": "VCC", "kind": "dc", "value": 5.0},
                                                    {"id": "s", "net": "IN", "kind": "dc", "value": 1.0, "ac": 1.0}],
                      "sweep": {"start": 1e3, "stop": 1e4, "points": 3}})
    found = record(design, {})
    assert found.missing == {}
    assert_balanced(design, found)
    assert np.max(np.abs(found.pads["Q1", "3"] - found.nets["E"] / 100)) < 1e-12


def test_currents_that_nothing_determines_are_missing_with_a_reason():
    design = circuit({"J1": port("IN"), "D1": ("diode", "", {"a": "A", "k": "GND"}), "D2": ("diode", "", {"a": "A", "k": "GND"}),
                      "R1": ("resistor", "1k", {"p": "IN", "n": "A"})},
                     {"analysis": "ac", "sources": [{"id": "s", "net": "IN", "kind": "dc", "value": 3.0, "ac": 1.0}],
                      "sweep": {"start": 1e3, "stop": 1e4, "points": 3}})
    found = record(design, {})
    assert set(found.missing) == {"A", "GND"}
    assert "D1" in found.missing["A"]
    assert "D2" in found.missing["A"]
    assert_balanced(design, found)


def rewritten(path, change):
    """The plot with its header and its table of numbers changed."""
    header, _, data = path.read_bytes().partition(b"Binary:\n")
    header, data = change(header, data)
    path.write_bytes(header + b"Binary:\n" + data)
    return path


ROW = 8  # Bytes of a number.


@pytest.mark.parametrize(("change", "reason"), [
    (lambda header, data: (header, data[:-ROW]), "incomplete"),
    (lambda header, data: (header, data + b"4020"), "incomplete"),
    (lambda header, data: (header.replace(b"No. Points: ", b"No. Points: 0 #"), data), "incomplete"),
    (lambda header, data: (header.replace(b"No. Variables: ", b"No. Variables: 1"), data), "incomplete"),
    (lambda header, data: (header.replace(b"Flags: real", b"Flags: other"), data), "incomplete"),
    (lambda header, data: (header.replace(b"@cx0[i]", b"@cx9[i]"), data), "other columns"),
    (lambda header, data: (header, data[:3 * ROW] + np.array([np.nan]).tobytes() + data[4 * ROW:]), "no number"),
    (lambda header, data: (header, data[len(data) // 2:] + data[:len(data) // 2]), "axis"),
])
def test_a_plot_that_is_not_whole_is_refused_with_its_reason(tmp_path, change, reason):
    design, settings = example("interconnect/plane-feed/design.json"), {"bench": "load-step"}
    whole, proof = plot(design, settings, tmp_path)
    assert len(records.read(design, settings, whole, proof).x) > 4000
    with pytest.raises(ValueError, match=reason):
        records.read(design, settings, rewritten(whole, change), proof)


def test_a_cut_plot_is_refused_even_within_its_header(tmp_path):
    design = example("interconnect/routed-return/design.json")
    whole, proof = plot(design, {}, tmp_path)
    whole.write_bytes(whole.read_bytes()[:100])
    with pytest.raises(ValueError, match="incomplete"):
        records.read(design, {}, whole, proof)


def test_a_plot_of_another_circuit_with_the_same_columns_is_refused(tmp_path):
    parts = {"J1": port("IN"), "R1": ("resistor", "100", {"p": "IN", "n": "GND"})}
    bench = {"analysis": "op", "sources": [{"id": "s", "net": "IN", "kind": "dc", "value": 5.0}]}
    whole, proof = plot(circuit(parts, bench), {}, tmp_path)
    other = circuit({**parts, "R1": ("resistor", "101", {"p": "IN", "n": "GND"})}, bench)
    with pytest.raises(ValueError, match="another circuit"):
        records.read(other, {}, whole, proof)
    with pytest.raises(ValueError, match="1 of 2 samples"):
        records.read(circuit(parts, bench), {}, whole, {**proof, "rows": 2})


def test_the_unset_imaginary_part_of_a_frequency_does_not_matter(tmp_path):
    """Solvers on Linux leave there what the memory held before."""
    design = circuit({"J1": port("IN"), "R1": ("resistor", "1k", {"p": "IN", "n": "OUT"}), "C1": ("capacitor", "1nF", {"p": "OUT", "n": "GND"})},
                     {"analysis": "ac", "sources": [{"id": "s", "net": "IN", "kind": "dc", "value": 0.0, "ac": 2.0}],
                      "sweep": {"start": 1e4, "stop": 1e6, "points": 5}})
    whole, proof = plot(design, {}, tmp_path)
    clean = records.read(design, {}, whole, proof)
    unset = records.read(design, {}, rewritten(whole, lambda header, data: (header, data[:ROW] + np.array([np.nan]).tobytes() + data[2 * ROW:])), proof)
    assert unset.x.tolist() == clean.x.tolist()
    assert all(np.array_equal(unset.pads[pin], current) for pin, current in clean.pads.items())


@pytest.mark.parametrize("bench", ["amplifier/design.json", "interconnect/plane-feed/design.json", "power-transients/hot-plug-input.json"])
def test_the_size_of_the_pieces_does_not_change_a_record(tmp_path, monkeypatch, bench):
    design = example(bench)
    whole, proof = plot(design, {}, tmp_path)
    in_large_pieces = records.read(design, {}, whole, proof)
    monkeypatch.setattr(recording, "PIECE_BYTES", 5000)
    in_small_pieces = records.read(design, {}, whole, proof)
    for one, other in ((in_large_pieces.pads, in_small_pieces.pads), (in_large_pieces.nets, in_small_pieces.nets)):
        assert one.keys() == other.keys()
        assert all(one[name].tobytes() == other[name].tobytes() for name in one)
    assert in_large_pieces.x.tobytes() == in_small_pieces.x.tobytes()
    assert in_large_pieces.missing == in_small_pieces.missing


@pytest.mark.parametrize(("vector", "corrupt", "doubted"), [("@dx", lambda current: current * 200, {"A", "GND"}),
                                                            ("@rx", lambda current: current + 5e-6, {"IN", "A"})])
def test_small_currents_are_checked_as_strictly_as_large_ones(tmp_path, monkeypatch, vector, corrupt, doubted):
    """2.5 uA through 1 Mohm into a diode, with a solver that states a wrong current for one of them."""
    design = circuit({"J1": port("IN"), "R1": ("resistor", "1M", {"p": "IN", "n": "A"}), "D1": ("diode", "", {"a": "A", "k": "GND"})},
                     {**STEP, "sources": [{"id": "s", "net": "IN", "kind": "dc", "value": 3.0}]})
    whole, proof = plot(design, {}, tmp_path)
    true = records.read(design, {}, whole, proof)
    assert true.missing == {}
    honest = recording.Plot.pieces

    def lying(plot):
        for piece in honest(plot):
            yield {name: corrupt(column) if name.startswith(vector) else column for name, column in piece.items()}

    monkeypatch.setattr(recording.Plot, "pieces", lying)
    found = records.read(design, {}, whole, proof)
    assert found.missing.keys() == doubted
    for pin, current in found.pads.items():
        assert current == pytest.approx(true.pads[pin], abs=MICROAMPERE)


def test_digital_benches_have_no_currents():
    design = circuit({"U1": ("digital", "", {"a": "IN", "out": "OUT"}), "J1": port("GND")},
                     {"analysis": "digital", "duration_s": 1e-6, "probes": [{"id": "o", "kind": "logic", "net": "OUT"}],
                      "digital": {"gates": [{"ref": "U1", "kind": "not", "delay_s": 1e-9, "vil": 0.8, "vih": 2.0, "resistance_ohm": 50.0}],
                                  "events": [{"net": "IN", "time_s": 0, "level": "0"}]}})
    design["components"][1]["pins"] = {"1": "GND"}
    design["simulation_spec"]["bindings"]["J1"]["pin_map"] = {"p": "1"}
    with pytest.raises(ValueError, match="logic levels"):
        records.vectors(service.prepare(design, {}), {})


def test_imported_models_have_no_currents():
    design = example("interconnect/routed-return/design.json")
    _, _, compiled = service._compile(design, {})
    with pytest.raises(ValueError, match="isolated solver"):
        records.vectors(service.prepare(design, {}), {**compiled, "private": True})


def test_an_override_moves_its_current_without_another_run():
    design = example("power-transients/coin-cell-beacon.json")
    found = record(design, {"bench": "beacon"})
    placed = place(design, {"bench": "beacon"}, {"load:radio": ("J1", "1")})
    moved = found.moved(placed)
    assert moved.pads["J2", "1"] == pytest.approx(np.zeros(len(found.x)), abs=1e-12)
    assert moved.pads["J1", "1"] == pytest.approx(found.pads["J1", "1"] + found.pads["J2", "1"], abs=1e-12)
    assert np.max(np.abs(found.pads["J2", "1"])) > 1e-3
    assert_balanced(design, moved)
    assert found.moved(found.placed).pads["J1", "1"] == pytest.approx(found.pads["J1", "1"], abs=1e-15)


def test_a_generator_is_recorded_at_its_pad():
    design = example("interconnect/plane-feed/design.json")
    settings = {"bench": "load-step", "gen_wave": "square", "gen_high": 0.5, "gen_output": "current", "gen_frequency_hz": 2e6,
                "gen_ref": "J2", "gen_pad": "1"}
    found = record(design, settings)
    assert_reproduced(design, settings, found)
    assert_balanced(design, found)
    assert np.max(found.connections["generator"]) == pytest.approx(0.5)


def test_traces_name_their_report_trace_and_the_first_channels():
    design, settings = example("interconnect/plane-feed/design.json"), {"bench": "load-step"}
    found, report = record(design, settings), service.run(design, settings)
    entries = traces(design, settings, found)
    assert {entry["id"] for entry in entries} == {f"{kind}:{ref}.{pad}" for kind in "vi" for ref in ("J1", "J2", "C1") for pad in "12"}
    names = {trace["name"] for trace in report["traces"]}
    linked = {entry["report_name"]: entry for entry in entries if entry["report_name"]}
    assert linked.keys() <= names
    assert linked
    full = service.solve(design, settings).wave
    for name, entry in linked.items():
        [values] = [trace["values"] for trace in full["traces"] if trace["name"] == name]
        pin = entry["ref"], entry["pad"]
        volts = found.pad_volts.get(pin, found.nets[entry["net"]])
        assert volts == pytest.approx(np.array(values), rel=1e-14)
    assert sorted(entry["default"] for entry in entries if entry["default"]) == [1, 2, 3, 4]
    assert {key for entry in entries for key in entry} == {"id", "label", "unit", "net", "ref", "pad", "report_name", "default"}


def test_moments_state_when_each_check_is_tightest():
    design, settings = example("interconnect/plane-feed/design.json"), {"bench": "load-step"}
    found, report = record(design, settings), service.run(design, settings)
    checks = {check["name"]: check for check in report["checks"]}
    entries = {entry["id"]: entry for entry in traces(design, settings, found)}
    shown = moments(design, settings, found)
    # The supply delivers at least 1 A, which its trace shows as a current below -1 A.
    assert {(item["check"], item["trace"], item["limit"], item["bound"]) for item in shown} == {
        ("load-stays-in-range", "v:J2.1", 4.75, "minimum"), ("step-happens", "i:J1.1", -1.0, "maximum")}
    for item in shown:
        value = np.interp(item["at"], found.x, found.trace(entries[item["trace"]]))
        assert abs(value) == pytest.approx(checks[item["check"]]["value"], rel=1e-4)
    margins = [checks[item["check"]]["margin"] / abs(item["limit"]) for item in shown]
    assert margins == sorted(margins)


def test_traces_count_current_from_the_board_into_the_part():
    """As the report counts the current of a source, so that a load reads positive and its supply negative."""
    design, settings = example("interconnect/plane-feed/design.json"), {"bench": "load-step"}
    found = record(design, settings)
    entries = {entry["id"]: entry for entry in traces(design, settings, found)}
    load, supply = (found.trace(entries[name]) for name in ("i:J2.1", "i:J1.1"))
    assert entries["i:J2.1"]["label"] == "Current at J2.1"
    assert load[0] == pytest.approx(0.1, abs=0.01)
    assert np.max(load) == pytest.approx(1.1007, abs=5e-5)
    [reported] = [trace["values"] for trace in service.solve(design, settings).wave["traces"] if trace["name"] == "supply-current"]
    # The supply also charges the capacitance of the copper at its pad: 2 pF.
    assert supply == pytest.approx(np.array(reported), abs=1e-5)
    assert found.trace(entries["v:J2.1"]) is found.pad_volts["J2", "1"]


def test_a_moment_of_a_current_is_stated_in_the_sign_of_its_trace():
    design = circuit({"J1": port("IN"), "R1": ("resistor", "100", {"p": "IN", "n": "GND"})},
                     {**STEP, "sources": [{"id": "s", "net": "IN", "kind": "sine", "value": 3.0, "amplitude": 2.0, "frequency_hz": 1e5}],
                      "probes": [{"id": "drawn", "kind": "current", "source": "s"}],
                      "assertions": [{"id": "limit", "requirement": "r", "probe": "drawn", "metric": "min", "minimum": -0.06},
                                     {"id": "mean", "requirement": "r", "probe": "drawn", "metric": "mean", "minimum": -1.0}]})
    design["simulation_spec"]["requirements"] = {"r": "test"}
    [moment] = moments(design, {}, record(design, {}))
    assert (moment["check"], moment["trace"], moment["bound"]) == ("limit", "i:J1.1", "minimum")
    assert moment["limit"] == pytest.approx(-0.06)
    assert moment["at"] % 1e-5 == pytest.approx(2.5e-6, abs=1e-7)


def test_a_pad_that_two_items_share_states_no_moment_of_one_of_them():
    limit = {"id": "limit", "requirement": "r", "probe": "drawn", "metric": "min", "minimum": -0.6}
    parts = {"J1": port("IN"), "R1": ("resistor", "100", {"p": "IN", "n": "GND"})}
    bench = {**STEP, "sources": [{"id": "s", "net": "IN", "kind": "dc", "value": 5.0}],
             "probes": [{"id": "drawn", "kind": "current", "source": "s"}], "assertions": [limit]}
    alone, shared = circuit(parts, bench), circuit(parts, {**bench, "loads": [{"net": "IN", "resistance_ohm": 10.0}]})
    for design in (alone, shared):
        design["simulation_spec"]["requirements"] = {"r": "test"}
    assert [item["trace"] for item in moments(alone, {}, record(alone, {}))] == ["i:J1.1"]
    assert moments(shared, {}, record(shared, {})) == []


def test_nets_of_an_ideal_supply_are_approximate_with_the_error():
    parts = {"J1": port("IN"), "U1": ("regulator", "", {"in": "IN", "gnd": "GND", "out": "V3"}),
             "R1": ("resistor", "3.3", {"p": "V3", "n": "GND"})}
    design = circuit(parts, {"analysis": "op", "sources": [{"id": "s", "net": "IN", "kind": "dc", "value": 5.0}]})
    found = record(design, {})
    assert found.pads["U1", "1"][0] == 0
    assert found.pads["U1", "2"][0] == pytest.approx(-1)
    assert found.approximate.keys() == {"IN", "GND"}
    assert all("U1" in note and "1 A" in note for note in found.approximate.values())
    parts["R2"] = ("resistor", "0.033", {"p": "IN", "n": "GND"})
    beside_much_more = circuit(parts, {"analysis": "op", "sources": [{"id": "s", "net": "IN", "kind": "dc", "value": 5.0}]})
    assert record(beside_much_more, {}).approximate == {}
    sinking = circuit({"J1": port("VCC"), "J2": port("IN"), "U1": ("opamp", "", {"plus": "GND", "minus": "IN", "vp": "VCC", "vn": "GND", "out": "OUT"}),
                       "R1": ("resistor", "1k", {"p": "VCC", "n": "OUT"})},
                      {"analysis": "op", "sources": [{"id": "s", "net": "VCC", "kind": "dc", "value": 5.0}, {"id": "i", "net": "IN", "kind": "dc", "value": 1.0}]})
    assert record(sinking, {}).approximate == {}, "a real output also sinks its current into ground"
    assert record(example("interconnect/plane-feed/design.json"), {}).approximate == {}


def supplied(parts, sources=None, **bench):
    """A circuit whose 3.3 V rail takes 1 A, or what the parts say, from an ideal regulator U1 at VIN."""
    rail = {"J1": port("RAW"), "U1": ("regulator", "", {"in": "VIN", "gnd": "GND", "out": "V3"}), "RL": ("resistor", "3.3", {"p": "V3", "n": "GND"})}
    sources = sources or [{"id": "s", "net": "RAW", "kind": "dc", "value": 9.0}]
    return circuit({**rail, **parts}, {"analysis": "op", "sources": sources, **bench})


def resistor(ohm, first, second):
    return "resistor", str(ohm), {"p": first, "n": second}


def regulator(supply, output):
    return "regulator", "", {"in": supply, "gnd": "GND", "out": output}


def test_nets_before_an_ideal_block_are_approximate():
    found = record(supplied({"R1": resistor(0.1, "RAW", "VIN")}), {})
    assert found.pads["R1", "1"][0] == pytest.approx(0, abs=1e-9)
    assert found.approximate.keys() == {"RAW", "VIN", "GND"}
    assert found.approximate["RAW"] == ("U1 is an ideal block: its output current comes out of the ground pin instead of the supply pin, "
                                        "so the current in RAW, which feeds VIN, is wrong by up to 1 A.")


def test_ideal_blocks_in_a_row_add_up_at_the_first_supply():
    parts = {"R1": resistor(0.1, "RAW", "BUS"), "U2": ("regulator", "", {"in": "BUS", "gnd": "GND", "out": "VIN"}), "R2": resistor(6.6, "VIN", "GND")}
    design = supplied(parts)
    design["simulation_spec"]["bindings"]["U2"]["parameters"] = {"voltage": 6.6, "dropout": 0.2}
    found = record(design, {})
    assert found.approximate.keys() == {"RAW", "BUS", "VIN", "GND"}
    for net, amperes in {"RAW": "2 A", "BUS": "2 A", "VIN": "1 A"}.items():
        assert f"by up to {amperes}" in found.approximate[net]
    assert "U2" not in found.approximate["VIN"]


@pytest.mark.parametrize("beside", [
    {"R2": resistor(1e4, "VIN", "TAP"), "R3": resistor(1e4, "TAP", "GND")},
    {"R2": resistor(10, "VIN", "TAP"), "R3": resistor(10, "TAP", "GND")},
    {"R2": resistor(1e4, "VIN", "TAP"), "D1": ("led", "", {"a": "TAP", "k": "GND"})},
])
def test_a_load_beside_the_rail_stays_unmarked(beside):
    found = record(supplied({"R1": resistor(0.1, "RAW", "VIN"), **beside}), {})
    assert found.approximate.keys() == {"RAW", "VIN", "GND"}


def test_a_pull_up_to_a_driven_signal_is_no_supply():
    sources = [{"id": "s", "net": "RAW", "kind": "dc", "value": 9.0}, {"id": "pin", "net": "EN", "kind": "dc", "value": 3.3}]
    found = record(supplied({"R1": resistor(0.1, "RAW", "VIN"), "J2": port("EN"), "R2": resistor(1e4, "VIN", "EN")}, sources), {})
    assert found.approximate.keys() == {"RAW", "VIN", "GND"}


def test_parallel_ways_to_the_supply_are_both_marked():
    parts = {"R1": resistor(0.1, "RAW", "A"), "R2": resistor(0.1, "A", "VIN"), "R3": resistor(1, "RAW", "B"), "L1": ("inductor", "1uH", {"p": "B", "n": "VIN"})}
    found = record(supplied(parts), {})
    assert found.approximate.keys() == {"RAW", "A", "B", "VIN", "GND"}


def test_a_diode_leads_to_the_supply_in_its_direction_only():
    parts = {"D1": ("diode", "", {"a": "RAW", "k": "VIN"}), "D2": ("diode", "", {"a": "VIN", "k": "CLAMP"}), "J2": port("CLAMP")}
    sources = [{"id": "s", "net": "RAW", "kind": "dc", "value": 9.0}, {"id": "c", "net": "CLAMP", "kind": "dc", "value": 12.0}]
    assert record(supplied(parts, sources), {}).approximate.keys() == {"RAW", "VIN", "GND"}


def test_a_way_ends_at_the_net_that_a_source_holds():
    sources = [{"id": "s", "net": "VIN", "kind": "dc", "value": 9.0}, {"id": "other", "net": "NEXT", "kind": "dc", "value": 9.0}]
    found = record(supplied({"J1": port("VIN"), "J2": port("NEXT"), "R1": resistor(0.1, "VIN", "NEXT")}, sources), {})
    assert found.approximate.keys() == {"VIN", "GND"}


def test_a_negative_supply_takes_the_false_return_current():
    parts = {"J1": port("VP"), "J2": port("NEG"), "J3": port("IN"), "R1": resistor(0.1, "NEG", "VN"), "RL": resistor(100, "OUT", "GND"),
             "U1": ("opamp", "", {"plus": "IN", "minus": "OUT", "vp": "VP", "vn": "VN", "out": "OUT"})}
    sources = [{"id": name, "net": net, "kind": "dc", "value": value} for name, net, value in (("p", "VP", 5.0), ("n", "NEG", -5.0), ("i", "IN", 2.0))]
    found = record(circuit(parts, {"analysis": "op", "sources": sources}), {})
    assert found.approximate.keys() == {"VP", "VN", "NEG"}
    assert "NEG, which takes the return current of VN, is" in found.approximate["NEG"]


def test_a_load_at_the_output_pad_itself_does_not_hide_the_error():
    parts = {"J1": port("VIN"), "U1": regulator("VIN", "V3")}
    design = circuit(parts, {"analysis": "op", "sources": [{"id": "s", "net": "VIN", "kind": "dc", "value": 5.0}],
                             "loads": [{"net": "V3", "resistance_ohm": 3.3}]})
    found = record(design, {})
    assert found.pads["U1", "3"][0] == pytest.approx(0, abs=1e-9)
    assert "by up to 1 A" in found.approximate["VIN"]


def test_an_ideal_block_is_judged_although_its_output_net_is_missing():
    design = circuit({"J1": port("VIN"), "U1": regulator("VIN", "V3"), "D1": ("diode", "", {"a": "V3", "k": "X"}),
                      "D2": ("diode", "", {"a": "V3", "k": "X"}), "R1": resistor(100, "X", "GND")},
                     {"analysis": "tran", "duration_s": 1e-5, "step_s": 1e-7, "sources": [{"id": "s", "net": "VIN", "kind": "dc", "value": 5.0}]})
    honest = records._Balance._doubt

    def doubtful(balance, node, extent):
        return "unknown" if any(balance._bodies[index].name == "D1" for index, _ in balance._at_node[node]) else honest(balance, node, extent)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(records._Balance, "_doubt", doubtful)
        found = record(design, {})
    assert "V3" in found.missing
    assert found.approximate.keys() == {"VIN", "GND"}


@pytest.mark.parametrize(("unknown", "size"), [({2}, "up to 1 A"), ({1, 2}, "an unknown amount")])
def test_a_block_with_unknown_pins_is_told_from_its_return_pin_or_marked_without_a_size(monkeypatch, unknown, size):
    honest = records._Balance.knows
    monkeypatch.setattr(records._Balance, "knows",
                        lambda balance, body, position: honest(balance, body, position) and (body.name != "U1" or position not in unknown))
    found = record(supplied({"R1": resistor(0.1, "RAW", "VIN")}), {})
    assert found.approximate.keys() >= {"RAW", "VIN"}
    assert all(f"is wrong by {size}." in text for text in found.approximate.values())


@pytest.mark.parametrize(("path", "bench", "rail", "marked"), [
    ("power-mux/dual-adapter.json", "adapter-removed", "VRAIL", {"VADAPTER", "VPACK", "VRAIL", "GND"}),
    ("power-mux/backup-supply.json", "short-main-dips", "VLOG", {"V3V3", "VBAK", "VLOG", "GND"}),
    ("converters/step-down-1v8.json", "load-step", "CORE", {"BUS12", "SWITCH", "CORE", "GND"}),
])
def test_marks_reach_through_a_power_path_and_an_averaged_converter(path, bench, rail, marked):
    """They name exactly the nets whose currents change when a load draws from the rail what the ideal block does not."""
    volts, ohm = 1.2, 2.0
    design = example(path)
    spec = design["simulation_spec"]
    design["components"] += [{"ref": "U90", "value": "", "x": 0, "y": 0, "pins": {"1": rail, "2": "GND", "3": "BLOCK"}},
                             {"ref": "R90", "value": str(ohm), "x": 0, "y": 0, "pins": {"1": "BLOCK", "2": "GND"}}]
    spec["bindings"]["U90"] = {"model": "regulator", "pin_map": {"in": "1", "gnd": "2", "out": "3"}, "parameters": {"voltage": volts, "dropout": 0.1}}
    spec["bindings"]["R90"] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
    shown = record(design, {"bench": bench})
    declared = next(item for item in spec["testbenches"] if item["id"] == bench)
    declared["loads"].append({"id": "true-supply-current", "net": rail, "current": {"kind": "dc", "value": volts / ohm, "knee_v": 0.2}})
    real = record(design, {"bench": bench})

    def mean(found, pin):
        return np.trapezoid(found.pads[pin], found.x) / (found.x[-1] - found.x[0])

    changed = {net for part in design["components"] for pad, net in part["pins"].items() if net and part["ref"] != "U90"
               and abs(mean(shown, (part["ref"], pad)) - mean(real, (part["ref"], pad))) > 0.01 * volts / ohm}
    assert shown.approximate.keys() == marked == changed


def held_bytes(found):
    arrays = [found.x, *found.nets.values(), *found.pads.values(), *found.pad_volts.values(), *found.connections.values()]
    return sum({id(array): array.nbytes for array in arrays}.values())


@pytest.mark.parametrize(("path", "bench", "times"), [("interconnect/plane-feed/design.json", "load-step", 40), ("garage", "door-command", 12)])
def test_reading_a_long_run_needs_little_more_than_its_record(tmp_path, garage, path, bench, times):
    design, settings = garage if path == "garage" else example(path), {"bench": bench}
    whole, proof = repeated(*plot(design, settings, tmp_path), times)
    tracemalloc.start()
    found = records.read(design, settings, whole, proof)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    rows, foreseen = len(found.x), records.bytes_per_row(design, settings)
    assert rows > 60_000
    assert peak < 2.5 * held_bytes(found)
    assert held_bytes(found) / rows <= foreseen < 1.3 * held_bytes(found) / rows
    assert peak < foreseen * rows + 12 * recording.PIECE_BYTES
