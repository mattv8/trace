import copy
import json
import math
import shutil
from pathlib import Path

import pytest
from garage_drive_fixture import garage_drive

from tracecad.circuits.garage.parts import ASSUMPTIONS
from tracecad.sim.characterization.parts import PARTS
from tracecad.sim.qualification import approved
from tracecad.sim.service import run


def garage():
    return json.loads((Path(__file__).resolve().parents[1] / "examples/garage-controller/design.json").read_text())


def diode_current(rail, series, pull, gpio_r, saturation, emission):
    # Steady-state circuit equation, independent of the general compiler.
    low, high = 0.0, rail
    thermal_voltage = 8.617333262e-5 * 300.15
    for _ in range(100):
        diode_v = (low + high) / 2
        current = saturation * math.expm1(diode_v / (emission * thermal_voltage))
        gpio = diode_v + series * current
        balance = (rail - gpio) / gpio_r - gpio / pull - current
        if balance > 0:
            low = diode_v
        else:
            high = diode_v
    return saturation * math.expm1((low + high) / (2 * emission * thermal_voltage))


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("channel,index", [("door", 1), ("light", 2), ("lock", 3)])
@pytest.mark.parametrize("corner,sign", [("nominal", 0), ("low", 1), ("high", -1)])
def test_channel_drive_matches_independent_diode_solution(channel, index, corner, sign):
    design = garage()
    original = copy.deepcopy(design)
    sliced = garage_drive(design, channel)
    assert design == original
    result = run(sliced, {"bench": "drive", "corner": corner})
    assert result["status"] == "simulated", result
    values = {trace["name"]: trace["values"][-1] for trace in result["traces"]}
    series = 220 * (1 + sign * 0.01)
    pull = 10000 * (1 - sign * 0.01)
    relay = PARTS["AQY212S"]
    slope = (relay["led_forward_voltage_50ma"].typ - relay["led_forward_voltage_5ma"].typ) / math.log(10)
    shift = relay["led_forward_voltage_50ma"].max - relay["led_forward_voltage_50ma"].typ if corner == "low" else 0
    saturation = 0.005 / math.exp((relay["led_forward_voltage_5ma"].typ + shift) / slope)
    expected = diode_current(3.3, series, pull, getattr(ASSUMPTIONS["gpio_output_resistance"], corner),
                             saturation, slope / 0.025852)
    assert (values["gpio"] - values["led"]) / series == pytest.approx(expected, rel=0.01)
    assert sliced["components"][0]["ref"] == f"R{index}"
    assert not result["checks"]
    assert result["coverage"]["unverified"]
    assert not approved(sliced)


@pytest.mark.parametrize("channel,ref,pin", [("door", "R1", "2"), ("light", "K2", "1"), ("lock", "U1", "11")])
def test_rejects_changed_and_missing_channel_connection(channel, ref, pin):
    design = garage()
    part = next(p for p in design["components"] if p["ref"] == ref)
    part["pins"][pin] = "WRONG"
    with pytest.raises(ValueError):
        garage_drive(design, channel)
    del part["pins"][pin]
    with pytest.raises(ValueError):
        garage_drive(design, channel)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_series_resistor_value_is_taken_from_design():
    design = garage()
    next(p for p in design["components"] if p["ref"] == "R1")["value"] = "330"
    sliced = garage_drive(design, "door")
    result = run(sliced, {"bench": "drive", "corner": "nominal"})
    assert result["status"] == "simulated", result
    values = {trace["name"]: trace["values"][-1] for trace in result["traces"]}
    assert 0.003 < (values["gpio"] - values["led"]) / 330 < 0.007


def test_rejects_extra_channel_connection():
    design = garage()
    design["components"].append({"ref": "X1", "pins": {"1": "DOOR_LED"}})
    with pytest.raises(ValueError):
        garage_drive(design, "door")
