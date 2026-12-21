import shutil

import pytest

from tracecad.simulation import analyze


def divider():
    return {"components": [
        {"ref": "R1", "value": 1000, "pins": {"1": "VIN", "2": "OUT"}},
        {"ref": "R2", "value": 1000, "pins": {"1": "OUT", "2": "GND"}},
    ]}


def settings(mode):
    return {"supply": "VIN", "output": "OUT", "voltage": 5, "mode": mode, "duration_s": 0.01}


def test_rejects_unsupported_device():
    design = divider()
    design["components"].append({"ref": "D1", "value": 1, "pins": {"1": "VIN", "2": "GND"}})
    with pytest.raises(ValueError):
        analyze(design, settings("op"))


def test_reports_missing_ngspice(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert analyze(divider(), settings("op"))["status"] == "unavailable"


def test_saved_divider_reaches_solver(tmp_path):
    from tracecad.store import Store

    design = dict(divider(), name="divider", width=25, height=15, layers=2)
    for x, part in zip((5, 15), design["components"], strict=True):
        part.update(value="1e3", footprint="Resistor_SMD:R_0805_2012Metric", x=x, y=5)
    stored = Store(tmp_path).save(design, None)
    result = analyze(stored["design"], settings("op"))
    if shutil.which("ngspice"):
        assert result["points"][0]["voltage_v"] == pytest.approx(2.5)
    else:
        assert result["reason"] == "ngspice not installed"


@pytest.mark.parametrize("value", ["1k", -1, float("nan"), True])
def test_rejects_non_numeric_or_invalid_component_value(value):
    design = divider()
    design["components"][0]["value"] = value
    with pytest.raises(ValueError):
        analyze(design, settings("op"))


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice unavailable")
def test_divider_operating_point():
    result = analyze(divider(), settings("op"))
    assert result["status"] == "simulated"
    assert result["points"][0]["voltage_v"] == pytest.approx(2.5)


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice unavailable")
def test_divider_dc_sweep():
    result = analyze(divider(), settings("dc"))
    assert result["status"] == "simulated"
    assert len(result["points"]) <= 201
    assert result["points"][-1]["voltage_v"] == pytest.approx(2.5, rel=1e-4)


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice unavailable")
def test_rc_step():
    design = divider()
    design["components"][1] = {"ref": "C1", "value": 1e-6, "pins": {"1": "OUT", "2": "GND"}}
    result = analyze(design, settings("tran"))
    assert result["status"] == "simulated"
    assert len(result["points"]) <= 201
    assert result["points"][0]["voltage_v"] == pytest.approx(0, abs=1e-4)
    assert result["points"][-1]["voltage_v"] == pytest.approx(5, rel=1e-3)
