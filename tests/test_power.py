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
