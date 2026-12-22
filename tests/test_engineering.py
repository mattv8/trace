import copy
import json
import subprocess
from pathlib import Path

import pytest

from tracecad.engineering import _contacts_measurement_issue, search, simulate, validate
from tracecad.evidence import PHYSICAL_ONLY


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


PHYSICAL_IDS = {"startup", "stuck-contact", "contacts", "supply", "slow-power-down"}


def physical_findings(design):
    return [finding for finding in validate(design) if finding["code"] == "physical_only_evidence"]


def test_physical_only_ids_and_unmodified_example():
    assert set(PHYSICAL_ONLY) == PHYSICAL_IDS
    design = json.loads((Path(__file__).resolve().parents[1] /
                         "examples/garage-controller/design.json").read_text())
    assert physical_findings(design) == []


@pytest.mark.parametrize("identifier", sorted(PHYSICAL_IDS))
@pytest.mark.parametrize(("category", "status", "error"), [
    ("calculation", "resolved", True),
    ("measurement", "resolved", False),
    ("calculation", "open", False),
])
def test_physical_only_evidence(garage, identifier, category, status, error):
    garage["evidence"] = [{"id": identifier, "category": category, "status": status,
                           "source": "test record"}]
    expected = [{
        "severity": "error", "code": "physical_only_evidence", "ref": identifier,
        "message": f"{identifier} can be resolved only by a measurement on the built board; "
                   "simulation, emulation, calculation and decisions do not resolve it.",
    }] if error else []
    assert physical_findings(garage) == expected


@pytest.mark.parametrize("category", ["task", "requirement", "decision", "question", "datasheet"])
def test_other_nonmeasurement_categories_are_rejected(garage, category):
    garage["evidence"] = [{"id": "startup", "category": category, "status": "resolved"}]
    assert [item["ref"] for item in physical_findings(garage)] == ["startup"]


def test_unrelated_evidence_and_non_garage_are_not_restricted(garage):
    entry = {"id": "other", "category": "calculation", "status": "resolved"}
    garage["evidence"] = [entry]
    assert physical_findings(garage) == []
    garage["name"] = "other"
    entry["id"] = "startup"
    assert physical_findings(garage) == []


@pytest.mark.parametrize(("field", "value"), [
    ("id", []), ("category", []), ("status", []),
])
def test_malformed_evidence_fields_do_not_raise(garage, field, value):
    entry = {"id": "contacts", "category": "calculation", "status": "resolved"}
    entry[field] = value
    garage["evidence"] = [entry]
    findings = physical_findings(garage)
    assert len(findings) == (field == "category")


def test_physical_findings_are_sorted_and_include_each_matching_entry(garage):
    garage["evidence"] = [
        {"id": identifier, "category": "decision", "status": "resolved"}
        for identifier in ("supply", "contacts", "contacts", "startup")
    ]
    assert [f["ref"] for f in physical_findings(garage)] == [
        "contacts", "contacts", "startup", "supply"
    ]


@pytest.mark.parametrize(("text", "expected"), [
    ("Measure wall-panel voltages", "state voltage and current"),
    ("24 V, 8 mA", None),
    ("60 V 10 mA", "48 V"),
    ("24 V", "state voltage and current"),
    ("24v, 0.008 a", "plain decimal numbers"),
    ("12 V 24 V 8 mA 600 MA", "plain decimal numbers"),
    ("23.6V 0.012A", None),
    ("Measured voltage 24 V and current 8 mA", None),
    ("24 V, 1,200 mA", "plain decimal numbers"),
    ("24 V, 8 mA, 5.5e1 V peak", "plain decimal numbers"),
    ("24 V, +8 mA", "plain decimal numbers"),
    ("24 V, 8 mA, 55Vpeak", "plain decimal numbers"),
    ("24 V, 8 mA, 1 200 mA", "plain decimal numbers"),
    ("24 V; 1, 200 mA", "plain decimal numbers"),
    ("24 V, 8 mA, NaN V", "plain decimal numbers"),
    ("24 V, 8 mA, NaNmA", "plain decimal numbers"),
    ("24 V, 8 mA, ±55V", "plain decimal numbers"),
])
def test_contacts_require_measured_values_within_ratings(garage, text, expected):
    garage["evidence"] = [{"id": "contacts", "category": "measurement", "status": "resolved",
                           "source": "measurement record", "text": text}]
    message = next(f["message"] for f in validate(garage) if f["code"] == "unverified_assumptions")
    if expected is None:
        assert "(contacts)" not in message
    else:
        assert "(contacts)" in message
        assert expected in message


@pytest.mark.parametrize(("text", "expected"), [
    ("24 V, 8 mA", None), ("23.6V 0.012A", None), ("24 V; 8 mA.", None),
    ("24 V (8 mA)", None), ("24.0 V/8.0 mA", None),
    ("Fluke 117 at the panel: 24 V, 8 mA", None),
    ("Measured 24 V and 8 mA on 2026-12-01 at the wall panel", None),
    ("24 V at 8 mA across 3 values", None), ("24 V, 8\u00a0mA", None),
    ("24 kV, 12 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("2 kA, 24 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("24 V, 1,200 mA", "plain decimal numbers in V, mA or A"),
    ("5.5e1 V peak and 24 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("60 VDC, 24 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("60 volts, 24 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA (0.6 a peak)", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA, >60 V spikes", "plain decimal numbers in V, mA or A"),
    ("-24 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA, 1 200 mA", "plain decimal numbers in V, mA or A"),
    ("24 V 8 MA", "plain decimal numbers in V, mA or A"),
    ("24 v, 8 ma", "plain decimal numbers in V, mA or A"),
    ("24-28 V, 8 mA", "plain decimal numbers in V, mA or A"),
    ("0x30 V 8 mA", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA, -infinityA", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA, +INF A", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA, infinityV", "plain decimal numbers in V, mA or A"),
    ("24 V", "state voltage and current"), ("8 mA", "state voltage and current"),
    ("no numbers", "state voltage and current"),
    ("60 V, 8 mA", "48 V"), ("24 V, 600 mA", "0.5 A"),
    ("24 V 0.6 A", "0.5 A"), ("１２００ mA 24 V", "0.5 A"),
    ("24 V, 8 mA, 600\u202fmA", "0.5 A"),
    ("Fluke 87V: 24 V open circuit, 8 mA closed", "48 V"),
    ("24 V; 1, 200 mA", "plain decimal numbers in V, mA or A"),
    ("24 V, 8 mA, 1,  200 mA", "plain decimal numbers in V, mA or A"),
    ("12, 345 V 8 mA", "plain decimal numbers in V, mA or A"),
    ("24 V 1, 200.5 mA", "plain decimal numbers in V, mA or A"),
    ("Measured 2026-12-01, 24 V and 8 mA", None),
    ("channel 1, 24 V; channel 2, 8 mA", None),
    ("24 V, 250 mA", None),
])
def test_contacts_measurement_parsing(text, expected):
    issue = _contacts_measurement_issue(text)
    if expected is None:
        assert issue is None
    else:
        assert issue is not None and expected in issue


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
