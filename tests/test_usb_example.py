import json
import shutil
from pathlib import Path

import pytest

from tracecad.engine import Design
from tracecad.sim import service

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "usb-charging.json"


def test_example_is_a_valid_design():
    design = json.loads(EXAMPLE.read_text())
    Design.model_validate(design)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("corner,vin_bounds", [
    ("usb100", (4.46, 4.52)),
    ("external-ilim", (3.15, 3.35)),
])
def test_weak_input_changes_battery_current_after_load(corner, vin_bounds):
    design = json.loads(EXAMPLE.read_text())
    result = service.run(design, {"bench": "recover", "corner": corner})
    assert result["status"] == "simulated", result
    traces = {trace["name"]: trace["values"] for trace in result["traces"]}
    times = result["x"]
    def window(name, start, stop):
        values = [value for time, value in zip(times, traces[name], strict=True) if start <= time <= stop]
        assert values
        return values

    before = window("charge", 0.008, 0.009)
    after = window("charge", 0.014, 0.015)
    assert 0.028 < min(before) <= max(before) < 0.032
    assert -0.041 < min(after) <= max(after) < -0.036
    assert 0.033 < min(window("switch_input", 0.014, 0.015))
    assert max(traces["switch_input"]) < 0.035
    assert 4.15 < min(window("vin", 0.008, 0.009)) < 4.52
    assert max(window("pgood", 0.008, 0.009)) < 0.4
    assert vin_bounds[0] < min(window("vin", 0.014, 0.015))
    assert max(window("vin", 0.014, 0.015)) < vin_bounds[1]
    assert max(window("pgood", 0.014, 0.015)) < 0.4
