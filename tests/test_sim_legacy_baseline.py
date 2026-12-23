import pytest

from tracecad import lab, lab_garage, qualification
from tracecad.cli import example


def passive_design():
    design = example("led-circuit")
    _, first, second = design["components"]
    second.update(ref="R2", value=first["value"], footprint=first["footprint"])
    design["components"] = [first, second]
    design["name"] = "garage-controller"
    return design


@pytest.mark.parametrize("change", ["missing", "moved", "rerouted"])
def test_qualification_cannot_reuse_extracted_resistance_on_another_layout(monkeypatch, change):
    design = example("garage-controller")
    if change == "missing":
        design.pop("routing")
    elif change == "moved":
        next(part for part in design["components"] if part["ref"] == "C28")["x"] += 0.1
    else:
        next(s for s in design["routing"]["segments"] if s[0] == "3V3")[1] += 0.1
    assert lab.circuit_model(design) is lab.GARAGE
    monkeypatch.setattr(lab, "_analyze", lambda *_: pytest.fail("Should block before simulation"))
    report = qualification.simulate(design, "revision")
    assert not report["passed"]
    assert any("layout" in blocker for blocker in report["blockers"])


def test_garage_qualification_request_inventory(monkeypatch):
    requests = []

    def analyze(_design, settings):
        requests.append(settings.copy())
        return {
            "status": "simulated", "engine": "ngspice",
            "stimulus": lab_garage.capture_identity(),
            "settings": lab_garage.GarageSettings.model_validate(settings).model_dump(),
            "x": [0.0], "traces": [{"values": [0.0]}],
            "checks": [{"name": "test", "status": "pass"}], "limitations": [],
        }

    monkeypatch.setattr(lab, "_analyze", analyze)
    monkeypatch.setattr(qualification.shutil, "which", lambda _: "/test/ngspice")
    report = qualification.simulate(example("garage-controller"), "revision")
    expected = [
        *({"scenario": scenario} for scenario in (
            "startup", "door", "light", "lock", "brownout", "reset",
            "sweep", "usb", "both", "crash", "decay", "handover", "handover_command",
        )),
        {"scenario": "door", "fault": "open_led"},
        {"scenario": "door", "fault": "open_fuse"},
        {"scenario": "door", "voltage": 12},
        {"scenario": "door", "voltage": 30},
        *({"scenario": scenario, "load_ma": 500}
          for scenario in ("lock", "usb", "brownout", "sweep", "handover", "handover_command")),
        *({"scenario": scenario, "load_ma": 500, "voltage": voltage}
          for scenario in ("handover", "handover_command") for voltage in (12, 30)),
    ]
    assert requests == expected
    assert len(report["runs"]) == 27
    assert report["passed"]
    assert lab_garage.GarageSettings().model_dump() == {
        "scenario": "startup", "voltage": 20.0, "usb_voltage": 5.0,
        "load_ma": 100.0, "tolerance_pct": 1.0, "temperature_c": 25.0, "fault": "none",
    }
    assert [entry["settings"] for entry in report["runs"]] == [
        lab_garage.GarageSettings.model_validate(request).model_dump() for request in expected
    ]


def test_garage_run_evaluates_each_corner(monkeypatch):
    generated, evaluated = [], []

    def netlist(_design, _settings, _pulses, corner, *, drive=None):
        generated.append(corner)
        return corner, 1.0

    def checks(runs, _settings, _pulses):
        evaluated.extend(run.corner for run in runs)
        return []

    monkeypatch.setattr(lab_garage, "netlist", netlist)
    monkeypatch.setattr(lab_garage, "_solve_robustly", lambda *_: {"time": [0.0]})
    monkeypatch.setattr(lab_garage, "_parameters", lambda *_: {"fixture_v": 1, "fixture_r": 1, "contact_r": 1})
    monkeypatch.setattr(lab_garage, "_sample_indexes", lambda _: [0])
    monkeypatch.setattr(lab_garage, "_traces", lambda *_: [])
    monkeypatch.setattr(lab_garage, "_events", lambda _: [])
    monkeypatch.setattr(lab_garage, "_checks", checks)
    result = lab_garage.run_garage({}, lab_garage.GarageSettings().model_dump(), {})
    assert result["status"] == "simulated"
    assert generated == evaluated == ["nominal", "low", "high"]


@pytest.mark.parametrize("profile", ["garage", "led", "passive"])
def test_declared_incomplete_spec_never_uses_legacy_routing(profile, monkeypatch):
    design = passive_design() if profile == "passive" else example(
        "garage-controller" if profile == "garage" else "led-circuit"
    )
    assert lab._profile(design)[0] == profile
    design["simulation_spec"] = {
        "version": 1, "ground": "GND",
        "testbenches": [{"id": "incomplete", "analysis": "op",
                         "probes": [{"id": "ground", "kind": "voltage", "net": "GND"}]}],
    }

    def forbidden(*_args, **_kwargs):
        pytest.fail("legacy route was called for an explicit simulation spec")

    for name in ("_circuit", "_led", "run_passive"):
        monkeypatch.setattr(lab, name, forbidden)
    monkeypatch.setattr(lab_garage, "run_garage", forbidden)
    assert lab._profile(design)[0] == "general"
    result = lab._analyze(design, {"bench": "incomplete"})
    assert result["status"] == "unavailable"
    assert not result["traces"]
    assert result["coverage"]["resolved"] == 0
    assert any(item["code"] == "MISSING_BINDING" for item in result["diagnostics"])
    report = qualification.simulate(design, "revision")
    assert not report["passed"]
    assert report["profile"] == "general"
