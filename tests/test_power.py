import json
import uuid
from pathlib import Path

import sexpdata


def test_shipped_power_no_connect_pins_in_schematic(tmp_path):
    from tracecad.schematic import generate_schematic

    path = Path(__file__).resolve().parents[1] / "examples/garage-controller/power.json"
    design = json.loads(path.read_text())
    parts = {part["ref"]: part for part in design["components"]}
    assert parts["U3"]["pins"]["8"] == ""
    assert parts["U7"]["pins"]["4"] == ""
    output = tmp_path / "power.kicad_sch"
    generate_schematic(design, output)
    schematic = sexpdata.loads(output.read_text())
    no_connects = [node for node in schematic if isinstance(node, list) and node and str(node[0]) == "no_connect"]
    actual = {str(prop[1]) for node in no_connects for prop in node
              if isinstance(prop, list) and prop and str(prop[0]) == "uuid"}
    expected = {str(uuid.uuid5(uuid.NAMESPACE_URL, f"trace:{ref}:{pin}:nc"))
                for ref, pin in (("U3", "8"), ("U7", "4"))}
    assert expected <= actual


def test_power_status_pins_are_marked_no_connect(tmp_path):
    from tracecad.engine import Component
    from tracecad.schematic import generate_schematic

    components = [
        Component.model_validate({"ref": ref, "value": "IC", "footprint": "Test:IC",
                                  "x": index * 10, "y": 0, "pins": pins}).model_dump()
        for index, (ref, pins) in enumerate([
            ("U2", {"1": "GND", "2": "VCC"}),
            ("U3", {"1": "VCC", "2": ""}),
            ("U7", {"1": "VCC", "2": ""}),
        ])
    ]
    output = tmp_path / "board.kicad_sch"
    generate_schematic({"components": components}, output)
    assert output.read_text().count("(no_connect ") == 2
