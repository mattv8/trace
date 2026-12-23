"""Bounded garage/firmware coupling; ngspice is exercised separately."""

import shutil

import pytest

from tracecad.cli import example
from tracecad.lab_garage import GarageSettings
from tracecad.sim.firmware import garage
from tracecad.sim.firmware.esp32 import Esp32Adapter


def guest(scenario):
    events = [
        {"kind": "gpio", "gpio": pin, "at_ns": 0, "level": "Z"}
        for pin in (25, 27, 32)
    ]
    for event in scenario.inputs:
        events.append({"kind": "input", **event.model_dump()})
    if scenario.end_ns > 100:
        events.append({"kind": "gpio", "gpio": 25, "at_ns": 100, "level": 1})
    return sorted(events, key=lambda event: event["at_ns"])


def firmware():
    return Esp32Adapter("tinypico", "b" * 64, inputs={27, 32}, outputs={25}, execute=guest)


def settings():
    return GarageSettings(scenario="door").model_dump()


def vectors(*, dip=False):
    return {
        "time": [0, 0.0005, 0.001],
        "v(3V3)": [3.3, 2.0 if dip else 3.3, 3.3],
        "v(EN)": [3.3, 3.3, 3.3],
        "i(Vloop_door)": [0, 0, 0],
    }


def test_detects_recovered_brownout_between_boundaries(monkeypatch):
    monkeypatch.setattr(garage, "solve_pads", lambda *args: vectors(dip=True))
    result = garage.run_coupled(
        example("garage-controller"), settings(), firmware(),
        duration_s=0.001, step_s=0.001, command_s=0.0005,
    )
    assert result["status"] == "inconclusive"
    assert not result["samples"][-1]["power"]
    assert any("excursion" in text for text in result["limitations"])


def test_rejects_wrong_output_mapping_and_budget():
    design = example("garage-controller")
    mcu = next(item for item in design["components"] if item["ref"] == "U1")
    mcu["pins"]["13"] = "GPIO27"
    with pytest.raises(ValueError, match="mapping"):
        garage.run_coupled(design, settings(), firmware(), duration_s=1, step_s=0.5, command_s=0.1)
    design = example("garage-controller")
    next(item for item in design["components"] if item["ref"] == "K1")["pins"]["1"] = "GND"
    with pytest.raises(ValueError, match="mapping"):
        garage.run_coupled(design, settings(), firmware(), duration_s=1, step_s=0.5, command_s=0.1)
    with pytest.raises(ValueError, match="budget"):
        garage.run_coupled(example("garage-controller"), settings(), firmware(),
                           duration_s=1, step_s=0.001, command_s=0.1)


def test_unknown_boot_never_reaches_solver(monkeypatch):
    calls = []

    def solve(_design, _settings, _corner, events, _stop):
        calls.append(events)
        return vectors()

    class UnknownFirmware:
        target = "tinypico"
        image_sha256 = "b" * 64
        inputs = frozenset({27, 32})
        outputs = frozenset({25})

        def __init__(self):
            self.capabilities = {"pin_feedback", "power_feedback", "reset_feedback"}

        def step_until(self, time_s, _inputs):
            return [{"pin": "25", "time_s": 0, "level": "X"}] if time_s == 0 else []

    monkeypatch.setattr(garage, "solve_pads", solve)
    result = garage.run_coupled(example("garage-controller"), settings(), UnknownFirmware(),
                                duration_s=0.001, step_s=0.001, command_s=0.0005)
    assert result["status"] == "inconclusive"
    assert all(event["level"] != "X" for call in calls for event in call)
    assert any("undriven" in text for text in result["limitations"])


def test_changed_electrical_prefix_is_inconclusive(monkeypatch):
    calls = 0

    def solve(*_args):
        nonlocal calls
        calls += 1
        result = vectors()
        if calls > 1:
            result["v(EN)"][0] = 2.5
        return result

    monkeypatch.setattr(garage, "solve_pads", solve)
    result = garage.run_coupled(example("garage-controller"), settings(), firmware(),
                                duration_s=0.001, step_s=0.001, command_s=0.0005)
    assert result["status"] == "inconclusive"
    assert any("prefix changed" in text for text in result["limitations"])


def test_fixture_command_reaches_guest_after_sample(monkeypatch):
    schedules = []

    def execute(scenario):
        schedules.append(scenario)
        return guest(scenario)

    monkeypatch.setattr(garage, "solve_pads", lambda *_args: vectors())
    adapter = Esp32Adapter("tinypico", "b" * 64, inputs={27, 32}, outputs={25}, execute=execute)
    result = garage.run_coupled(example("garage-controller"), settings(), adapter,
                                duration_s=0.001, step_s=0.0005, command_s=0.0002)
    assert result["samples"][1]["pins"]["27"] == 1
    assert any(event.gpio == 27 and event.level == 1 for event in schedules[-1].inputs)
    assert result["samples"][1]["pins"]["32"] == 0


def test_all_outputs_are_driven_without_fixture_inputs(monkeypatch):
    histories = []

    def solve(_design, _settings, _corner, events, _stop):
        histories.append(events.copy())
        return vectors()

    class Outputs:
        target = "tinypico"
        image_sha256 = "b" * 64
        inputs = frozenset()
        outputs = frozenset({25, 27, 32})

        def __init__(self):
            self.capabilities = {"pin_feedback", "power_feedback", "reset_feedback"}

        def step_until(self, time_s, _inputs):
            if time_s == 0:
                return [{"pin": pin, "time_s": 0, "level": "Z"} for pin in ("25", "27", "32")]
            return [{"pin": "27", "time_s": time_s, "level": 1}]

    monkeypatch.setattr(garage, "solve_pads", solve)
    garage.run_coupled(example("garage-controller"), settings(), Outputs(),
                       duration_s=0.001, step_s=0.001)
    assert histories[-1][-1] == {"pin": "27", "time_s": 0.001, "level": 1}


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_real_ngspice_with_deterministic_guest():
    result = garage.run_coupled(example("garage-controller"), settings(), firmware(),
                                duration_s=0.6, step_s=0.2, command_s=0.1)
    assert len(result["samples"]) == 4
    assert any(event["pin"] == "25" and event["level"] == 1 for event in result["events"])
    assert result["status"] in {"simulated", "inconclusive"}
    assert any("nonqualifying" in text for text in result["limitations"])
