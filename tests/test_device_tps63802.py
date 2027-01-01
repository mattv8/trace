"""Power-stage and external circuit requirements for the TPS63802."""

import hashlib
import json
from pathlib import Path
from shutil import which

import pytest
from power_transients_reference import run

from tracecad.sim import models, service
from tracecad.sim.devices import tps63802


@pytest.fixture
def board():
    return json.loads((Path(__file__).parents[1] / "examples/tps63802.json").read_text())


def test_pinned_converter_reproduces_the_reference_deck(board):
    digest = "b565f466d9575b25018eefb0a9eb079b2d5e7fa6268fc1b3a4276191a46f1f58"
    assert models.inspect_pinned("tps63802", digest=digest)["version"] == "1"
    board["simulation_spec"]["bindings"]["U1"]["digest"] = digest
    deck = service._compile(board, {})[2]["deck"]
    assert hashlib.sha256(deck.encode()).hexdigest() == "b99232572aacb5c068095834c3bebfd9902c6ef0fab06657b640e5adc18a3fd5"


def test_pinned_v2_converter_reproduces_the_reference_deck(board):
    digest = "0570c9cbc5704c3e4ec6b30890fa806b20be17b77bd64723ee99d2f5ddea2aec"
    assert models.inspect_pinned("tps63802", digest=digest)["version"] == "2"
    board["simulation_spec"]["bindings"]["U1"]["digest"] = digest
    deck = service._compile(board, {})[2]["deck"]
    assert hashlib.sha256(deck.encode()).hexdigest() == "6e2b5356b7b2d7b31d48eaa577511e21588492fd4fd44cf349a4b06e68180ef3"


@pytest.mark.parametrize("parameters", [
    {"reference": float("nan")}, {"reference": True}, {"reference": 0.7},
    {"uvlo_falling": 1.8, "uvlo_rising": 1.6}, {"unknown": 1},
])
def test_v2_rejects_invalid_parameters(parameters):
    with pytest.raises(ValueError):
        tps63802.validate(parameters)


def test_v2_accepts_reference_and_switch_resistance_corners():
    tps63802.validate({"reference": 0.495, "buck_high_resistance": 0.075, "boost_peak": 4.0})
    tps63802.validate({"reference": 0.505})


def test_v2_shorted_feedback_resistor_is_refused(board):
    next(part for part in board["components"] if part["ref"] == "R1")["pins"]["1"] = "FB"
    report = service.compile_report(board, {})
    assert report["status"] == "unavailable"
    assert "TPS63802" in report["limitations"][0]


def _injection_board(board, top="TOP"):
    spec = board["simulation_spec"]
    next(part for part in board["components"] if part["ref"] == "R1")["pins"]["1"] = top
    board["components"].append({"ref": "R4", "value": "10", "footprint": "Resistor_SMD:R_0603_1608Metric",
                                "x": 40, "y": 20, "pins": {"1": "OUT", "2": top}})
    spec["bindings"]["R4"] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
    return spec["testbenches"][0]


def test_v2_injection_divider_rejects_pg_as_top(board):
    _injection_board(board, "PG")
    assert service.compile_report(board, {})["status"] == "unavailable"


def test_v2_injection_divider_rejects_extra_component(board):
    _injection_board(board)
    board["components"].append({"ref": "R5", "value": "1k", "footprint": "Resistor_SMD:R_0603_1608Metric",
                                "x": 40, "y": 25, "pins": {"1": "TOP", "2": "GND"}})
    board["simulation_spec"]["bindings"]["R5"] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
    assert service.compile_report(board, {})["status"] == "unavailable"


@pytest.mark.parametrize("source", [
    {"id": "bypass", "kind": "dc", "net": "TOP", "value": 3.6},
    {"id": "bypass", "kind": "dc", "net": "TOP", "return_net": "OUT", "value": 0.1},
])
def test_v2_injection_divider_rejects_bench_bypass(board, source):
    bench = _injection_board(board)
    bench["sources"].append(source)
    assert service.compile_report(board, {})["status"] == "unavailable"


def test_v2_injection_rejects_corner_source_override(board):
    bench = _injection_board(board)
    bench["sources"].append({"id": "inject", "kind": "dc", "net": "TOP", "return_net": "OUT",
                             "value": 0, "resistance_ohm": 0.001})
    bench["corners"] = [{"id": "nominal"}, {"id": "bypass", "sources": {"inject": 0.1}}]
    assert service.compile_report(board, {"corner": "nominal"})["status"] == "compiled"
    report = service.compile_report(board, {"corner": "bypass"})
    assert report["status"] == "unavailable"
    assert "TPS63802" in report["limitations"][0]


@pytest.mark.parametrize(("source", "status"), [(False, "unavailable"), (True, "compiled")])
def test_v2_injection_resistance_counts_toward_setpoint(board, source, status):
    bench = _injection_board(board)
    bindings = board["simulation_spec"]["bindings"]
    bindings["R1"]["parameters"]["value"] = 9370
    bindings["R2"]["parameters"]["value"] = 1000
    bindings["R4"]["parameters"] = {"value": 100}
    if source:
        bench["sources"].append({"id": "inject", "kind": "dc", "net": "TOP", "return_net": "OUT",
                                 "value": 0, "resistance_ohm": 0.001})
    report = service.compile_report(board, {})
    assert report["status"] == status


@pytest.mark.skipif(not which("ngspice"), reason="requires ngspice")
def test_v2_injection_resistance_can_raise_setpoint_into_range(board):
    bench = _injection_board(board)
    bindings = board["simulation_spec"]["bindings"]
    bindings["R1"]["parameters"]["value"] = 2550
    bindings["R2"]["parameters"]["value"] = 1000
    bindings["R4"]["parameters"] = {"value": 100}
    bench["analysis"] = "op"
    bench.pop("duration_s")
    bench.pop("step_s")
    bench["loads"][0]["current"] = {"kind": "dc", "value": 0.1, "knee_v": 1}
    wave = service.solve(board, {}).wave
    output = next(trace["values"][0] for trace in wave["traces"] if trace["name"] == "out")
    assert output == pytest.approx(1.825, abs=0.002)


def test_v2_injection_rejects_switched_contact(board):
    bench = _injection_board(board)
    bindings = board["simulation_spec"]["bindings"]
    bindings["R1"]["parameters"]["value"] = 9370
    bindings["R2"]["parameters"]["value"] = 1000
    bindings["R4"]["parameters"] = {"value": 100}
    bench["sources"].append({"id": "inject", "kind": "dc", "net": "TOP", "return_net": "OUT", "value": 0,
                             "contact": {"closed_s": [[0, 0.005]], "closed_ohm": 0.001,
                                         "open_ohm": 1e9, "transition_s": 1e-6}})
    report = service.compile_report(board, {})
    assert report["status"] == "unavailable"
    assert "TPS63802" in report["limitations"][0]


def test_v2_injection_source_resistance_corner_affects_setpoint(board):
    bench = _injection_board(board)
    bindings = board["simulation_spec"]["bindings"]
    bindings["R1"]["parameters"]["value"] = 9370
    bindings["R2"]["parameters"]["value"] = 1000
    bindings["R4"]["parameters"] = {"value": 100}
    bench["sources"].append({"id": "inject", "kind": "dc", "net": "TOP", "return_net": "OUT",
                             "value": 0, "resistance_ohm": 0.001})
    bench["corners"] = [{"id": "low"}, {"id": "high", "source_resistance_ohm": {"inject": 100}}]
    assert service.compile_report(board, {"corner": "low"})["status"] == "compiled"
    report = service.compile_report(board, {"corner": "high"})
    assert report["status"] == "unavailable"
    assert "feedback setpoint" in report["limitations"][0]


def test_v2_injection_rejects_digital_gate_on_top(board):
    bench = _injection_board(board)
    board["components"].append({"ref": "U2", "pins": {"1": "MODE", "2": "TOP", "3": "VIN", "4": "GND"}})
    board["simulation_spec"]["bindings"]["U2"] = {
        "model": "digital", "pin_map": {"a": "1", "out": "2", "vp": "3", "vn": "4"}}
    bench["digital"] = {"gates": [
        {"ref": "U2", "kind": "not", "delay_s": 1e-6, "vil": 0.4, "vih": 1.2, "resistance_ohm": 20}]}
    report = service.compile_report(board, {})
    assert report["status"] == "unavailable"


def test_v2_injection_accepts_feedforward_capacitor(board):
    bench = _injection_board(board)
    bench["sources"].append({"id": "inject", "kind": "dc", "net": "TOP", "return_net": "OUT",
                             "value": 0, "ac": 1, "resistance_ohm": 0.001})
    board["components"].append({"ref": "C3", "value": "22p", "footprint": "Capacitor_SMD:C_0603_1608Metric",
                                "x": 40, "y": 25, "pins": {"1": "TOP", "2": "FB"}})
    board["simulation_spec"]["bindings"]["C3"] = {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}}
    assert service.compile_report(board, {})["status"] == "compiled"
    if which("ngspice"):
        bench.update(analysis="ac", sweep={"start": 10, "stop": 1e6, "points": 40})
        bench.pop("duration_s")
        bench.pop("step_s")
        bench["loads"][0]["current"] = {"kind": "dc", "value": 0.1, "knee_v": 1}
        assert service.solve(board, {}).wave["x"]


@pytest.mark.parametrize(("ref", "pad", "net"), [
    ("L1", "1", "OUT"), ("R1", "1", "VIN"), ("R2", "2", "OUT"), ("U1", "3", "PG"),
])
def test_miswired_power_stage_is_refused(board, ref, pad, net):
    next(part for part in board["components"] if part["ref"] == ref)["pins"][pad] = net
    report = service.compile_report(board, {})
    assert report["status"] == "unavailable"
    assert "TPS63802" in report["limitations"][0]


@pytest.mark.parametrize("pin,net", [("1", "FB"), ("2", "SW1"), ("5", "SW2")])
def test_controls_cannot_share_the_power_stage_or_feedback(board, pin, net):
    board["components"][0]["pins"][pin] = net
    report = service.compile_report(board, {})
    assert report["status"] == "unavailable" and "TPS63802" in report["limitations"][0]


@pytest.mark.parametrize("net", ["SW1", "SW2", "FB"])
@pytest.mark.parametrize("field", ["net", "return_net"])
def test_bench_cannot_bypass_the_feedback_or_bridge(board, net, field):
    bench = board["simulation_spec"]["testbenches"][0]
    bench["sources"].append({"id": "extra", "kind": "dc", "net": "OUT", "value": 0.5, field: net})
    report = service.compile_report(board, {})
    assert report["status"] == "unavailable" and "TPS63802" in report["limitations"][0]


@pytest.mark.parametrize("pin,net", [("2", "FB"), ("2", "SW1"), ("2", "SW2"), ("4", "FB")])
def test_mixed_gate_cannot_drive_the_control_loop(board, pin, net):
    spec = board["simulation_spec"]
    pins = {"1": "MODE", "2": "GATE", "3": "VIN", "4": "GND"}
    board["components"].append({"ref": "U2", "pins": pins})
    spec["bindings"]["U2"] = {"model": "digital", "pin_map": {"a": "1", "out": "2", "vp": "3", "vn": "4"}}
    spec["testbenches"][0]["digital"] = {"gates": [
        {"ref": "U2", "kind": "not", "delay_s": 1e-6, "vil": 0.4, "vih": 1.2, "resistance_ohm": 20}
    ]}
    assert service.compile_report(board, {})["status"] == "compiled"
    pins[pin] = net
    report = service.compile_report(board, {})
    assert report["status"] == "unavailable" and "TPS63802" in report["limitations"][0]


@pytest.mark.skipif(not which("ngspice"), reason="needs ngspice")
def test_overvoltage_protection_is_outside_the_model(board):
    bench = board["simulation_spec"]["testbenches"][0]
    bench["sources"][0]["value"] = 5.8
    report = service.run(board, {})
    assert report["status"] == "unavailable"
    assert "TPS63802" in report["limitations"][0]


@pytest.mark.skipif(not which("ngspice"), reason="needs ngspice")
def test_startup_follows_enable_and_external_divider(board):
    spec = board["simulation_spec"]
    spec["bindings"]["R1"]["parameters"]["value"] = 280000
    bench = spec["testbenches"][0]
    bench["sources"][1].update(kind="pwl", points=[[0, 0], [0.001, 0], [0.00101, 3.3]])
    solved = run(board)
    assert abs(solved.at("out", 0.00125)) < 0.01
    assert 0.00132 < solved.crossing("out", 0.1) < 0.0016
    assert solved.at("out", 0.003) == pytest.approx(3.3, abs=0.03)
    assert solved.at("pg", 0.003) > 3
    assert 0 < solved.at("input", 0.003) < 0.1
    assert solved.at("output", 0.003) == pytest.approx(0.1, abs=0.001)


@pytest.mark.skipif(not which("ngspice"), reason="needs ngspice")
@pytest.mark.parametrize("vin", [3, 3.45, 3.6, 4.4])
def test_power_save_start_does_not_send_current_back_to_the_source(board, vin):
    bench = board["simulation_spec"]["testbenches"][0]
    bench["sources"][0]["value"] = vin
    solved = run(board)
    assert min(solved.traces["input"]) >= -1e-5
    assert min(solved.traces["output"]) >= -1e-5


@pytest.mark.skipif(not which("ngspice"), reason="needs ngspice")
def test_coarse_step_cannot_pass_a_false_reverse_pulse(board):
    bench = board["simulation_spec"]["testbenches"][0]
    bench["step_s"] = 2e-6
    result = service.run(board, {})
    if result["status"] == "simulated":
        assert min(next(trace["values"] for trace in result["traces"] if trace["name"] == "input")) > -1e-5
    else:
        assert result["status"] == "unavailable"
        assert "max_step_s" in result["limitations"][0]


@pytest.mark.skipif(not which("ngspice"), reason="needs ngspice")
def test_power_good_preserves_state_between_falling_and_rising_thresholds(board):
    bench = board["simulation_spec"]["testbenches"][0]
    bench["loads"] = []
    bench["sources"].append({"id": "prebias", "net": "OUT", "kind": "pwl", "value": 3.2,
                             "points": [[0, 3.2], [0.002, 3.2], [0.003, 3.45],
                                        [0.004, 3.2], [0.005, 3.2], [0.006, 3.0]]})
    solved = run(board)
    assert solved.at("pg", 0.001) < 0.01
    assert solved.at("pg", 0.003) > 3
    assert solved.at("pg", 0.0045) > 3
    assert solved.at("pg", 0.006) < 0.01


@pytest.mark.skipif(not which("ngspice"), reason="needs ngspice")
@pytest.mark.parametrize("method", ["gear", "trap"])
def test_crossover_peak_and_regulation_survive_refinement(board, method):
    bench = board["simulation_spec"]["testbenches"][0]
    # Include the whole load step, leaving room for adaptive steps in the 100k sample budget.
    bench["duration_s"] = 0.006
    bench["sources"][0]["value"] = 3.45
    bench["solver"] = {"method": method}
    baseline = run(board)
    bench["solver"].update(max_step_s=1e-7, reltol=1e-5)
    board["components"].reverse()
    refined = run(board)
    assert baseline.peak("out")[1] == pytest.approx(refined.peak("out")[1], abs=0.005)
    assert baseline.at("out", 0.0055) == pytest.approx(refined.at("out", 0.0055), abs=0.001)
