import hashlib
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tracecad.circuits.garage.model import (
    _CHANNELS,
    _INTEGRATION,
    _SCENARIOS,
    CORNERS,
    GARAGE_FIELDS,
    GarageSettings,
    netlist,
    run_garage,
    solve_pads,
)
from tracecad.circuits.garage.parts import ASSUMPTIONS, PARTS
from tracecad.circuits.garage.rmt import pulses
from tracecad.cli import example
from tracecad.cosim import Drive

SCENARIOS = ("startup", "door", "light", "lock", "brownout", "reset", "sweep", "usb", "both", "crash", "decay", "handover")


@pytest.fixture(autouse=True)
def require_ngspice_for_solver_tests(request):
    if request.node.originalname in {
        "test_scenario_options_match_qualification_scenarios",
        "test_no_drive_deck_matches_pre_change_baseline",
        "test_equivalent_drive_deck_matches_capture",
    }:
        return
    if not shutil.which("ngspice"):
        pytest.skip("requires ngspice")


def test_scenario_options_match_qualification_scenarios():
    scenario_field = next(field for field in GARAGE_FIELDS if field["key"] == "scenario")
    assert len(_SCENARIOS) == 13
    assert {value for value, _ in scenario_field["options"]} == set(_SCENARIOS)


def test_observed_pads_preserve_reactivation_after_handover(original_garage):
    events = [{"pin": pin, "time_s": 0, "level": "Z"} for pin in ("25", "27", "32")]
    events += [{"pin": "25", "time_s": t, "level": level}
               for t, level in [(0.5, 1), (0.61, 0), (1.02, 1), (1.06, "Z")]]
    data = solve_pads(original_garage, GarageSettings(scenario="handover").model_dump(),
                      "nominal", events, 1.1)
    assert min(v for t, v in zip(data["time"], data["v(3V3)"], strict=True) if t > 0.5) < 3
    for t, current in zip(data["time"], data["i(Vloop_door)"], strict=True):
        if 0.55 < t < 0.58 or 1.04 < t < 1.05:
            assert current > 0.001
        if 0.8 < t < 1 or t > 1.09:
            assert current < 0.00001


@pytest.mark.parametrize("pin,t,level", [("25", 0, 1), ("25", 0.2, "X"), ("1", 0.2, 0),
                                         ("25", math.nan, 1), ("25", 1.1, "Z"), ("25", 0.1, True)])
def test_pad_solver_rejects_ambiguous_events(pin, t, level):
    events = [{"pin": gpio, "time_s": 0, "level": "Z"} for gpio in ("25", "27", "32")]
    events.append({"pin": pin, "time_s": t, "level": level})
    with pytest.raises(ValueError):
        solve_pads(example("garage-controller"), GarageSettings().model_dump(), "nominal", events, 1)


# Fixed deck hashes reflect delay calibration, current probes, and version reporting.
BASELINE_DECKS = {
    ("startup", "nominal"): ("7d0a9bb5f0b803158097da4884fa1550ef73a01eeb54d182b999a709d780dd73", 0.6),
    ("startup", "low"): ("13251bc2a4d71a1e922ab3c89eb0af0900e46549bbd5581d225b3e0e2d4e1c67", 0.6),
    ("startup", "high"): ("20b93fd08cda19f8ca4586e509f72e58c4fdb58534d126290459a337c4119dee", 0.6),
    ("door", "nominal"): ("aa1e8220bb4e259496bf9bd1727a3eb132dab8b47bc4f7a9f1b697d5fe3f9386", 0.85),
    ("door", "low"): ("61c0cce22021c88ed153469538c8cc3a01427c8639c27fc84b61272c3b103b3d", 0.85),
    ("door", "high"): ("f9e245719c12074957e55f2716042941a24fd31f727dab3542f2a76ba36db1cf", 0.85),
    ("light", "nominal"): ("dfc3a30db55f19ce3beb35ab5c48960564bf045aa8c518edd1c055ea92d1714f", 0.85),
    ("light", "low"): ("f7f2e251b1ea544f19166cb4e43c4179efe1f3926a3078888f6d86891b39bfd9", 0.85),
    ("light", "high"): ("c09113d675359b951b7953e1950dbf922564e1b1c2a63c1cf2f439730af3c36d", 0.85),
    ("lock", "nominal"): ("a3e92efb6e423b6f5ef5a7ebdaf554c579e7d736438ab1272d2421974941f770", 2.8000000000000003),
    ("lock", "low"): ("74210655836d428131989f4f43dc0b87afc6fb40b90607fb7824c6dd43645980", 2.8000000000000003),
    ("lock", "high"): ("94bee3c4467bfe6c7e1b232adee7b743556382954deea153fcd6bd2923888f48", 2.8000000000000003),
    ("brownout", "nominal"): ("ad560108143558be84abd3ed7a2169125a0a9c38369710afb5027e775a616707", 1.3),
    ("brownout", "low"): ("e1424454a66877355800a1f690a29747bf059c17995edcea96e016b61c32d8a5", 1.3),
    ("brownout", "high"): ("1b2fe1cd6963bc8adc4318d230c705b9747976a4024b6603cdfba3114e65c2f2", 1.3),
    ("reset", "nominal"): ("7301653a844aa3a74e7e59f34fb73d68a3e2fad0c86b23fd63bb6fb7c85fea90", 1.3),
    ("reset", "low"): ("7ed56faf3d5df0d07b9fa73b7e6879491d113d38ad57833ae9111f033ffd81f6", 1.3),
    ("reset", "high"): ("b0ef2650b30072a86781f91a68930a1dc72453df12bdda082da8a0019aae06a6", 1.3),
    ("sweep", "nominal"): ("1311ad34f46b257bb7033785e563fa74450e117643b7509ac518abec9888173d", 4.0),
    ("sweep", "low"): ("b4cf6aa9d0eb1d6c94e516756eefb0579d493b0c94ebb81c6079497b31b566e5", 4.0),
    ("sweep", "high"): ("fc5732540febdf2249e3a1152da1f927d9203dee1b8aa87c4c904201797c050d", 4.0),
    ("usb", "nominal"): ("b64294b5e4656a48f1b78d3aacab64365f4ee2d1f8b7d4b605185d6d53b995ff", 0.6),
    ("usb", "low"): ("2b62c01c21e4671b5cef4e0cb3d4f40fddac0807fbb87df4dd04a88cfdee985c", 0.6),
    ("usb", "high"): ("81f30349abbb6c293c940e44c2c49ffc79c285eb34cf57923f190c4928760269", 0.6),
    ("both", "nominal"): ("ca05d434adfdbfa2ec6efe5a4ccc8e6aeb6b1396a883897c84e1e1df00247529", 0.6),
    ("both", "low"): ("ade7474d555abffa3cd7292091d10cfb8b19130ec78500de0bedd76e90f4e994", 0.6),
    ("both", "high"): ("9e03d7752b9b733a3560695e01948323caac4b61c8083e1f9f3ed3115f99334a", 0.6),
    ("crash", "nominal"): ("e478520f7c57db032447311b129d5971e6eba68598d73fc3741d7cc156a6ee45", 1.3),
    ("crash", "low"): ("561a047b872c76aec3ebcefe823c80ebe176e4f9ac4d90554d3495cb2c87dfb4", 1.3),
    ("crash", "high"): ("20d369c8688c9d6c9d9d543b44261f3a00739e17e596c3713aadc51d7a3aa3d4", 1.3),
    ("decay", "nominal"): ("e6dd45f80554a0874a60dc080e6e36b1a48cc8684f63af9520af31bbcdf52461", 0.85),
    ("decay", "low"): ("758d809e76531099647a28420348312b9166abab0c7d8083f1734018398a6498", 0.85),
    ("decay", "high"): ("7e8cf3df994464c3fbedc9465bc2d615c32c1de3bc542b2ff5d31eb69a2c7101", 0.85),
    ("handover", "nominal"): ("60e2d9d628fcd68165e5ec074c693e6e298d581a7a1cfb7534cea01e7ebbc81b", 1.25),
    ("handover", "low"): ("7824bc9abd2793ba7e17694bbc7830f3d0e566341dee66f82bcfc50cfcfbe2b8", 1.25),
    ("handover", "high"): ("e96abb6326b82b0db319bf7b5778c2439d162d99591eb4edc4fe9f6c9f3ab96c", 1.25),
}


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("corner", CORNERS)
def test_no_drive_deck_matches_pre_change_baseline(scenario, corner, original_garage):
    design = original_garage
    settings = GarageSettings(scenario=scenario).model_dump()
    deck, stop = netlist(design, settings, pulses(), corner)
    assert (hashlib.sha256(deck.encode()).hexdigest(), stop) == BASELINE_DECKS[(scenario, corner)]


def command_drive(channel="door", width_ms=250.0, extra=None, limitations=None):
    intervals = {name: [] for name in _CHANNELS}
    intervals[channel] = [(0.5, 0.5 + width_ms / 1000)]
    if extra:
        intervals.update(extra)
    return Drive(intervals=intervals, pulse_ms={channel: width_ms}, limitations=limitations or [])


@pytest.mark.parametrize("channel", _CHANNELS)
@pytest.mark.parametrize("corner", CORNERS)
def test_equivalent_drive_deck_matches_capture(channel, corner):
    design = example("garage-controller")
    settings = GarageSettings(scenario=channel).model_dump()
    widths = pulses()
    drive = command_drive(channel, widths[channel])
    assert netlist(design, settings, widths, corner, drive=drive) == netlist(design, settings, widths, corner)


@pytest.mark.parametrize(("width", "expected"), [(250.0, "pass"), (300.0, "fail")])
def test_driven_command_width_uses_independent_specification(width, expected):
    report = run_garage(example("garage-controller"), GarageSettings(scenario="door").model_dump(),
                        {"door": 1000.0}, drive=command_drive(width_ms=width))
    assert report["status"] == "simulated"
    assert check(report, "Command pulse width") == expected
    if width == 300.0:
        detail = next(item["detail"] for item in report["checks"] if item["name"] == "Command pulse width")
        assert "specification 250 ms" in detail


def test_driven_other_channel_fails_inactive_check():
    drive = command_drive(extra={"light": [(0.55, 0.65)]}, limitations=["trace limitation"])
    report = run_garage(example("garage-controller"), GarageSettings(scenario="door").model_dump(), {}, drive=drive)
    result = next(item for item in report["checks"] if item["name"] == "Inactive outputs")
    assert report["status"] == "simulated"
    assert result["status"] == "fail" and "light contact" in result["detail"]
    assert "trace limitation" in report["limitations"]


def test_drive_runs_long_enough_to_check_late_other_channel():
    drive = command_drive(extra={"light": [(0.9, 1.0)]})
    report = run_garage(example("garage-controller"), GarageSettings(scenario="door").model_dump(), {}, drive=drive)
    result = next(item for item in report["checks"] if item["name"] == "Inactive outputs")
    assert report["status"] == "simulated"
    assert result["status"] == "fail" and "light contact" in result["detail"]


@pytest.mark.parametrize(("intervals", "reason"), [
    ([(0.55, 0.5500005)], "pulse"),
    ([(0.55, 0.6), (0.6000005, 0.65)], "gap"),
    ([(0.7, 0.8), (0.55, 0.6)], "ordered"),
    ([(0.55, 0.7), (0.6, 0.8)], "ordered"),
    ([(0.55, 0.6), (0.6, 0.7)], "ordered"),
])
def test_drive_rejects_unrepresentable_intervals(intervals, reason):
    drive = command_drive(extra={"light": intervals})
    design = example("garage-controller")
    settings = GarageSettings(scenario="door").model_dump()
    with pytest.raises(ValueError, match=reason):
        netlist(design, settings, {}, "nominal", drive=drive)
    report = run_garage(design, settings, {}, drive=drive)
    assert report["status"] == "unavailable" and reason in report["limitations"][0]


def test_drive_accepts_two_separated_secondary_pulses():
    drive = command_drive(extra={"light": [(0.55, 0.6), (0.7, 0.8)]})
    design = example("garage-controller")
    settings = GarageSettings(scenario="door").model_dump()
    deck, _ = netlist(design, settings, {}, "nominal", drive=drive)
    assert "Vcmd_light cmd_light 0 PWL(0 0 0.55 0 0.550001 1 0.6 1 0.600001 0 0.7 0 0.700001 1 0.8 1 0.800001 0" in deck


@pytest.mark.parametrize("intervals", [
    [(1.1, 1.100001001)],
    [(1.0, 1.1), (1.100001001, 1.2)],
])
def test_drive_rejects_timestamps_colliding_after_pwl_formatting(intervals):
    drive = command_drive(extra={"light": intervals})
    design = example("garage-controller")
    settings = GarageSettings(scenario="door").model_dump()
    with pytest.raises(ValueError, match="PWL"):
        netlist(design, settings, {}, "nominal", drive=drive)
    report = run_garage(design, settings, {}, drive=drive)
    assert report["status"] == "unavailable" and "PWL" in report["limitations"][0]


@pytest.mark.parametrize("intervals", [[(59.5, 60.0)], [(60.1, 60.2)]])
def test_drive_rejects_intervals_outside_observation_budget(intervals):
    drive = command_drive(extra={"light": intervals})
    design = example("garage-controller")
    settings = GarageSettings(scenario="door").model_dump()
    with pytest.raises(ValueError, match="observation"):
        netlist(design, settings, {}, "nominal", drive=drive)
    assert run_garage(design, settings, {}, drive=drive)["status"] == "unavailable"


@pytest.mark.parametrize("defect", ["missing", "mismatch", "no_interval", "two_intervals"])
def test_drive_requires_consistent_scenario_width(defect):
    drive = command_drive()
    if defect == "missing":
        drive.pulse_ms.clear()
    elif defect == "mismatch":
        drive.pulse_ms["door"] = 250.05
    elif defect == "no_interval":
        drive.intervals["door"] = []
    else:
        drive.intervals["door"] = [(0.5, 0.75), (0.8, 1.05)]
    design = example("garage-controller")
    settings = GarageSettings(scenario="door").model_dump()
    with pytest.raises(ValueError, match="scenario|width"):
        netlist(design, settings, {}, "nominal", drive=drive)
    assert run_garage(design, settings, {}, drive=drive)["status"] == "unavailable"


@pytest.mark.parametrize(("scenario", "fault"), [("startup", "none"), ("door", "open_led")])
def test_drive_rejects_unsupported_scenarios_and_faults(scenario, fault):
    design = example("garage-controller")
    settings = GarageSettings(scenario=scenario, fault=fault).model_dump()
    drive = command_drive()
    report = run_garage(design, settings, {}, drive=drive)
    assert report["status"] == "unavailable"
    assert any("scenario" in reason or "fault" in reason for reason in report["limitations"])
    with pytest.raises(ValueError, match="scenario|fault"):
        netlist(design, settings, {}, "nominal", drive=drive)


def run(**changes):
    return run_garage(example("garage-controller"), GarageSettings(**changes).model_dump(), pulses())


def trace(report, name):
    return next(item["values"] for item in report["traces"] if item["name"] == name)


def check(report, name):
    return next(item["status"] for item in report["checks"] if item["name"] == name)


@pytest.fixture(scope="module")
def reports():
    return {scenario: run(scenario=scenario) for scenario in SCENARIOS}


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_scenarios_produce_bounded_finite_reports(reports, scenario):
    report = reports[scenario]
    assert (report["status"], report["engine"]) == ("simulated", "ngspice")
    assert 0 < len(report["x"]) <= 1001
    assert all(math.isfinite(value) for value in report["x"])
    assert all(a < b for a, b in zip(report["x"], report["x"][1:]))
    assert all(len(t["values"]) == len(report["x"]) for t in report["traces"])
    assert all(math.isfinite(value) for t in report["traces"] for value in t["values"])
    assert report["checks"] and all(c["status"] == "pass" for c in report["checks"]), report["checks"]
    if scenario == "handover":
        assert check(report, "Handover continuity") == "pass"
    expected = {"Supply rail", "Inactive outputs", "Component stress"}
    if scenario != "sweep":
        expected.add("Reset sequencing")
    if scenario in {"door", "light", "lock"}:
        expected.update({"LED drive margin", "Command pulse width"})
    if scenario in {"brownout", "reset", "crash"}:
        expected.update({"LED drive margin", "Interrupted command"})
    if scenario in {"startup", "usb", "both"}:
        expected.add("Startup")
    if scenario in {"brownout", "usb", "both"}:
        expected.add("Source priority")
    if scenario == "sweep":
        expected.add("Regulation over input")
    if scenario == "decay":
        expected.add("Power-down")
    if scenario == "handover":
        expected.update({"Source handover", "Handover continuity"})
    assert {c["name"] for c in report["checks"]} == expected


@pytest.mark.parametrize("channel", _CHANNELS)
def test_command_contact_width(reports, channel):
    report = reports[channel]
    for other in _CHANNELS:
        assert max(trace(report, f"{other.upper()} contact")) == (other == channel)
    events = [e for e in report["events"] if e["message"].startswith(f"{channel.upper()} contact")]
    assert [e["message"].split()[-1] for e in events] == ["on", "off"]
    assert events[1]["time_ms"] - events[0]["time_ms"] == pytest.approx(pulses()[channel], abs=3)


@pytest.mark.parametrize("fault", ["open_led", "open_fuse"])
def test_faults_never_close_contact(fault):
    report = run(scenario="door", fault=fault)
    assert check(report, "Fault response") == "pass"
    assert all(not any(trace(report, f"{name.upper()} contact")) for name in _CHANNELS)


@pytest.mark.parametrize("scenario", ["brownout", "reset", "crash"])
def test_interrupted_command_does_not_restart(reports, scenario):
    report = reports[scenario]
    assert check(report, "Interrupted command") == "pass"
    assert trace(report, "MCU running")[-1] == 1
    events = [e["message"] for e in report["events"] if e["message"].startswith("DOOR contact")]
    assert events == ["DOOR contact on", "DOOR contact off"]


@pytest.mark.parametrize(("scenario", "selected"), [("usb", 0), ("both", 1)])
def test_source_priority(reports, scenario, selected):
    assert check(reports[scenario], "Source priority") == "pass"
    assert trace(reports[scenario], "BUCK selected")[-1] == selected


def test_sweep_spans_the_accessory_range(reports):
    assert reports["sweep"]["axis"] == "V"
    assert reports["sweep"]["x"][0] < 0.001
    assert reports["sweep"]["x"][-1] == pytest.approx(20)


@pytest.mark.parametrize(("scenario", "stop", "usb"), [("decay", 0.85, False), ("handover", 1.25, True)])
def test_power_transition_stimuli(scenario, stop, usb):
    import tracecad.circuits.garage.model as garage

    settings = GarageSettings(scenario=scenario).model_dump()
    assert garage._duration(scenario, None, {}) == pytest.approx(stop)
    stimulus = garage._stimulus(settings, {}, stop)
    assert (max(value for _, value in stimulus["usb"]) > 0) is usb
    if scenario == "decay":
        assert stimulus["accessory"][-2] == pytest.approx((0.75, 0))
    else:
        assert stimulus["accessory"][-2][0] - 0.6 == pytest.approx(1e-6, rel=1e-6, abs=0)
        assert stimulus["accessory"][-2][1] == 0
    assert all(max(value for _, value in stimulus[name]) == 0 for name in garage._CHANNELS)


def test_power_down_rejects_restart():
    import tracecad.circuits.garage.model as garage

    data = {"time": [0, 0.1, 0.6, 0.7, 0.75, 0.8, 0.85], "v(run)": [0, 1, 1, 0, 1, 0, 0],
            "v(3V3)": [0, 3.3, 3.3, 0, 3.3, 0, 0], "v(ACC_IN)": [0, 20, 20, 7, 0, 0, 0]}
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_power_down([run], {"voltage": 20})["status"] == "fail"


def test_power_down_reports_source_voltage_and_interpolated_exposure():
    import tracecad.circuits.garage.model as garage

    data = {"time": [0, 0.5, 0.6, 0.601, 0.602, 0.85], "v(run)": [1, 1, 1, 1, 0, 0],
            "v(3V3)": [3.3, 3.3, 3.1, 2.9, 2.9, 0]}
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    result = garage._check_power_down([run], {"voltage": 20})
    assert result["status"] == "pass"
    assert "19.800 to 19.800 V" in result["detail"] and "1.00 ms" in result["detail"]


def test_decay_inactive_outputs_rejects_contact_closure():
    import tracecad.circuits.garage.model as garage

    data = {"time": [0, 0.2, 0.6, 0.7, 0.85], "v(run)": [0, 1, 1, 0, 0]}
    for name in garage._CHANNELS:
        data[f"i(Vled_{name})"] = [0] * 5
        data[f"i(Vloop_{name})"] = [0, 0, 0, 1 if name == "door" else 0, 0]
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_inactive([run], {"scenario": "decay", "fault": "none"}, {})["status"] == "fail"


@pytest.mark.parametrize("defect", ["multiple_changes", "not_running", "buck_current"])
def test_handover_rejects_unsafe_transitions(defect):
    import tracecad.circuits.garage.model as garage

    data = {"time": [0, 0.5, 0.6, 0.7, 0.8, 1.2, 1.25], "v(sel)": [1, 1, 1, 0, 0, 0, 0],
            "v(run)": [0, 1, 1, 1, 1, 1, 1], "v(3V3)": [0, 3.3, 3.3, 3.3, 3.3, 3.3, 3.3],
            "i(Vmux1)": [0.1, 0.1, 0.1, 0, 0, 0, 0], "i(Vmux2)": [0, 0, 0, 0.1, 0.1, 0.1, 0.1],
            "i(Vload)": [0.1] * 7}
    if defect == "multiple_changes":
        data["v(sel)"] = [1, 1, 1, 0, 1, 0, 0]
    elif defect == "not_running":
        data["v(run)"][-1] = 0
    else:
        data["i(Vmux1)"][-1] = 0.002
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_handover([run])["status"] == "fail"


def test_handover_accepts_ride_through():
    import tracecad.circuits.garage.model as garage

    data = {"time": [0, 0.5, 0.6, 0.7, 1.2, 1.25], "v(sel)": [1, 1, 1, 0, 0, 0],
            "v(run)": [1] * 6, "v(3V3)": [3.3] * 6, "i(Vmux1)": [0.1, 0.1, 0.1, 0, 0, 0],
            "i(Vmux2)": [0, 0, 0, 0.1, 0.1, 0.1], "i(Vload)": [0.1] * 6}
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    result = garage._check_handover([run])
    assert result["status"] == "pass" and "rode through" in result["detail"]


def test_handover_continuity_rejects_a_transient_rail_dip():
    import tracecad.circuits.garage.model as garage

    data = {"time": [0, 0.6, 0.7, 0.8, 1.25], "v(3V3)": [3.3, 3.3, 2.9, 3.3, 3.3],
            "v(EN)": [3.3] * 5, "v(run)": [1] * 5}
    run = garage._Run("low", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1, "enable_high": 0.75})
    result = garage._check_handover_continuity([run])
    assert result["status"] == "fail"
    assert "low" in result["detail"] and "2.900" in result["detail"]


@pytest.mark.parametrize(("vector", "value"), [("v(3V3)", 3.61), ("v(EN)", 2.0), ("v(run)", 0.0)])
def test_handover_continuity_rejects_any_invalid_sample(vector, value):
    import tracecad.circuits.garage.model as garage

    data = {"time": [0, 0.6, 0.7, 0.8, 1.25], "v(3V3)": [3.3] * 5,
            "v(EN)": [3.3] * 5, "v(run)": [1] * 5}
    data[vector][2] = value
    run = garage._Run("test", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1, "enable_high": 0.75})
    assert garage._check_handover_continuity([run])["status"] == "fail"


def test_netlist_accepts_resolved_parameters():
    import tracecad.circuits.garage.model as garage

    design = example("garage-controller")
    settings = GarageSettings().model_dump()
    parameters = garage._parameters(design, settings, "nominal")
    parameters["source_r"] = 123
    deck, _ = netlist(design, settings, pulses(), "nominal", parameters=parameters)
    assert "Racc acc_src ACC_IN 123" in deck


def test_delays_use_the_actual_rising_schmitt_threshold():
    import re

    import tracecad.circuits.garage.model as garage

    design = example("garage-controller")
    settings = GarageSettings().model_dump()
    params = garage._parameters(design, settings, "nominal")
    deck, _ = netlist(design, settings, pulses(), "nominal")
    for source, key in (("Bsvt", "supervisor_delay"), ("Bboot", "boot")):
        line = next(line for line in deck.splitlines() if line.startswith(source + " "))
        tau = float(re.search(r"\*\(1 - v\(\w+\)\)/([\deE+.-]+)", line).group(1))
        assert 1 - math.exp(-params[key] / tau) == pytest.approx(0.55, abs=1e-8)


def test_full_resolution_vectors_include_contact_and_converter_currents():
    import tracecad.circuits.garage.model as garage

    design = example("garage-controller")
    settings = GarageSettings(scenario="door").model_dump()
    deck, stop = netlist(design, settings, pulses(), "nominal")
    data = garage.solve(deck, stop)
    for key in ("v(ACC_IN)", "v(BUCK_3V3)", "v(USB_3V3)", "v(EN)", "v(3V3)",
                "i(Vbuckin)", "i(Vl1)", "i(Vldo)", "v(DOOR_A,DOOR_B)", "i(Vloop_door)",
                "v(gpio_door)", "v(LIGHT_A,LIGHT_B)", "i(Vloop_light)", "v(gpio_light)",
                "v(LOCK_A,LOCK_B)", "i(Vloop_lock)", "v(gpio_lock)"):
        assert len(data[key]) == len(data["time"])


@pytest.mark.parametrize("voltage,load_ma", [(20, 100), (12, 500), (20, 500), (30, 500)])
def test_handover_command_exercises_door_during_transfer(voltage, load_ma):
    report = run(scenario="handover_command", voltage=voltage, load_ma=load_ma)
    assert report["status"] == "simulated"
    assert check(report, "Source handover") == "pass"
    assert check(report, "Supply rail") == "pass"
    assert check(report, "Handover continuity") == "pass"
    assert any(event["message"] == "DOOR contact on" and event["time_ms"] < 600 for event in report["events"])
    assert any(event["message"] == "DOOR contact off" and event["time_ms"] >= 600 for event in report["events"])
    assert check(report, "Command pulse width") == "pass"


@pytest.mark.parametrize("corner,trip", [("low", 4.50093), ("nominal", 4.67739), ("high", 4.85897)])
def test_usb_trip_extremes_include_late_trip_on_weak_rail(corner, trip):
    import tracecad.circuits.garage.model as garage

    parameters = garage._parameters(example("garage-controller"), GarageSettings().model_dump(), corner)
    r = parameters["r"]
    threshold = parameters["sense_threshold"] * (1 + r["R12"] / r["R13"] + r["R12"] / r["R15"])
    assert threshold == pytest.approx(trip, abs=1e-5)


@pytest.mark.parametrize("load_ma", [100, 500])
def test_gradual_accessory_loss_during_command(load_ma):
    import tracecad.circuits.garage.model as garage

    settings = GarageSettings(scenario="handover_command", voltage=12, load_ma=load_ma).model_dump()
    drive = pulses()
    stop = garage._duration("handover_command", "door", drive)
    stimulus = garage._stimulus(settings, drive, stop)
    stimulus["accessory"][3] = (0.75, 0.0)  # 150 ms ramp instead of an abrupt disconnect.
    for corner in CORNERS:
        parameters = garage._parameters(example("garage-controller"), settings, corner)
        data = garage.solve(garage._deck(settings, parameters, stimulus, stop), stop)
        checks = garage._checks([garage._Run(corner, data, parameters)], settings, drive)
        assert all(item["status"] == "pass" for item in checks), checks


@pytest.mark.parametrize("returning", [False, True], ids=["loss", "usb-first-return"])
def test_heavy_command_at_twice_typical_switching_time(returning):
    import tracecad.circuits.garage.model as garage

    settings = GarageSettings(scenario="handover_command", voltage=30, load_ma=500).model_dump()
    drive = pulses()
    stop = garage._duration("handover_command", "door", drive)
    stimulus = garage._stimulus(settings, drive, stop)
    if returning:
        stimulus["accessory"] = [(0, 0), (0.6, 0), (0.600001, 30), (stop + 1, 30)]
    parameters = garage._parameters(example("garage-controller"), settings, "low")
    parameters["mux_switchover"] *= 2
    data = garage.solve(garage._deck(settings, parameters, stimulus, stop), stop)
    run = garage._Run("low", data, parameters)
    checks = {item["name"]: item for item in garage._checks([run], settings, drive)}
    for name in ("Supply rail", "Handover continuity", "Command pulse width", "Component stress"):
        assert checks[name]["status"] == "pass", checks[name]
    if returning:
        transitions = garage._crossings(run.time, data["v(sel)"], 0.5)
        assert len(transitions) == 1 and transitions[0][0] > 0.6 and transitions[0][1]
        assert data["i(Vmux1)"][-1] > 0.49
        assert abs(data["i(Vmux2)"][-1]) < garage._MUX_LEAK_A
    else:
        assert checks["Source handover"]["status"] == "pass"


def test_report_records_actual_solver_per_corner_and_scenario_limits(reports):
    report = reports["sweep"]
    assert set(report["solver"]) == set(CORNERS)
    for info in report["solver"].values():
        assert info["version"].startswith("ngspice-")
        assert info["method"] in _INTEGRATION
    assert any("sweep" in item.lower() and "delay" in item.lower() for item in report["limitations"])
    assert not any("crash is modelled" in item.lower() for item in report["limitations"])


def test_retry_records_the_method_that_actually_succeeded(monkeypatch):
    import time

    import tracecad.circuits.garage.model as garage

    decks = []

    def solve_with_retry(deck, stop, timeout):
        decks.append(deck)
        if len(decks) == 1:
            raise garage.LabUnavailable("first method failed")
        return {"time": [0.0, stop]}

    monkeypatch.setattr(garage, "solve", solve_with_retry)
    data = garage._solve_robustly("method=gear", 1.0, time.monotonic() + 10)
    assert decks == list(_INTEGRATION)
    assert data.method == _INTEGRATION[1]


def test_handover_checks_current_at_settling_window_boundary():
    import tracecad.circuits.garage.model as garage

    data = {"time": [0, 0.5, 0.6, 0.7, 1.19, 1.25], "v(sel)": [1, 1, 1, 0, 0, 0],
            "v(run)": [1] * 6, "v(3V3)": [3.3] * 6, "i(Vmux1)": [0.1, 0.1, 0.1, 0, 0.01, 0],
            "i(Vmux2)": [0, 0, 0, 0.1, 0.1, 0.1], "i(Vload)": [0.1] * 6}
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_handover([run])["status"] == "fail"


@pytest.mark.parametrize(("scenario", "check_name"), [("decay", "Power-down"), ("handover", "Source handover")])
def test_power_transitions_pass_real_solver(reports, scenario, check_name):
    report = reports[scenario]
    assert report["status"] == "simulated"
    assert check(report, check_name) == "pass"
    assert all(item["status"] == "pass" for item in report["checks"]
               if item["name"] != "Handover continuity")


@pytest.mark.parametrize("coverage", ["short_range", "late_start", "early_end"])
def test_sweep_rejects_uncovered_regulation_window(coverage):
    import tracecad.circuits.garage.model as garage

    required = garage.PARTS["LMR36510A"]["uvlo_rising"].max + 1.0
    voltage = required + (0.5 if coverage == "short_range" else 2.0)
    start = required / voltage * garage._SWEEP_S
    times = {
        "short_range": [0, start - 0.01],
        "late_start": [start + 0.01, garage._SWEEP_S],
        "early_end": [start, garage._SWEEP_S - 0.01],
    }[coverage]
    data = {"time": times, "v(3V3)": [3.3, 3.3], "v(run)": [1, 1]}
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_sweep([run], {"voltage": voltage})["status"] == "fail"


def test_sweep_first_window_sample_must_be_within_one_step():
    import tracecad.circuits.garage.model as garage

    required = garage.PARTS["LMR36510A"]["uvlo_rising"].max + 1.0
    voltage = required + 2
    start = required / voltage * garage._SWEEP_S
    data = {"time": [start + 0.001005, garage._SWEEP_S], "v(3V3)": [3.3, 3.3], "v(run)": [1, 1]}
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_sweep([run], {"voltage": voltage})["status"] == "fail"


@pytest.mark.parametrize(("rail", "state"), [(2.975, 1.0), (3.3, 0.0)])
def test_sweep_checks_interpolated_window_start(rail, state):
    import tracecad.circuits.garage.model as garage

    required = garage.PARTS["LMR36510A"]["uvlo_rising"].max + 1.0
    voltage = required + 2
    start = required / voltage * garage._SWEEP_S
    data = {"time": [start - 0.0005, start + 0.0005, garage._SWEEP_S],
            "v(3V3)": [2 * rail - 3.3, 3.3, 3.3], "v(run)": [2 * state - 1, 1, 1]}
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_sweep([run], {"voltage": voltage})["status"] == "fail"


def test_sweep_rejects_unbracketed_window_start():
    import tracecad.circuits.garage.model as garage

    required = garage.PARTS["LMR36510A"]["uvlo_rising"].max + 1.0
    voltage = required + 2
    start = required / voltage * garage._SWEEP_S
    data = {"time": [start + 0.0005, garage._SWEEP_S], "v(3V3)": [3.3, 3.3], "v(run)": [1, 1]}
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_sweep([run], {"voltage": voltage})["status"] == "fail"


@pytest.mark.parametrize("width", [0, 300])
def test_bad_capture_fails_width(width):
    report = run_garage(example("garage-controller"), GarageSettings(scenario="door").model_dump(),
                        pulses() | {"door": width})
    assert check(report, "Command pulse width") == "fail"


def test_low_voltage_fails_supply(monkeypatch):
    import tracecad.circuits.garage.model as garage

    monkeypatch.setattr(garage, "_TIMEOUT_S", garage._BUDGET_S)
    assert check(run(voltage=4), "Supply rail") == "fail"


def test_wide_tolerance_fails():
    report = run(tolerance_pct=5)
    assert any(c["name"] in {"Supply rail", "Startup"} and c["status"] == "fail" for c in report["checks"])


def test_high_led_resistance_fails_drive_margin():
    design = example("garage-controller")
    next(part for part in design["components"] if part["ref"] == "R1")["value"] = "2.2k"
    report = run_garage(design, GarageSettings(scenario="door").model_dump(), pulses())
    assert check(report, "LED drive margin") == "fail"


@pytest.mark.parametrize("failure", ["missing", "timeout", "timestep", "aborted", "error", "truncated", "nonfinite",
                                     "wrong_header", "late_start", "negative_start", "oversized_gap"])
def test_solver_failures_are_unavailable(monkeypatch, failure):
    import tracecad.circuits.garage.model as garage

    if failure == "missing":
        monkeypatch.setattr(garage.shutil, "which", lambda _: None)
    else:
        monkeypatch.setattr(garage.shutil, "which", lambda _: "/ngspice")

        def fake_run(*args, **kwargs):
            if failure == "timeout":
                raise subprocess.TimeoutExpired("ngspice", 1)
            if failure in {"timestep", "aborted", "error", "wrong_header", "late_start", "negative_start", "oversized_gap"}:
                names = ["time", *garage._VECTORS]
                if failure == "wrong_header":
                    names[1], names[2] = names[2], names[1]
                tran = re.search(r"(?m)^tran\s+\S+\s+(\S+)\s+\S+\s+(\S+)", kwargs["input"])
                stop, step = map(float, tran.groups())
                intervals = math.ceil(stop / step)
                times = [stop * i / intervals for i in range(intervals + 1)]
                if failure == "late_start":
                    times = [t for t in times if t > stop * 0.001]
                elif failure == "negative_start":
                    times.insert(0, -step / 2)
                elif failure == "oversized_gap":
                    del times[len(times) // 2]
                rows = [" ".join(names)] + [f"{t} " + "0 " * len(garage._VECTORS) for t in times]
                Path(kwargs["cwd"], "out.txt").write_text("\n".join(rows))
            if failure in {"truncated", "nonfinite"}:
                rows = [" ".join(["time", *garage._VECTORS])]
                if failure == "nonfinite":
                    tran = re.search(r"(?m)^tran\s+\S+\s+(\S+)\s+\S+\s+(\S+)", kwargs["input"])
                    stop, step = map(float, tran.groups())
                    intervals = math.ceil(stop / step)
                    rows += [f"{stop * i / intervals} " + ("nan " if i == 0 else "0 ")
                             + "0 " * (len(garage._VECTORS) - 1) for i in range(intervals + 1)]
                else:
                    tran = re.search(r"(?m)^tran\s+\S+\s+(\S+)\s+\S+\s+(\S+)", kwargs["input"])
                    step = float(tran.group(2))
                    rows += [f"{i * step} " + "0 " * len(garage._VECTORS) for i in range(9)]
                Path(kwargs["cwd"], "out.txt").write_text("\n".join(rows))
            stdout = {"timestep": "Timestep too small", "aborted": "aborted", "error": "Error: solver failed"}
            kwargs["stdout"].write(stdout.get(failure, "").encode())
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(garage.subprocess, "run", fake_run)
    report = run()
    assert (report["status"], report["engine"], report["checks"]) == ("unavailable", "none", [])


def test_solver_rejects_first_row_later_than_maximum_step(monkeypatch):
    import tracecad.circuits.garage.model as garage

    monkeypatch.setattr(garage.shutil, "which", lambda _: "/ngspice")

    def fake_run(*args, **kwargs):
        times = [i * 0.0005 for i in range(4, 5601)]
        rows = [" ".join(["time", *garage._VECTORS])]
        rows += [f"{t} " + "0 " * len(garage._VECTORS) for t in times]
        Path(kwargs["cwd"], "out.txt").write_text("\n".join(rows))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(garage.subprocess, "run", fake_run)
    with pytest.raises(garage.LabUnavailable, match="whole run"):
        garage.solve("tran 0.00005 2.8 0 0.0005 uic", 2.8)


@pytest.mark.parametrize("defect", ["truncated", "nonfinite", "too_few_rows"])
def test_solver_rejects_incomplete_vectors(monkeypatch, defect):
    import tracecad.circuits.garage.model as garage

    monkeypatch.setattr(garage.shutil, "which", lambda _: "/ngspice")

    def fake_run(*args, **kwargs):
        rows = [" ".join(["time", *garage._VECTORS])]
        for i in range(9 if defect == "too_few_rows" else 11):
            values = ["0"] * len(garage._VECTORS)
            if i == 0 and defect == "truncated":
                values.pop()
            if i == 0 and defect == "nonfinite":
                values[0] = "nan"
            rows.append(" ".join([str(i / 10), *values]))
        Path(kwargs["cwd"], "out.txt").write_text("\n".join(rows))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(garage.subprocess, "run", fake_run)
    with pytest.raises(garage.LabUnavailable, match="incomplete data"):
        garage.solve("tran 0.01 1 0 0.1 uic", 1)


def test_retry_uses_backward_euler(monkeypatch):
    import tracecad.circuits.garage.model as garage

    attempts = []

    def fake_solve(deck, stop, timeout):
        attempts.append(deck)
        if len(attempts) == 1:
            raise garage.LabUnavailable("failed")
        return {}

    monkeypatch.setattr(garage, "solve", fake_solve)
    assert garage._solve_robustly(_INTEGRATION[0], 1, garage.time.monotonic() + 30) == {}
    assert attempts == list(_INTEGRATION)


def test_singular_matrix_warning_is_nonfatal(monkeypatch):
    import tracecad.circuits.garage.model as garage

    monkeypatch.setattr(garage.shutil, "which", lambda _: "/ngspice")

    def fake_run(*args, **kwargs):
        rows = [" ".join(["time", *garage._VECTORS])] + [f"{i / 10} " + "0 " * len(garage._VECTORS) for i in range(11)]
        Path(kwargs["cwd"], "out.txt").write_text("\n".join(rows))
        kwargs["stdout"].write(b"Warning: singular matrix")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(garage.subprocess, "run", fake_run)
    assert garage.solve("tran 0.01 1 0 0.1 uic", 1)["time"][-1] == 1


def test_sources_assumptions_and_decks(reports):
    assert all(limit.source and "https://" in limit.source for part in PARTS.values() for limit in part.values())
    limitations = " ".join(reports["startup"]["limitations"])
    for name, assumption in ASSUMPTIONS.items():
        assert assumption.rationale
        assert name.replace("_", " ") in limitations
    for corner in CORNERS:
        deck, _ = netlist(example("garage-controller"), GarageSettings().model_dump(), pulses(), corner)
        assert not any(line.startswith("S") for line in deck.splitlines())
        assert "limit(" not in deck.lower()
        assert " u(" not in deck.lower()


def test_exhausted_time_budget_is_unavailable(monkeypatch):
    import tracecad.circuits.garage.model as garage

    monkeypatch.setattr(garage, "_BUDGET_S", 0)
    report = run()
    assert (report["status"], report["checks"]) == ("unavailable", [])


def _write_fake_ngspice(directory: Path, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "fake_ngspice.py"
    script.write_text(body, encoding="utf-8")
    launcher = directory / "ngspice"
    launcher.write_text(
        f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -I -S {shlex.quote(str(script))} \"$@\"\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    return launcher


def _process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    status = Path(f"/proc/{pid}/status")
    if status.exists():
        try:
            text = status.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        if re.search(r"(?m)^State:\s+Z\b", text):
            return False
    return True


def test_solve_enforces_kernel_cpu_and_file_size_rlimits(monkeypatch, tmp_path):
    import tracecad.circuits.garage.model as garage

    record_path = tmp_path / "rlimits.json"
    rows = [" ".join(["time", *garage._VECTORS])] + [
        f"{index / 10} " + "0 " * len(garage._VECTORS) for index in range(11)
    ]
    payload_path = tmp_path / "valid_out.txt"
    payload_path.write_text("\n".join(rows) + "\n", encoding="ascii")
    fake_ngspice = _write_fake_ngspice(
        tmp_path / "probe",
        "import json, resource, sys\n"
        "sys.stdin.read()\n"
        f"with open({str(record_path)!r}, 'w', encoding='utf-8') as handle:\n"
        "    json.dump({\n"
        "        'argv': sys.argv[1:],\n"
        "        'cpu': list(resource.getrlimit(resource.RLIMIT_CPU)),\n"
        "        'fsize': list(resource.getrlimit(resource.RLIMIT_FSIZE)),\n"
        "    }, handle)\n"
        "sys.stdout.write('** ngspice-47 : Circuit level simulation program\\n')\n"
        f"with open({str(payload_path)!r}, 'rb') as src, open('out.txt', 'wb') as dst:\n"
        "    dst.write(src.read())\n",
    )
    monkeypatch.setattr(garage.shutil, "which", lambda name: str(fake_ngspice) if name == "ngspice" else None)

    expected_fsize = [512 * 1024 * 1024 + 1, 512 * 1024 * 1024 + 1]
    assert garage._MAX_OUTPUT_BYTES == 512 * 1024 * 1024
    assert garage._MAX_DIAGNOSTIC_BYTES == 1024 * 1024

    default_run = garage.solve("tran 0.01 1 0 0.1 uic", 1.0)
    recorded = json.loads(record_path.read_text(encoding="utf-8"))
    assert recorded == {"argv": ["-n", "-b"], "cpu": [12, 13], "fsize": expected_fsize}
    assert default_run.version == "ngspice-47"
    assert default_run["time"][-1] == 1.0

    extended_run = garage.solve("tran 0.01 1 0 0.1 uic", 1.0, timeout=120.0)
    recorded = json.loads(record_path.read_text(encoding="utf-8"))
    assert recorded == {"argv": ["-n", "-b"], "cpu": [120, 121], "fsize": expected_fsize}
    assert extended_run["time"][-1] == 1.0


def test_solve_rejects_invalid_timeout_and_oversized_output_fail_closed(monkeypatch, tmp_path):
    import tracecad.circuits.garage.model as garage

    spawned = []
    real_run = garage.subprocess.run
    monkeypatch.setattr(garage.subprocess, "run", lambda *args, **kwargs: spawned.append((args, kwargs)))
    for invalid in (0, 0.0, -1, -0.5, math.inf, -math.inf, math.nan, True, False, "12", None):
        with pytest.raises(garage.LabUnavailable, match="invalid solver time limit"):
            garage.solve("tran 0.01 1 0 0.1 uic", 1.0, timeout=invalid)
    assert spawned == []
    monkeypatch.setattr(garage.subprocess, "run", real_run)

    read_targets = []
    real_read_text = Path.read_text

    def tracked_read_text(self, *args, **kwargs):
        if self.name in {"out.txt", "diagnostic.log"}:
            read_targets.append(self.name)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", tracked_read_text)

    monkeypatch.setattr(garage, "_MAX_OUTPUT_BYTES", 4096)
    oversized_out = _write_fake_ngspice(
        tmp_path / "out_sigxfsz",
        "import sys\n"
        "sys.stdin.read()\n"
        "with open('out.txt', 'wb') as handle:\n"
        "    handle.write(b'0' * 8192)\n",
    )
    monkeypatch.setattr(garage.shutil, "which", lambda name: str(oversized_out) if name == "ngspice" else None)
    with pytest.raises(garage.LabUnavailable, match="failed or timed out"):
        garage.solve("tran 0.01 1 0 0.1 uic", 1.0)
    assert "out.txt" not in read_targets

    ignored_sigxfsz = _write_fake_ngspice(
        tmp_path / "out_efbig",
        "import signal, sys\n"
        "signal.signal(signal.SIGXFSZ, signal.SIG_IGN)\n"
        "sys.stdin.read()\n"
        "try:\n"
        "    with open('out.txt', 'wb') as handle:\n"
        "        handle.write(b'0' * 8192)\n"
        "except OSError:\n"
        "    pass\n",
    )
    monkeypatch.setattr(garage.shutil, "which", lambda name: str(ignored_sigxfsz) if name == "ngspice" else None)
    read_targets.clear()
    with pytest.raises(garage.LabUnavailable, match="failed or timed out"):
        garage.solve("tran 0.01 1 0 0.1 uic", 1.0)
    assert "out.txt" not in read_targets

    monkeypatch.setattr(garage, "_MAX_OUTPUT_BYTES", 65536)
    monkeypatch.setattr(garage, "_MAX_DIAGNOSTIC_BYTES", 1024)
    oversized_diag = _write_fake_ngspice(
        tmp_path / "diag_oversized",
        "import sys\n"
        "sys.stdin.read()\n"
        "sys.stdout.write('x' * 2048)\n"
        "sys.stdout.flush()\n",
    )
    monkeypatch.setattr(garage.shutil, "which", lambda name: str(oversized_diag) if name == "ngspice" else None)
    read_targets.clear()
    with pytest.raises(garage.LabUnavailable, match="failed or timed out"):
        garage.solve("tran 0.01 1 0 0.1 uic", 1.0)
    assert read_targets == []


def test_sigkilled_caller_leaves_no_unbounded_ngspice_orphan(tmp_path):
    import time

    pid_file = tmp_path / "solver.pid"
    fake_ngspice = _write_fake_ngspice(
        tmp_path / "spinner",
        "import os, sys\n"
        "sys.stdin.read()\n"
        f"tmp = {str(pid_file) + '.tmp'!r}\n"
        f"dst = {str(pid_file)!r}\n"
        "with open(tmp, 'w', encoding='ascii') as handle:\n"
        "    handle.write(str(os.getpid()))\n"
        "os.replace(tmp, dst)\n"
        "while True:\n"
        "    pass\n",
    )
    repo_root = Path(__file__).resolve().parents[1]
    caller_tmp = tmp_path / "caller_tmp"
    caller_tmp.mkdir()
    wait_limit_s = 30.0
    caller_code = (
        "import tracecad.circuits.garage.model as garage\n"
        f"garage.shutil.which = lambda name: {str(fake_ngspice)!r} if name == 'ngspice' else None\n"
        "_run = garage.subprocess.run\n"
        f"garage.subprocess.run = lambda *a, **kw: _run(*a, **{{**kw, 'timeout': {wait_limit_s}}})\n"
        "garage.solve('tran 0.01 1 0 0.1 uic', 1.0, timeout=1.0)\n"
    )
    caller = subprocess.Popen(
        [sys.executable, "-c", caller_code],
        cwd=str(repo_root),
        env={**os.environ, "TMPDIR": str(caller_tmp), "PYTHONDONTWRITEBYTECODE": "1"},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    solver_pid = None
    try:
        appear_deadline = time.monotonic() + wait_limit_s
        while not pid_file.exists():
            assert caller.poll() is None, "caller exited before solver wrote its PID"
            assert time.monotonic() < appear_deadline, "timed out waiting for solver PID file"
            time.sleep(0.005)
        solver_pid = int(pid_file.read_text(encoding="ascii").strip())
        assert solver_pid != caller.pid
        os.kill(caller.pid, signal.SIGKILL)
        caller.wait(timeout=wait_limit_s)
        assert caller.returncode == -signal.SIGKILL

        # RLIMIT_CPU counts processor time; VM stalls and piped crash handlers (apport waits up to 30 s on its lock) add wall time.
        orphan_limit_s = 60.0
        kill_started = time.monotonic()
        orphan_deadline = kill_started + orphan_limit_s
        while _process_alive(solver_pid) and time.monotonic() < orphan_deadline:
            time.sleep(0.02)
        elapsed = time.monotonic() - kill_started
        assert not _process_alive(solver_pid), f"orphaned solver PID {solver_pid} survived {elapsed:.2f}s"
    finally:
        if caller.poll() is None:
            caller.kill()
            caller.wait(timeout=wait_limit_s)
        if solver_pid is not None and _process_alive(solver_pid):
            try:
                os.kill(solver_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.fixture(scope="module")
def brownout():
    import tracecad.circuits.garage.model as garage

    design, settings = example("garage-controller"), GarageSettings(scenario="brownout").model_dump()
    deck, stop = netlist(design, settings, pulses(), "nominal")
    return settings, garage._Run("nominal", garage.solve(deck, stop), garage._parameters(design, settings, "nominal"))


def altered(run, vector, change):
    import tracecad.circuits.garage.model as garage

    data = {name: list(values) for name, values in run.data.items()}
    data[vector] = [change(moment, value) for moment, value in zip(run.time, data[vector], strict=True)]
    return garage._Run(run.corner, data, run.p)


@pytest.fixture(scope="module", params=["decay", "handover"])
def power_transition(request):
    import tracecad.circuits.garage.model as garage

    design, settings = example("garage-controller"), GarageSettings(scenario=request.param).model_dump()
    deck, stop = netlist(design, settings, pulses(), "nominal")
    return settings, garage._Run("nominal", garage.solve(deck, stop), garage._parameters(design, settings, "nominal"))


def test_power_transition_rejects_mcu_first_boot_after_disturbance(power_transition):
    import tracecad.circuits.garage.model as garage

    settings, run = power_transition
    check_transition = (lambda item: garage._check_power_down([item], settings)) if settings["scenario"] == "decay" else (
        lambda item: garage._check_handover([item]))
    assert check_transition(run)["status"] == "pass"
    late_boot = 0.65 if settings["scenario"] == "decay" else 0.95
    changed = altered(run, "v(run)", lambda moment, value: 0.0 if moment < late_boot else value)
    result = check_transition(changed)
    assert result["status"] == "fail"
    assert "not running before" in result["detail"]


@pytest.mark.parametrize(("vector", "window", "value"), [
    ("i(Vmux1)", "before", 0.0),
    ("i(Vmux1)", "before", -0.1),
    ("i(Vmux2)", "before", 0.002),
    ("i(Vmux2)", "after", 0.0),
])
@pytest.mark.parametrize("power_transition", ["handover"], indirect=True)
def test_handover_requires_actual_path_currents(power_transition, vector, window, value):
    import tracecad.circuits.garage.model as garage

    _, run = power_transition
    assert garage._check_handover([run])["status"] == "pass"
    changed = altered(run, vector, lambda moment, old: value if (
        0.55 <= moment <= 0.6 if window == "before" else moment >= run.time[-1] - 0.05) else old)
    assert garage._check_handover([changed])["status"] == "fail"


@pytest.mark.parametrize(("window", "factor"), [
    ("before", 0.0), ("before", 0.5), ("after", 0.0), ("after", 0.5),
])
@pytest.mark.parametrize("power_transition", ["handover"], indirect=True)
def test_handover_rejects_selected_path_below_measured_load(power_transition, window, factor):
    import tracecad.circuits.garage.model as garage

    _, run = power_transition
    assert garage._check_handover([run])["status"] == "pass"
    vector = "i(Vmux1)" if window == "before" else "i(Vmux2)"
    data = {name: list(values) for name, values in run.data.items()}
    data[vector] = [
        (0.0011 if factor == 0 else load * factor)
        if (0.55 <= moment <= 0.6 if window == "before" else moment >= run.time[-1] - 0.05) else value
        for moment, value, load in zip(run.time, data[vector], data["i(Vload)"], strict=True)
    ]
    changed = garage._Run(run.corner, data, run.p)
    assert garage._check_handover([changed])["status"] == "fail"


@pytest.mark.parametrize("power_transition", ["handover"], indirect=True)
def test_handover_rejects_both_paths_capped_at_1_1ma(power_transition):
    import tracecad.circuits.garage.model as garage

    _, run = power_transition
    capped = altered(run, "i(Vmux1)", lambda _, value: min(value, 0.0011))
    capped = altered(capped, "i(Vmux2)", lambda _, value: min(value, 0.0011))
    assert garage._check_handover([capped])["status"] == "fail"


@pytest.mark.parametrize("window", ["before", "after"])
@pytest.mark.parametrize("power_transition", ["handover"], indirect=True)
def test_handover_rejects_insufficient_measured_load(power_transition, window):
    import tracecad.circuits.garage.model as garage

    _, run = power_transition
    changed = altered(run, "i(Vload)", lambda moment, value: garage._MUX_LEAK_A if (
        0.55 <= moment <= 0.6 if window == "before" else moment >= run.time[-1] - 0.05) else value)
    vector = "i(Vmux1)" if window == "before" else "i(Vmux2)"
    changed = altered(changed, vector, lambda moment, value: 0.0011 if (
        0.55 <= moment <= 0.6 if window == "before" else moment >= run.time[-1] - 0.05) else value)
    result = garage._check_handover([changed])
    assert result["status"] == "fail"
    assert "load current too small to verify the supply path" in result["detail"]


@pytest.mark.parametrize("load_ma", [0, 100, 500])
def test_handover_real_solver_passes_with_load(reports, load_ma):
    report = reports["handover"] if load_ma == 100 else run(scenario="handover", load_ma=load_ma)
    assert report["status"] == "simulated"
    assert check(report, "Source handover") == "pass"
    assert all(item["status"] == "pass" for item in report["checks"]), report["checks"]


def test_brief_enable_pulse_after_rail_rise_fails_sequencing(brownout):
    import tracecad.circuits.garage.model as garage

    settings, run = brownout
    assert garage._check_sequencing([run], settings)["status"] == "pass"
    rise = next(moment for moment, rising in garage._crossings(run.time, run.data["v(3V3)"], 3.0) if rising)
    pulsed = altered(run, "v(EN)", lambda moment, value: 3.3 if rise + 5e-6 <= moment <= rise + 2e-5 else value)
    assert any(rise + 5e-6 <= moment <= rise + 2e-5 for moment in run.time)
    assert garage._check_sequencing([pulsed], settings)["status"] == "fail"


def test_contact_that_opens_before_the_disturbance_fails_interruption(brownout):
    import tracecad.circuits.garage.model as garage

    _, run = brownout
    assert garage._check_interrupted([run], "door")["status"] == "pass"
    early = altered(run, "i(Vloop_door)", lambda moment, value: 0.0 if moment > 0.55 else value)
    assert garage._check_interrupted([early], "door")["status"] == "fail"


def test_running_below_the_supply_minimum_fails_the_rail(brownout):
    import tracecad.circuits.garage.model as garage

    settings, run = brownout
    assert garage._check_rail([run], settings)["status"] == "pass"
    sagging = altered(run, "v(3V3)", lambda moment, value: 2.9 if 0.52 <= moment <= 0.53 else value)
    assert garage._check_rail([sagging], settings)["status"] == "fail"


@pytest.mark.parametrize(("rail", "running", "fault"), [
    ([3.1, 2.9, 2.9], [1.0, 1.0, 0.001], "open_fuse"),
    ([2.8, 2.8, 2.8], [0.0, 0.0, 1.0], "none"),
])
def test_rail_rejects_long_collapse_and_startup_on_invalid_supply(rail, running, fault):
    import tracecad.circuits.garage.model as garage

    data = {"time": [0, 0.001, 0.002], "v(3V3)": rail, "v(run)": running}
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    settings = {"scenario": "startup", "fault": fault}
    result = garage._check_rail([run], settings)
    assert result["status"] == "fail"
    assert "lowest" in result["detail"] and "longest" in result["detail"]


def test_rail_at_minimum_is_valid():
    import tracecad.circuits.garage.model as garage

    data = {"time": [0, 0.001], "v(3V3)": [3.0, 3.0], "v(run)": [1.0, 1.0]}
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_rail([run], {"scenario": "startup", "fault": "none"})["status"] == "pass"


def test_run_at_threshold_is_not_running():
    import tracecad.circuits.garage.model as garage

    data = {"time": [0, 0.001], "v(3V3)": [2.8, 2.8], "v(run)": [0.5, 0.5]}
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_rail([run], {"scenario": "startup", "fault": "open_fuse"})["status"] == "pass"


@pytest.mark.parametrize(("time", "rail", "enable"), [
    ([0, 30e-6, 60e-6, 90e-6, 120e-6, 180e-6],
     [0, 0, 0, 3, 3.3, 3.3], [0, 1, 0, 0, 0, 0]),
    ([0, 100e-6, 115e-6], [0, 3, 3.3], [0, 0, 0]),
    ([0, 20e-6, 80e-6, 160e-6], [0, 3, 3.3, 3.3], [0, 0, 0, 0]),
])
def test_sequencing_requires_observed_reset_window(time, rail, enable):
    import tracecad.circuits.garage.model as garage

    data = {"time": time, "v(3V3)": rail, "v(EN)": enable}
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_sequencing([run], {"fault": "none", "scenario": "startup"})["status"] == "fail"


def test_sequencing_rejects_rail_sag_during_hold():
    import tracecad.circuits.garage.model as garage

    data = {
        "time": [0, 100e-6, 120e-6, 140e-6, 200e-6, 260e-6],
        "v(3V3)": [0, 3, 3.3, 2.9, 3.3, 3.3],
        "v(EN)": [0] * 6,
    }
    run = garage._Run("synthetic", data, {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_sequencing([run], {"fault": "none", "scenario": "startup"})["status"] == "fail"


@pytest.mark.parametrize(("time", "rail", "enable"), [
    ([0, 100e-6, 200e-6, 260e-6, 400e-6], [3.3, 0, 3, 3.3, 3.3], [0, 0, 0, 0, 0]),
    ([0, 100e-6, 160e-6, 200e-6, 260e-6, 400e-6], [0, 0, 0, 3, 3.3, 3.3], [0, 1, 0, 0, 0, 0]),
    ([0, 100e-6, 200e-6, 240e-6, 260e-6, 400e-6], [0, 0, 3, 3.2, 3.3, 3.3], [0, 0, 0, 0, 1, 0]),
    ([0, 100e-6, 200e-6, 240e-6, 260e-6, 400e-6], [0, 0, 3, 3.2, 2.95, 2.95], [0, 0, 0, 0, 0, 0]),
])
def test_sequencing_checks_initial_rail_and_window_brackets(time, rail, enable):
    import tracecad.circuits.garage.model as garage

    run = garage._Run("synthetic", {"time": time, "v(3V3)": rail, "v(EN)": enable},
                      {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    assert garage._check_sequencing([run], {"fault": "none", "scenario": "startup"})["status"] == "fail"


def test_missing_limit_reports_unknown(monkeypatch, brownout):
    import tracecad.circuits.garage.model as garage

    settings, run = brownout
    supply = garage.PARTS["ESP32-MINI-1"]["supply_voltage"]
    monkeypatch.setitem(garage.PARTS["ESP32-MINI-1"], "supply_voltage", supply._replace(max=None))
    result = garage._evaluate("Supply rail", garage._check_rail, [run], settings)
    assert result["status"] == "unknown"


def test_evaluate_does_not_hide_programming_type_errors():
    import tracecad.circuits.garage.model as garage

    def broken_check():
        raise TypeError("programming error")

    with pytest.raises(TypeError, match="programming error"):
        garage._evaluate("broken", broken_check)


def test_missing_model_parameter_reports_unavailable(monkeypatch):
    import tracecad.circuits.garage.model as garage

    limit = garage.PARTS["ESP32-MINI-1"]["enable_low"]
    monkeypatch.setitem(garage.PARTS["ESP32-MINI-1"], "enable_low", limit._replace(max=None))
    assert run()["status"] == "unavailable"


@pytest.mark.parametrize("text", ["4k7", "1e-6 F", "22UF", "", "k"])
def test_component_values_are_parsed_in_full(text):
    import tracecad.circuits.garage.model as garage

    with pytest.raises(garage.LabUnavailable):
        garage._value(text)


@pytest.mark.parametrize(("text", "value"), [("220", 220), ("43.2k", 43200), ("22uH", 22e-6), ("4.7uF 100V", 4.7e-6)])
def test_component_values(text, value):
    import tracecad.circuits.garage.model as garage

    assert garage._value(text) == pytest.approx(value)
