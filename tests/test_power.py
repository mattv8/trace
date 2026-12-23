import json
from pathlib import Path

POWER = Path(__file__).resolve().parents[1] / "examples/garage-controller/power.json"


def load_power():
    return json.loads(POWER.read_text())


def test_power_status_pins_are_marked_no_connect(tmp_path):
    from tracecad.engine import Component
    from tracecad.schematic import generate_schematic

    components = [Component.model_validate(c).model_dump() for c in load_power()["components"]
                   if c["ref"] in {"U2", "U3", "U7"}]
    output = tmp_path / "board.kicad_sch"
    generate_schematic({"components": components}, output)
    assert output.read_text().count("(no_connect ") == 2


def test_power_paths_and_control_pins():
    components = {item["ref"]: item for item in load_power()["components"]}
    assert components["J1"]["pins"] == {"1": "ACC_IN", "2": "GND"}
    assert components["F1"]["pins"] == {"1": "ACC_IN", "2": "ACC_FUSED"}
    assert components["D10"]["pins"] == {"1": "ACC_PROTECTED", "2": "ACC_FUSED"}
    assert components["D11"]["pins"] == {"1": "ACC_PROTECTED", "2": "GND"}
    assert components["U2"]["pins"] == {
        "1": "GND", "2": "ACC_PROTECTED", "3": "ACC_PROTECTED",
        "4": "GND", "5": "BUCK_FB", "6": "BUCK_VCC",
        "7": "BUCK_BOOT", "8": "BUCK_SW", "9": "GND",
    }
    assert components["L1"]["pins"] == {"1": "BUCK_SW", "2": "BUCK_3V3"}
    assert components["U3"]["pins"] == {
        "1": "GND", "2": "3V3", "3": "BUCK_3V3", "4": "MUX_PR1",
        "5": "BUCK_3V3", "6": "USB_3V3", "7": "3V3", "8": "",
    }
    assert components["U7"]["pins"] == {
        "1": "MUX_PR1", "2": "GND", "3": "BUCK_3V3", "4": "", "5": "ACC_SENSE", "6": "BUCK_3V3",
    }
    assert components["Q3"]["pins"] == {"1": "USB_3V3", "2": "GND", "3": "SENSE_SHUNT"}
    assert components["R12"]["pins"] == {"1": "ACC_PROTECTED", "2": "ACC_SENSE"}
    assert components["R13"]["pins"] == {"1": "ACC_SENSE", "2": "GND"}
    assert components["R14"]["pins"] == {"1": "BUCK_3V3", "2": "MUX_PR1"}
    assert components["R15"]["pins"] == {"1": "SENSE_SHUNT", "2": "ACC_SENSE"}
    assert components["C19"]["pins"] == {"1": "BUCK_3V3", "2": "GND"}
    for ref, value, mpn in (
        ("R12", "100k", "RC0402FR-07100KL"),
        ("R13", "13.3k", "RC0402FR-0713K3L"),
        ("R15", "51k", "RC0402FR-0751KL"),
        ("C19", "100nF 50V", "GRM155R71H104KE14D"),
    ):
        assert components[ref]["value"] == value
        assert components[ref]["mpn"] == mpn


def test_design_is_explicitly_unverified_and_parts_fit_nominal_outline():
    power = load_power()
    notes = " ".join(power["notes"]).lower()
    for term in ("draft", "12", "30", "20 v", "transient", "current", "not"):
        assert term in notes
    assert "65 v" in notes and "1 a" in notes
    refs = set()
    for component in power["components"]:
        assert component["ref"] not in refs
        refs.add(component["ref"])
        assert 0 <= component["x"] <= 40 and 0 <= component["y"] <= 30
        assert {"ref", "value", "footprint", "x", "y", "rotation", "pins"} <= component.keys()
        for pin, net in component["pins"].items():
            assert isinstance(pin, str)
            assert (net == "") == ((component["ref"], pin) in {("U3", "8"), ("U7", "4")})


def test_passive_support_connections():
    components = {item["ref"]: item for item in load_power()["components"]}
    expected = {
        "R10": ("BUCK_3V3", "BUCK_FB"), "R11": ("BUCK_FB", "GND"),
        "C10": ("ACC_PROTECTED", "GND"), "C11": ("BUCK_VCC", "GND"),
        "C12": ("BUCK_BOOT", "BUCK_SW"), "C27": ("BUCK_3V3", "BUCK_FB"),
        "C16": ("BUCK_3V3", "GND"), "C17": ("BUCK_3V3", "GND"),
        "C28": ("3V3", "GND"),
        "C14": ("USB_3V3", "GND"), "C15": ("3V3", "GND"),
    }
    for ref, (first, second) in expected.items():
        assert components[ref]["pins"] == {"1": first, "2": second}
