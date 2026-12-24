"""Biased storage in circuits with converters and power paths."""

import json
from pathlib import Path

import pytest

from tracecad.sim.service import solve


def _part(ref: str, value: str, pins: dict, model: str, pin_map: dict, **binding) -> tuple[dict, dict]:
    return {"ref": ref, "value": value, "pins": pins}, {ref: {"model": model, "pin_map": pin_map, **binding}}


@pytest.mark.parametrize("step", [5e-5, 4.9e-5, 4.7e-5])
def test_a_rail_with_two_supplies_starts_into_biased_storage(step):
    """A converter starts on a slow ramp and takes the rail over from a second supply, with 10 nH before each capacitor.

    With the charge computed from the voltage, ngspice stopped at one of these switching events. Over 500 such runs
    with random values that happened 50 times, against 3 times with constant capacitors and 2 times with this form.
    """
    design = json.loads((Path(__file__).parents[1] / "examples/converters/lmr36510a-5v.json").read_text())
    spec = design["simulation_spec"]
    storage, second = ("C5", "C6", "C21", "C22"), ("C21", "C22")
    added = [_part("U9", "mux", {"1": "GND", "2": "RAIL", "3": "OUT5", "4": "OUT5", "5": "OUT5", "6": "SPARE"}, "power_mux",
                   {"gnd": "1", "out": "2", "in1": "3", "pr1": "4", "mode": "5", "in2": "6"}, parameters={"on_resistance": 0.05}),
             *(_part(ref, "47uF", {"1": "RAIL", "2": "GND"}, "capacitor", {"p": "1", "n": "2"}) for ref in second)]
    for part, binding in added:
        design["components"].append(part)
        spec["bindings"] |= binding
    for part in design["components"]:
        if part["ref"] in storage:
            part["value"] = "47uF"
    [bench] = spec["testbenches"] = [bench for bench in spec["testbenches"] if bench["id"] == "start-up"]
    [corner] = bench["corners"]
    corner["temperature_c"] = 80.0
    corner["variations"] |= {ref: {"bias": [[0.0, 1.0], [3.8, 0.6], [7.0, 0.12]], "esr_ohm": 5e-3, "esl_h": 1e-8} for ref in storage}
    supplies = [("VIN24", [[0.0, 0.0], [0.03, 12.0], [1.0, 12.0]]), ("SPARE", [[0.0, 0.0], [0.002, 5.1], [1.0, 5.1]])]
    bench.update(duration_s=0.04, step_s=step, assertions=[],
                 sources=[{"id": net, "net": net, "kind": "pwl", "value": 0.0, "points": points, "resistance_ohm": 0.1}
                          for net, points in supplies],
                 loads=[{"id": "load", "net": "RAIL", "current": {"kind": "dc", "value": 0.06, "knee_v": 1.8}}],
                 probes=[{"id": "rail", "kind": "voltage", "net": "RAIL"}])
    wave = solve(design, {}).wave
    assert wave["x"][-1] == pytest.approx(0.04) and 4.9 < wave["traces"][0]["values"][-1] < 5.1
