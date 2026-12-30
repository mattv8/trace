import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from tracecad.engine import Component, Rules
from tracecad.engineering import settled_by
from tracecad.parts.kicad import KiCad
from tracecad.pin_roles import PinRoleSpec, validate_pin_roles


def part(ref, pins, roles):
    return {"ref": ref, "pins": pins, "pin_roles": {"source": "https://example.com/ds", "pins": roles}}


def role(kind, name=None, **kwargs):
    return {"role": kind, "name": name, **kwargs}


def examples(first, second, enable="VCC"):
    return {"components": [
        part("U1", {"20": first, "21": second}, {"20": role("input", "RXD"), "21": role("output", "TXD")}),
        part("U2", {"2": first, "5": second, "6": enable, "7": "VCC"}, {
            "2": role("input", "A1"), "5": role("tri_state", "A4Y", enable_pin="6", active_level="high"),
            "7": role("power_in", "VCC"),
        }),
    ]}


def test_uart_undriven_and_contention():
    design = examples("RX", "TX")
    design["simulation_spec"] = {"ground": "GND"}
    findings = validate_pin_roles(design)
    assert {finding["code"] for finding in findings} == {"pin_undriven_input", "pin_driver_conflict"}
    assert "U1.20" in findings[0]["message"]


def test_crossed_uart_passes():
    design = examples("RX", "TX")
    design["components"][1]["pins"].update({"2": "TX", "5": "RX"})
    assert validate_pin_roles(design) == []


def test_unknown_enable_external_and_untyped():
    design = examples("RX", "TX", "ENABLE")
    findings = validate_pin_roles(design)
    warning = next(item for item in findings if item["code"] == "pin_driver_uncertain")
    assert settled_by(warning) == "pin-review"
    design["rules"] = {"external_drivers": ["RX"]}
    assert not any(item["code"] == "pin_undriven_input" for item in validate_pin_roles(design))
    design.pop("rules")
    design["components"].append({"ref": "J1", "pins": {"1": "RX"}})
    assert not any(item["code"] == "pin_undriven_input" for item in validate_pin_roles(design))


@pytest.mark.parametrize(("active_level", "ground", "expected"), [
    ("high", "GND", {"pin_driver_conflict"}),
    ("high", None, {"pin_driver_uncertain"}),
    ("low", "GND", set()),
    ("low", None, {"pin_driver_uncertain"}),
])
def test_power_enable_needs_declared_ground(active_level, ground, expected):
    design = examples("RX", "TX", "VCC")
    design["components"][1]["pin_roles"]["pins"]["5"]["active_level"] = active_level
    if ground:
        design["simulation_spec"] = {"ground": ground}
    codes = {item["code"] for item in validate_pin_roles(design) if item["code"].startswith("pin_driver_")}
    assert codes == expected


def test_open_collector_joins_unknown_enable_uncertainty():
    design = {"components": [
        part("U1", {"1": "BUS", "2": "EN"}, {"1": role("tri_state", enable_pin="2", active_level="high")}),
        part("U2", {"1": "BUS"}, {"1": role("open_collector")}),
    ]}
    findings = validate_pin_roles(design)
    assert [item["code"] for item in findings] == ["pin_driver_uncertain"]
    assert settled_by(findings[0]) == "pin-review"


def test_validate_pin_roles_does_no_disk_io(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("pin roles must not read files")

    monkeypatch.setattr(Path, "read_text", forbidden)
    assert validate_pin_roles(examples("RX", "TX")) != []


def test_open_drain_and_bidirectional():
    design = {"components": [
        part("U1", {"1": "BUS"}, {"1": role("open_collector")}),
        part("U2", {"1": "BUS"}, {"1": role("open_collector")}),
        part("R1", {"1": "BUS"}, {"1": role("passive")}),
        part("U3", {"1": "BUS"}, {"1": role("bidirectional")}),
        part("U4", {"1": "BUS"}, {"1": role("input")}),
    ]}
    assert validate_pin_roles(design) == []


def test_disabled_enable_and_unpowered_outputs():
    design = examples("RX", "TX", "GND")
    design["simulation_spec"] = {"ground": "GND"}
    assert not any(item["code"].startswith("pin_driver_") for item in validate_pin_roles(design))
    design["components"][1]["pins"]["6"] = "VCC"
    design["components"][1]["pins"]["7"] = ""
    assert not any(item["code"].startswith("pin_driver_") for item in validate_pin_roles(design))


def test_models():
    assert Rules(external_drivers=["RX"]).model_dump()["external_drivers"] == ["RX"]
    assert "external_drivers" not in Rules(values={"R1": "10k"}).model_dump()
    with pytest.raises(ValidationError):
        Rules(external_drivers=["RX", "RX"])
    with pytest.raises(ValidationError):
        PinRoleSpec(role="input", enable_pin="1", active_level="high")
    with pytest.raises(ValidationError):
        Component(ref="U1", value="IC", footprint="Package:IC", x=1, y=1, pins={"1": "N"},
                  pin_roles={"source": "https://example.com", "pins": {"1": {"role": "no_connect"}}})


def test_kicad_exact_inheritance_and_wrong_matches(tmp_path, monkeypatch):
    (tmp_path / "trace-library.json").write_text(json.dumps({"version": "10.0.0", "date": "2026-01-01"}))
    (tmp_path / "Logic.kicad_sym").write_text('''(kicad_symbol_lib
\t(symbol "BASE"
\t\t(symbol "BASE_1_1" (pin input line (name "A (in)") (number "1")))
\t)
\t(symbol "ABC123"
\t\t(extends "BASE")
\t\t(property "Footprint" "Package:QFN")
\t)
)
''')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    kicad = KiCad()
    result = kicad.extract_pin_roles("ABC123", "Package:QFN")
    assert result["pins"] == {"1": {"role": "input", "name": "A (in)"}}
    assert result["library_symbol"] == "Logic:ABC123"
    assert kicad.extract_pin_roles("ABC123", "Package:OTHER") is None
    assert kicad.extract_pin_roles("ABC", "Package:QFN") is None
    assert kicad.extract_pin_roles("ABC123X", "Package:QFN") is None


def test_kicad_pin_tokens_survive_any_whitespace(tmp_path, monkeypatch):
    (tmp_path / "trace-library.json").write_text(json.dumps({"version": "10.0.0", "date": "2026-01-01"}))
    (tmp_path / "Logic.kicad_sym").write_text('''(kicad_symbol_lib
\t(symbol "PAIR123"
\t\t(property "Footprint" "Package:QFN")
\t\t(symbol "PAIR123_1_1"
\t\t\t(pin input line (name "A" (effects)) (number "1"))
\t\t\t(pin\noutput line (name "Y") (number "2"))
\t\t)
\t)
)
''')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    result = KiCad().extract_pin_roles("PAIR123", "Package:QFN")
    assert result["pins"] == {"1": {"role": "input", "name": "A"}, "2": {"role": "output", "name": "Y"}}
