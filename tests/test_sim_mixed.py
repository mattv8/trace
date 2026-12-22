from copy import deepcopy

import pytest

from tracecad.sim.backends import mixed, ngspice


def fixture(kind="not", a="A", b="B"):
    roles = {"a": "1", "out": "3", "vp": "4", "vn": "5"}
    if kind != "not":
        roles["b"] = "2"
    design = {
        "components": [{"ref": "U1", "pins": {
            "1": a, "2": b, "3": "OUT", "4": "VP", "5": "GND",
        }}],
        "simulation_spec": {"bindings": {"U1": {"model": "digital", "pin_map": roles}}},
    }
    bench = {"analysis": "tran", "duration_s": 1e-5, "step_s": 1e-7,
             "digital": {"gates": [{"ref": "U1", "kind": kind, "delay_s": 1e-6,
                          "vil": 0.3, "vih": 0.7, "resistance_ohm": 1000.0}], "events": []},
             "probes": [{"id": "out", "kind": "voltage", "net": "OUT"}]}
    compiled = {"deck": "Trace electrical analysis\nV1 4 0 1\nV2 1 0 0\nV3 2 0 1\n.tran 1e-7 1e-5",
                "vectors": ["v(3)"], "nodes": {"A": "1", "B": "2", "OUT": "3",
                                                "VP": "4", "GND": "0"}}
    return design, bench, compiled


@pytest.mark.parametrize(("kind", "expected"), [("not", 1), ("and", 0), ("or", 1), ("xor", 1)])
def test_solver_drives_gate_truth_table(kind, expected):
    if not ngspice.shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    design, bench, compiled = fixture(kind)
    wave = ngspice.run(mixed.lower(design, bench, {}, compiled), bench)
    assert wave["traces"][0]["values"][-1] == pytest.approx(expected, abs=0.002)


def test_feedback_loop_is_solved_within_circuit():
    if not ngspice.shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    design, bench, compiled = fixture(a="OUT")
    compiled["deck"] = "Trace electrical analysis\nV1 4 0 1\n.tran 1e-7 1e-5"
    wave = ngspice.run(mixed.lower(design, bench, {}, compiled), bench)
    assert wave["traces"][0]["values"][-1] == pytest.approx(0.5, abs=0.002)


def test_rc_response_tracks_input_step():
    if not ngspice.shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    design, bench, compiled = fixture()
    compiled["deck"] = (
        "Trace electrical analysis\nV1 4 0 1\nV2 1 0 PULSE(0 1 2e-6 1e-9 1e-9 10e-6 20e-6)"
        "\n.tran 1e-7 1e-5"
    )
    wave = ngspice.run(mixed.lower(design, bench, {}, compiled), bench)
    samples = wave["x"]
    values = wave["traces"][0]["values"]
    before = min(range(len(samples)), key=lambda i: abs(samples[i] - 1e-6))
    delayed = min(range(len(samples)), key=lambda i: abs(samples[i] - 3e-6))
    assert values[before] == pytest.approx(1.0, abs=0.01)
    assert values[delayed] == pytest.approx(0.5, abs=0.04)
    assert values[-1] < 0.01


def test_lower_does_not_mutate_input_and_reports_limitations():
    design, bench, compiled = fixture()
    original = deepcopy(compiled)
    result = mixed.lower(design, bench, {}, compiled)
    assert compiled == original
    assert result["deck"].startswith(original["deck"])
    assert result["limitations"]
    assert "qualif" in " ".join(result["limitations"]).lower()


def test_rejects_invalid_empty_digital_spec_without_bindings():
    design, bench, compiled = fixture()
    design["simulation_spec"]["bindings"] = {}
    bench["digital"] = []
    with pytest.raises(ValueError):
        mixed.lower(design, bench, {}, compiled)


@pytest.mark.parametrize("change", ["missing_gate", "missing_rail", "event", "unsupported",
                                    "analysis", "node_injection", "fault", "invalid_spec"])
def test_rejects_unmodeled_or_unsafe_input(change):
    design, bench, compiled = fixture()
    corner = {}
    if change == "missing_gate":
        bench["digital"]["gates"] = []
    elif change == "missing_rail":
        design["simulation_spec"]["bindings"]["U1"]["pin_map"].pop("vp")
    elif change == "event":
        bench["digital"]["events"] = [{"net": "A", "time_s": 0, "level": "0"}]
    elif change == "unsupported":
        bench["digital"]["gates"][0]["kind"] = "dff"
    elif change == "analysis":
        bench["analysis"] = "op"
    elif change == "node_injection":
        compiled["nodes"]["A"] = "1)\n.end"
    elif change == "fault":
        corner = {"faults": {"U1": "open"}}
    elif change == "invalid_spec":
        bench["digital"] = []
    with pytest.raises(ValueError):
        mixed.lower(design, bench, corner, compiled)
