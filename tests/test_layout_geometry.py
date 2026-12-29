import pytest
from shapely.geometry import box

from tracecad import engine, layout_geometry, routed


@pytest.fixture
def design(tmp_path, monkeypatch):
    library = tmp_path / "X.pretty"
    library.mkdir()
    (library / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(fp_rect (start -2 -2) (end 2 2) (stroke (width 0.05) (type default)) (fill none) (layer "F.CrtYd")) '
        '(pad "1" smd rect (at 1 0) (size 1 0.6) (layers "F.Cu")) '
        '(pad "2" thru_hole circle (at -1 0) (size 1 1) (drill 0.5) (layers "*.Cu" "*.Mask")) '
        '(pad "" smd rect (at 0 1) (size 0.4 0.4) (layers "F.Paste")))'
    )
    (library / "Bad.kicad_mod").write_text('(footprint "Bad" (layer "B.Cu") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))')
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    part = {"ref": "J1", "value": "Test", "footprint": "X:Y", "x": 5, "y": 5, "rotation": 90, "pins": {"1": "A"}}
    return {"name": "test", "width": 20, "height": 20, "layers": 4,
            "components": [part, dict(part, ref="J2", x=10, pins={"1": "A", "2": "VBAT_SNS"})]}


def test_rules_come_from_the_constants():
    from tracecad import engine, multilayer, routed

    result = layout_geometry.rules({"active": 1})
    assert result["four_layers"]["clearance_mm"] == multilayer.CLEARANCE_MM
    assert result["own_copper"]["max_segments"] == engine.MAX_ROUTING_SEGMENTS
    assert result["own_copper"]["max_reported_problems"] == routed.MAX_REPORTED
    assert "net_widths_mm" in result["own_copper"]["widths"]
    assert "0.20..10.0" in result["own_copper"]["widths"]
    assert multilayer.POWER_NET.match("VBAT_SNS")
    assert not multilayer.POWER_NET.match("VLINK")
    assert "exactly two front" in result["two_layers"]["note"]
    assert "power" in result["two_layers"]["note"].lower()
    assert "two-layer" in result["automatic_router"]["note"].lower()
    assert result["automatic_router"]["note"] == (
        "On a two-layer board beyond these limits a simple router still tries the nets with exactly two front pads.")
    assert result["pads"] == (
        "For copper you submit, a pad blocks its side, a paste opening only vias, "
        "and a through-hole or unlisted pad every layer; list an unused pad with an empty net to free the other layers.")


@pytest.mark.parametrize("layers", [2, 4])
def test_router_limit_reason_explains_four_layer_export(design, layers):
    design.update(width=61, layers=layers)
    result = layout_geometry.board(design)["automatic_router"]
    assert not result["within_limits"]
    assert "pcb_route_export" in result["reason"]
    advice = "Switch this one to four layers with pcb_board first."
    assert (advice in result["reason"]) == (layers == 2)


def test_own_copper_note_describes_through_hole_ground_exception():
    note = layout_geometry.rules({})["own_copper"]["note"]
    assert "GND" in note and "through-hole" in note and "plane" in note
    pads = [{"net": "GND", "shape": box(x, 5, x + 1, 6), "front": True, "through": True} for x in (5, 10)]
    assert not routed.validate({"segments": [], "vias": []}, pads, [], 20, 20)[2]
    pads[0]["through"] = False
    assert routed.validate({"segments": [], "vias": []}, pads, [], 20, 20)[2]


def test_a_footprint_reports_pads_courtyard_and_kind(design):
    result = layout_geometry.footprint("X:Y")
    assert result["usable"]
    assert result["courtyard"] == [-2, -2, 2, 2]
    assert [pad["kind"] for pad in result["pads"]] == ["smd", "through", "aperture"]
    assert result["pads"][0] == {"number": "1", "kind": "smd", "x": 1, "y": 0, "width": 1, "height": 0.6}


@pytest.mark.parametrize("identifier", ["X:Missing", "..:x", "X:Bad"])
def test_an_unusable_footprint_says_why(design, identifier, tmp_path):
    result = layout_geometry.footprint(identifier)
    assert not result["usable"]
    assert result["reason"]
    assert str(tmp_path) not in result["reason"]


def test_a_board_lists_pads_where_the_copper_check_expects_them(design, tmp_path):
    result = layout_geometry.board(design, ["J1", "J2"])
    start, end = [(item["pads"][0]["x"], item["pads"][0]["y"]) for item in result["components"]]
    assert start == (5, 6)
    assert result["components"][0]["pads"][0] == {
        "number": "1", "net": "A", "kind": "smd", "x": 5, "y": 6, "width": 0.6, "height": 1, "blocks": "F.Cu"
    }
    findings = engine.generate_route_candidate(
        design, {"segments": [["A", *start, *end, "F.Cu"]], "vias": []}, tmp_path
    )
    assert not [finding for finding in findings if finding["code"] == "invalid_routing"]


def test_an_unlisted_pad_blocks_every_layer_until_it_is_listed(design):
    design["components"][0]["pins"] = {}
    before = layout_geometry.board(design, ["J1"])["components"][0]["pads"][0]
    design["components"][0]["pins"] = {"1": ""}
    pads = layout_geometry.board(design, ["J1"])["components"][0]["pads"]
    after = pads[0]
    assert before["blocks"] == "all"
    assert after["blocks"] == "F.Cu"
    assert pads[1]["blocks"] == "all"
    assert pads[2]["blocks"] == "vias"
    assert before["net"] == after["net"] == ""
    design["layers"] = 2
    assert layout_geometry.board(design, ["J1"])["components"][0]["pads"][1]["blocks"] == "all"


def test_nets_are_split_by_what_they_need(design):
    design["components"][0]["pins"]["2"] = "VBAT_SNS"
    design["components"][1]["pins"]["1"] = "VLINK"
    result = layout_geometry.board(design)
    assert result["nets"] == {"power": ["VBAT_SNS"], "signal": [], "single_pad": ["A", "VLINK"]}


def test_the_reason_names_parts_without_a_usable_footprint(design):
    design["components"][0]["footprint"] = "X:Missing"
    result = layout_geometry.board(design)
    assert not result["automatic_router"]["within_limits"]
    assert "J1" in result["automatic_router"]["reason"]
    assert not result["components"][0]["usable"]
    assert result["components"][0] == {"ref": "J1", "footprint": "X:Missing", "x": 5, "y": 5, "rotation": 90,
                                       "usable": False, "reason": "Trace's KiCad library has no such footprint"}


def test_pads_come_only_for_the_parts_asked_for(design):
    complete = layout_geometry.board(design)
    assert complete["automatic_router"] == {"within_limits": True, "reason": None}
    filtered = layout_geometry.board(design, ["J1"])
    assert all("pads" not in item for item in complete["components"])
    assert complete["components"][0]["pad_count"] == 3
    assert (complete["components"][0]["x"], complete["components"][0]["y"]) == (5, 5)
    assert {key: value for key, value in filtered["components"][0].items() if key != "pads"} == complete["components"][0]
    assert len(filtered["components"][0]["pads"]) == 3
    assert layout_geometry.board(design, [])["components"] == []
    assert {key: value for key, value in filtered.items() if key != "components"} == {
        key: value for key, value in complete.items() if key != "components"
    }
    with pytest.raises(ValueError, match="J9"):
        layout_geometry.board(design, ["J9"])


def test_project_footprint_and_drill_details(design):
    design["components"] = [{**design["components"][0], "footprint": "Project:part"}]
    design["project_footprints"] = {"part": {
        "source": "datasheet", "courtyard": {"x": -2, "y": -2, "width": 4, "height": 4},
        "outline": {"x": -1, "y": -1, "width": 2, "height": 2},
        "pads": [{"number": "1", "x": 0, "y": 0, "width": 1, "height": 1, "shape": "circle", "drill": 0.5}],
    }}
    pad = layout_geometry.board(design, ["J1"])["components"][0]["pads"][0]
    assert pad["drill"] == {"axis_mm": [[5, 5]], "radius_mm": 0.25, "plated": True}
    assert layout_geometry.rules({})["hole_clearance_mm"] == 0.25


def test_bare_hole_blocks_all_layers_but_aperture_only_vias(design, tmp_path):
    footprint = tmp_path / "X.pretty" / "Y.kicad_mod"
    footprint.write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "" np_thru_hole circle (at 0 0) (size 1 1) (drill 1) (layers "*.Cu" "*.Mask")) '
        '(pad "" smd rect (at 2 0) (size 1 1) (layers "F.Paste")))'
    )
    design["components"] = [{**design["components"][0], "pins": {}, "assembly": "board-only"}]
    pads = layout_geometry.board(design, ["J1"])["components"][0]["pads"]
    assert [pad["blocks"] for pad in pads] == ["all", "vias"]


def test_undrilled_pad_keeps_original_center():
    from shapely.geometry import Polygon

    pad = {"number": "1", "shape": Polygon([(0, 0), (2, 0), (0, 1)]), "center": (1, 0.5),
           "stencil_only": False, "through": False}
    result = layout_geometry._pad(pad)
    assert (result["x"], result["y"]) == (1, 0.5)


def test_shifted_copper_reports_its_shifted_center(design, tmp_path):
    footprint = tmp_path / "X.pretty" / "Y.kicad_mod"
    footprint.write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" thru_hole circle (at 0 0) (size 3 3) (drill 1 (offset 0.3 0)) (layers "*.Cu" "*.Mask")))'
    )
    design["components"] = [design["components"][0]]
    pad = layout_geometry.board(design, ["J1"])["components"][0]["pads"][0]
    assert (pad["x"], pad["y"]) == (5, 5.3)
    assert pad["drill"]["axis_mm"] == [[5, 5]]
