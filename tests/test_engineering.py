import copy
import subprocess

import pytest

from tracecad.engineering import search, simulate, validate


@pytest.fixture
def garage():
    components = [{"ref": "J2", "value": "connector", "pins": {}}]
    for index, (name, gpio) in enumerate(
        (("DOOR", "GPIO25"), ("LIGHT", "GPIO27"), ("LOCK", "GPIO32")), 1
    ):
        led = f"{name}_LED"
        components += [
            {"ref": f"K{index}", "value": "AQY212S", "pins": {
                "1": led, "2": "GND", "3": f"{name}_A", "4": f"{name}_B"
            }},
            {"ref": f"R{index}", "value": "220R", "pins": {"1": gpio, "2": led}},
            {"ref": f"R{index + 3}", "value": "10k", "pins": {"1": gpio, "2": "GND"}},
        ]
        components[0]["pins"].update({str(index * 2 - 1): f"{name}_A", str(index * 2): f"{name}_B"})
    return {"name": "garage-controller", "components": components}


def test_search_is_casefolded_and_catalog_is_copied():
    found = search("eSp32-mini")
    assert found[0]["mpn"] == "ESP32-MINI-1-N4"
    assert {"manufacturer", "source", "description"} <= found[0].keys()
    found[0]["mpn"] = "changed"
    assert search("ESP32-MINI")[0]["mpn"] == "ESP32-MINI-1-N4"
    assert search("no such part") == []
    assert {item["mpn"] for item in search("")} >= {
        "ESP32-MINI-1-N4", "AQY212S", "LMR36510", "CP2102N"
    }


def test_valid_design_warns_about_unverified_load(garage):
    findings = validate(garage)
    assert not [f for f in findings if f["severity"] == "error"]
    assert any(f["severity"] == "warning" and "load" in f["message"].lower() for f in findings)


@pytest.mark.parametrize("change", ["short", "wrong_gpio", "gpio26", "wrong_pull", "extra_output"])
def test_rejects_unsafe_or_wrong_wiring(garage, change):
    components = garage["components"]
    if change == "short":
        components[1]["pins"]["4"] = "DOOR_A"
    elif change == "wrong_gpio":
        components[2]["pins"]["1"] = "GPIO26"
    elif change == "gpio26":
        components.append({"ref": "U9", "value": "x", "pins": {"1": "GPIO26"}})
    elif change == "wrong_pull":
        components[3]["value"] = "100k"
    else:
        components.append({"ref": "U9", "value": "x", "pins": {"1": "DOOR_A"}})
    assert any(f["severity"] == "error" for f in validate(garage))


def test_resistor_aliases_and_independent_channels(garage):
    garage["components"][2]["value"] = "220"
    garage["components"][5]["value"] = "220ohm"
    garage["components"][8]["pins"]["2"] = "NOT_GND"
    errors = [f for f in validate(garage) if f["severity"] == "error"]
    assert errors and all(f.get("ref") == "K3" for f in errors)


def test_simulation_calculation_is_not_reported_as_simulated_when_unavailable(garage, monkeypatch):
    monkeypatch.setattr("tracecad.engineering.shutil.which", lambda _: None)
    result = simulate(garage)
    assert result["status"] == "calculated"
    assert len(result["channels"]) == 3
    assert result["channels"][0]["current_a"] == pytest.approx((3.3 - 1.2) / 220)
    assert result["assumptions"]["led_forward_voltage_v"] == 1.2


def test_simulation_excludes_unverified_channels(garage, monkeypatch):
    monkeypatch.setattr("tracecad.engineering.shutil.which", lambda _: None)
    garage["components"][2]["pins"]["1"] = "GPIO26"
    assert {channel["ref"] for channel in simulate(garage)["channels"]} == {"K2", "K3"}


def test_ngspice_failure_does_not_claim_simulation(garage, monkeypatch):
    monkeypatch.setattr("tracecad.engineering.shutil.which", lambda _: "/usr/bin/ngspice")
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])
    monkeypatch.setattr("tracecad.engineering.subprocess.run", timeout)
    assert simulate(garage)["status"] == "calculated"


def test_ngspice_result_uses_fixed_netlist_and_numeric_output(garage, monkeypatch):
    monkeypatch.setattr("tracecad.engineering.shutil.which", lambda _: "/usr/bin/ngspice")
    garage["components"].append({"ref": "R999\nquit", "value": "x", "pins": {}})

    def run(command, **kwargs):
        assert command == ["/usr/bin/ngspice", "-b"]
        assert kwargs["timeout"] == 5
        assert "R999" not in kwargs["input"]
        return subprocess.CompletedProcess(command, 0, stdout="\n".join(
            f"i(v{index}) = -9.54545e-3" for index in range(1, 4)
        ))

    monkeypatch.setattr("tracecad.engineering.subprocess.run", run)
    result = simulate(garage)
    assert result["status"] == "simulated"
    assert result["channels"][0]["current_a"] == pytest.approx(0.00954545)


def test_does_not_simulate_unrelated_design(garage, monkeypatch):
    monkeypatch.setattr("tracecad.engineering.shutil.which", lambda _: None)
    other = copy.deepcopy(garage)
    other["name"] = "other"
    assert simulate(other)["channels"] == []
