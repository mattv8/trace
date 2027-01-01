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


def test_grouped_power_output_and_independent_drivers():
    grouped = {"10": role("power_out", driver_group="out"), "11": role("power_out", driver_group="out")}
    component = part("U2", {"10": "VSYS", "11": "VSYS"}, grouped)
    Component(ref="U2", value="BQ24074", footprint="Package:IC", x=1, y=1,
              pins=component["pins"], pin_roles=component["pin_roles"])
    assert validate_pin_roles({"components": [component]}) == []
    other = part("U3", {"10": "VSYS", "11": "VSYS"}, grouped)
    finding = validate_pin_roles({"components": [component, other]})[0]
    assert finding["code"] == "pin_driver_conflict"
    assert all(f"{ref}.{pin}" in finding["message"] for ref in ("U2", "U3") for pin in ("10", "11"))
    single = part("U4", {"1": "VSYS"}, {"1": role("power_out")})
    assert validate_pin_roles({"components": [component, single]})[0]["code"] == "pin_driver_conflict"
    ungrouped = part("U5", {"10": "VSYS", "11": "VSYS"},
                     {"10": role("power_out", "OUT"), "11": role("power_out", "OUT")})
    assert validate_pin_roles({"components": [ungrouped]})[0]["code"] == "pin_driver_conflict"
    uncertain = part("U6", {"1": "VSYS"}, {"1": role("tri_state")})
    finding = validate_pin_roles({"components": [component, uncertain]})[0]
    assert finding["code"] == "pin_driver_uncertain"
    assert all(pin in finding["message"] for pin in ("U2.10", "U2.11", "U6.1"))


def test_driver_group_name_matching_an_independent_pin_still_conflicts():
    component = part("U1", {"1": "VSYS", "10": "VSYS", "11": "VSYS"}, {
        "1": role("power_out"),
        "10": role("power_out", driver_group="1"),
        "11": role("power_out", driver_group="1"),
    })
    Component(ref="U1", value="IC", footprint="Package:IC", x=1, y=1,
              pins=component["pins"], pin_roles=component["pin_roles"])
    finding = validate_pin_roles({"components": [component]})[0]
    assert finding["code"] == "pin_driver_conflict"
    assert all(f"U1.{pin} (" in finding["message"] for pin in ("1", "10", "11"))


@pytest.mark.parametrize("pins,roles", [
    ({"1": "N"}, {"1": role("power_out", driver_group="x")}),
    ({"1": "N", "2": ""}, {"1": role("power_out", driver_group="x"), "2": role("power_out", driver_group="x")}),
    ({"1": "N", "2": "M"}, {"1": role("power_out", driver_group="x"), "2": role("power_out", driver_group="x")}),
    ({"1": "N", "2": "N"}, {"1": role("output", driver_group="x"), "2": role("power_out", driver_group="x")}),
    ({"1": "N", "2": "N"}, {"1": role("power_out", driver_group=""), "2": role("power_out", driver_group="")}),
])
def test_invalid_driver_groups_are_rejected(pins, roles):
    with pytest.raises(ValidationError):
        Component(ref="U1", value="IC", footprint="Package:IC", x=1, y=1, pins=pins,
                  pin_roles={"source": "https://example.com", "pins": roles})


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


def test_kicad_cr_only_symbol_file(tmp_path, monkeypatch):
    (tmp_path / "trace-library.json").write_text(json.dumps({"version": "10.0.0", "date": "2026-01-01"}))
    (tmp_path / "Logic.kicad_sym").write_bytes(
        b'(kicad_symbol_lib\r\t(symbol "CHILD"\r\t\t(property "Footprint" "Package:QFN")'
        b'\r\t\t(pin input line (name "A") (number "1")))\r)\r'
    )
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    kicad = KiCad()

    assert [part.name for part in kicad.search("CHILD", 10)] == ["CHILD"]
    assert kicad.extract_pin_roles("CHILD", "Package:QFN")["pins"] == {"1": {"role": "input", "name": "A"}}


def test_kicad_symbol_paths_and_cross_file_inheritance(tmp_path, monkeypatch):
    (tmp_path / "trace-library.json").write_text(json.dumps({"version": "10.0.0", "date": "2026-01-01"}))
    directory = tmp_path / "Logic.kicad_symdir"
    directory.mkdir()
    base = directory / "BASE.kicad_sym"
    child = directory / "CHILD.kicad_sym"
    base.write_text('(kicad_symbol_lib\n\t(symbol "BASE"\n\t\t(pin input line (name "A") (number "1")))\n)\n')
    child.write_text('(kicad_symbol_lib\n\t(symbol "CHILD"\n\t\t(extends "BASE")'
                     '\n\t\t(property "Footprint" "Package:QFN"))\n)\n')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    kicad = KiCad()

    symbols = {symbol.name: symbol for symbol in kicad.library().symbols}
    assert {name: symbol.path for name, symbol in symbols.items()} == {"BASE": base, "CHILD": child}
    assert all(not hasattr(symbol, "body") for symbol in symbols.values())
    assert kicad.extract_pin_roles("CHILD", "Package:QFN")["pins"] == {"1": {"role": "input", "name": "A"}}


@pytest.mark.parametrize("failure", ["deleted", "unreadable", "invalid_utf8"])
def test_kicad_symbol_file_unavailable_after_cache(tmp_path, monkeypatch, failure):
    (tmp_path / "trace-library.json").write_text(json.dumps({"version": "10.0.0", "date": "2026-01-01"}))
    path = tmp_path / "Logic.kicad_sym"
    path.write_text('(kicad_symbol_lib\n\t(symbol "CHILD"\n\t\t(property "Footprint" "Package:QFN")'
                    '\n\t\t(pin input line (name "A") (number "1")))\n)\n')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    kicad = KiCad()
    kicad.library()
    if failure == "deleted":
        path.unlink()
    elif failure == "invalid_utf8":
        path.write_bytes(b"\xff")
    else:
        original_read_bytes = Path.read_bytes

        def read_bytes(file, *args, **kwargs):
            if file == path:
                raise PermissionError("unreadable")
            return original_read_bytes(file, *args, **kwargs)

        monkeypatch.setattr(Path, "read_bytes", read_bytes)
    assert kicad.extract_pin_roles("CHILD", "Package:QFN") is None


def test_kicad_duplicate_symbol_in_file_after_cache(tmp_path, monkeypatch):
    (tmp_path / "trace-library.json").write_text(json.dumps({"version": "10.0.0", "date": "2026-01-01"}))
    path = tmp_path / "Logic.kicad_sym"
    symbol = '\t(symbol "CHILD"\n\t\t(property "Footprint" "Package:QFN")' \
             '\n\t\t(pin input line (name "A") (number "1")))\n'
    path.write_text(f"(kicad_symbol_lib\n{symbol})\n")
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    kicad = KiCad()
    kicad.library()
    path.write_text(f"(kicad_symbol_lib\n{symbol}{symbol})\n")

    assert kicad.extract_pin_roles("CHILD", "Package:QFN") is None


def test_kicad_duplicate_symbol_in_file_at_load(tmp_path, monkeypatch):
    (tmp_path / "trace-library.json").write_text(json.dumps({"version": "10.0.0", "date": "2026-01-01"}))
    path = tmp_path / "Logic.kicad_sym"
    symbol = '\t(symbol "CHILD"\n\t\t(property "Footprint" "Package:QFN")' \
             '\n\t\t(pin input line (name "A") (number "1")))\n'
    other = '\t(symbol "CHILD"\n\t\t(property "Footprint" "Package:OTHER"))\n'
    path.write_text(f"(kicad_symbol_lib\n{symbol}{other})\n")
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    kicad = KiCad()
    kicad.library()

    assert kicad.extract_pin_roles("CHILD", "Package:QFN") is None


def test_kicad_replaced_symbol_file_rejects_stale_metadata(tmp_path, monkeypatch):
    (tmp_path / "trace-library.json").write_text(json.dumps({"version": "10.0.0", "date": "2026-01-01"}))
    path = tmp_path / "Logic.kicad_sym"
    path.write_text('(kicad_symbol_lib\n\t(symbol "CHILD"\n\t\t(property "Footprint" "Package:QFN")'
                    '\n\t\t(pin input line (name "A") (number "1")))\n)\n')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(tmp_path))
    kicad = KiCad()
    kicad.library()
    path.write_text('(kicad_symbol_lib\n\t(symbol "CHILD"\n\t\t(property "Footprint" "Package:OTHER")'
                    '\n\t\t(pin output line (name "Y") (number "2")))\n)\n')

    assert kicad.extract_pin_roles("CHILD", "Package:QFN") is None
