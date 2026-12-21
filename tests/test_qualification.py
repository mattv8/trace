import hashlib
import json
import shutil

import pytest

from tracecad.cli import example


def divider():
    design = example("led-circuit")
    _, first, second = design["components"]
    second.update(ref="R2", value=first["value"], footprint=first["footprint"])
    design["components"] = [first, second]
    design["simulation"] = {
        "supply": "VCC", "output": "LED_A", "voltage": 5,
        "duration_s": 0.01, "min_v": 2.4, "max_v": 2.6,
    }
    return design


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_passive_real_solver_qualification():
    from tracecad.qualification import simulate

    design = divider()
    report = simulate(design, "revision")
    assert report["design_sha256"] == hashlib.sha256(
        json.dumps(design, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert report["revision"] == "revision"
    assert report["passed"], report["blockers"]
    assert [run["settings"]["mode"] for run in report["runs"]] == ["op", "dc", "tran"]
    assert all(run["checks"] for run in report["runs"])
    assert all(run.get("passed") is True for run in report["runs"])


def test_missing_passive_settings_block():
    from tracecad.qualification import simulate

    design = divider()
    del design["simulation"]
    report = simulate(design, "revision")
    assert not report["passed"]
    assert report["blockers"]


@pytest.mark.parametrize("change", [
    {"min_v": 3}, {"max_v": float("inf")}, {"duration_s": 0}, {"voltage": True},
])
def test_bad_passive_limits_block(change):
    from tracecad.qualification import simulate

    design = divider()
    design["simulation"].update(change)
    assert not simulate(design, "revision")["passed"]


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_garage_runs_scenarios_and_faults():
    from tracecad.qualification import simulate

    report = simulate(example("garage-controller"), "revision")
    assert report["passed"], report["blockers"]
    assert len(report["runs"]) == 20
    assert all(run["status"] == "simulated" and run["engine"] == "ngspice" for run in report["runs"])
    assert {run["settings"]["scenario"] for run in report["runs"]} == {
        "startup", "door", "light", "lock", "brownout", "reset",
        "sweep", "usb", "both", "crash", "decay", "handover",
    }
    assert {run["settings"]["fault"] for run in report["runs"]} == {"none", "open_led", "open_fuse"}
    assert all(run["settings"]["load_ma"] == 100 for run in report["runs"]
               if run["settings"]["scenario"] in {"decay", "handover"})


def test_led_is_not_qualified():
    from tracecad.qualification import simulate

    report = simulate(example("led-circuit"), "revision")
    assert not report["passed"]
    assert len(report["runs"]) == 1


def test_transient_final_bounds_are_enforced():
    from tracecad.qualification import simulate

    design = divider()
    design["simulation"]["min_v"] = 2.6
    design["simulation"]["max_v"] = 3
    report = simulate(design, "revision")
    assert not report["passed"]
    assert any("Transient final" in blocker for blocker in report["blockers"])


def test_missing_solver_blocks_even_if_lab_falls_back(monkeypatch):
    from tracecad.qualification import simulate

    monkeypatch.setattr("tracecad.qualification.shutil.which", lambda _: None)
    report = simulate(divider(), "revision")
    assert not report["passed"]
    assert any("ngspice" in blocker for blocker in report["blockers"])


@pytest.mark.parametrize("change", [
    {"x": []}, {"x": [float("nan")]}, {"traces": []},
    {"checks": [{"name": "uncertain", "status": "unknown"}]},
    {"status": "partial"}, {"engine": "Python nodal analysis"},
])
def test_invalid_lab_results_fail_closed(monkeypatch, change):
    from tracecad import lab
    from tracecad.qualification import simulate

    analyze = lab._analyze

    def broken(design, settings):
        result = analyze(design, settings)
        return {**result, **change}

    monkeypatch.setattr(lab, "_analyze", broken)
    assert not simulate(divider(), "revision")["passed"]


def test_lab_exception_is_reported(monkeypatch):
    from tracecad import lab
    from tracecad.qualification import simulate

    def broken(*_args):
        raise RuntimeError("solver failed")

    monkeypatch.setattr(lab, "_analyze", broken)
    report = simulate(divider(), "revision")
    assert not report["passed"]
    assert any("solver failed" in blocker for blocker in report["blockers"])
