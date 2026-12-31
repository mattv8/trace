import pytest

from tracecad import multilayer
from tracecad.repair import repair


@pytest.fixture
def board(tmp_path, monkeypatch):
    library = tmp_path / "X.pretty"
    library.mkdir()
    (library / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 0.6 0.6) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    def part(ref, x, y, net):
        return {"ref": ref, "value": "Test", "footprint": "X:Y",
                "x": x, "y": y, "pins": {"1": net}}
    return {"name": "test", "width": 20, "height": 20, "layers": 4,
            "components": [part("U1", 3, 5, "SENSOR"), part("U2", 17, 5, "SENSOR"),
                           part("U3", 3, 10, "USB_D+"), part("U4", 17, 12, "USB_D+"),
                           part("U5", 3, 13, "USB_D-"), part("U6", 17, 13, "USB_D-")]}


def test_selected_net_is_repaired_without_changing_usb_copper(board):
    routing = {"segments": [["USB_D+", 3, 10, 17, 12, "F.Cu"],
                            ["USB_D-", 3, 13, 17, 13, "B.Cu"]],
               "vias": [["USB_D+", 10, 11]]}
    result = repair(board, routing, ["SENSOR"])
    assert not result["findings"]
    assert sorted(segment for segment in result["routing"]["segments"] if segment[0] != "SENSOR") == sorted(routing["segments"])
    assert sorted(via for via in result["routing"]["vias"] if via[0] != "SENSOR") == sorted(routing["vias"])
    assert any(segment[0] == "SENSOR" for segment in result["routing"]["segments"])


def test_invalid_requests_are_refused(board):
    assert "routing" not in repair(board, {"segments": [], "vias": []}, [], None)
    assert "routing" not in repair(board, {"segments": [], "vias": []}, ["SENSOR"], [3, 5, 2, 6])


def test_large_pad_count_is_not_whole_board_router_limit(board):
    template = board["components"][0]
    board["components"].extend({**template, "ref": f"X{i}", "x": 1 + (i % 20) * .85,
                                "y": 15 + (i // 20) * .2, "pins": {"1": ""}}
                               for i in range(301))
    result = repair(board, {"segments": [], "vias": []}, ["SENSOR"])
    assert "routing" in result


def test_fixed_copper_wall_blocks_all_routed_layers_and_names_obstacles(board):
    wall = [["USB_D+", 10, 0, 10, 20, layer] for layer in ("F.Cu", "In2.Cu", "B.Cu")]
    result = repair(board, {"segments": wall, "vias": []}, ["SENSOR"])
    assert "routing" not in result
    assert result["findings"][0]["code"] == "route_blocked"
    assert "USB_D+" in result["findings"][0]["message"]
    assert "(10, 5)" in result["findings"][0]["message"]


def test_blocked_finding_ranks_nearby_copper_ahead_of_distant_records(board):
    distant = [["USB_D-", 1 + i * 0.5, 18, 1.2 + i * 0.5, 18, "F.Cu"] for i in range(15)]
    wall = [["USB_D+", 10, 0, 10, 20, layer] for layer in ("F.Cu", "In2.Cu", "B.Cu")]
    finding = repair(board, {"segments": distant + wall, "vias": [["USB_D-", 11, 5]]}, ["SENSOR"])["findings"][0]
    assert "nearby" in finding["message"].lower()
    assert any(row == {"net": "USB_D+", "layer": "F.Cu", "x": 10.0, "y": 5.0, "kind": "segment"}
               for row in finding["obstacles"])
    assert {"net": "USB_D-", "layer": "all", "x": 11.0, "y": 5.0, "kind": "via"} in finding["obstacles"]
    assert len(finding["obstacles"]) <= 12


def test_blocked_finding_includes_nearby_keepout(board):
    board["constraints"] = {"keepouts": [{"x": 9, "y": 0, "width": 2, "height": 20}]}
    board["components"].append({**board["components"][2], "ref": "U7", "x": 7, "y": 5})
    finding = repair(board, {"segments": [], "vias": []}, ["SENSOR"])["findings"][0]
    assert any(row["kind"] == "keepout" and row["layer"] == "all" for row in finding["obstacles"])
    assert any(row["kind"] == "pad" and row["net"] == "USB_D+" for row in finding["obstacles"])


def test_search_budget_is_reported_without_partial_routing(board, monkeypatch):
    monkeypatch.setattr(multilayer, "MAX_EXPANSIONS", 0)
    result = repair(board, {"segments": [], "vias": []}, ["SENSOR"])
    assert "routing" not in result
    assert result["findings"][0]["code"] == "route_budget"


def test_repair_area_must_cover_the_offset_land(board, tmp_path):
    (tmp_path / "X.pretty/Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" thru_hole rect (at 0 0) (size 1.5 1.5) (drill 0.6 (offset 0.4 0)) (layers "*.Cu" "*.Mask")))'
    )
    routing = {"segments": [], "vias": []}
    clipped = repair(board, routing, ["SENSOR"], [2, 4, 18, 6])
    assert "routing" not in clipped
    assert clipped["findings"][0]["code"] == "invalid_repair"
    inside = repair(board, routing, ["SENSOR"], [2, 4, 18.2, 6])
    assert not inside["findings"]


def test_area_does_not_delete_selected_copper_outside_it(board):
    routing = {"segments": [["SENSOR", 2, 5, 3, 5, "F.Cu"]], "vias": []}
    result = repair(board, routing, ["SENSOR"], [2.5, 4, 18, 6])
    assert "routing" not in result


@pytest.mark.parametrize("segment", [
    ["SENSOR", 2.05, 4.5, 4, 4.5, "F.Cu"],
    ["SENSOR", 16, 5.5, 17.95, 5.5, "F.Cu"],
    ["SENSOR", 4, 4.05, 5, 4.05, "F.Cu"],
    ["SENSOR", 4, 5.95, 5, 5.95, "F.Cu"],
    ["SENSOR", 2.05, 4.05, 4, 5, "F.Cu"],
])
def test_area_rejects_track_copper_over_boundary(board, segment):
    result = repair(board, {"segments": [segment], "vias": []}, ["SENSOR"], [2, 4, 18, 6])
    assert "routing" not in result
    assert result["findings"][0]["code"] == "invalid_repair"


@pytest.mark.parametrize("x,y", [(2.2, 5), (17.8, 5), (10, 4.2), (10, 5.8)])
def test_area_rejects_via_annulus_over_boundary(board, x, y):
    result = repair(board, {"segments": [], "vias": [["SENSOR", x, y]]}, ["SENSOR"], [2, 4, 18, 6])
    assert "routing" not in result
    assert result["findings"][0]["code"] == "invalid_repair"


def test_area_uses_power_track_width(board):
    for component in board["components"][:2]:
        component["pins"]["1"] = "VCC"
    routing = {"segments": [["VCC", 5, 4.12, 6, 4.12, "F.Cu"]], "vias": []}
    assert "routing" not in repair(board, routing, ["VCC"], [2, 4, 18, 6])


@pytest.mark.parametrize("top,track_y,via_y", [(4, 4.1, 4.3), (1.1, 1.2, 1.4)])
def test_area_accepts_copper_touching_boundary_and_contains_proposal(board, top, track_y, via_y):
    area = [2, top, 18, 6]
    routing = {"segments": [["SENSOR", 5, track_y, 6, track_y, "F.Cu"]],
               "vias": [["SENSOR", 10, via_y]]}
    result = repair(board, routing, ["SENSOR"], area)
    assert not result["findings"]
    for net, x1, y1, x2, y2, _ in result["routing"]["segments"]:
        radius = multilayer.FOUR_LAYERS.track_width(net) / 2
        assert area[0] <= min(x1, x2) - radius and max(x1, x2) + radius <= area[2]
        assert area[1] <= min(y1, y2) - radius and max(y1, y2) + radius <= area[3]
    for _, x, y in result["routing"]["vias"]:
        assert area[0] <= x - multilayer.VIA_RADIUS_MM and x + multilayer.VIA_RADIUS_MM <= area[2]
        assert area[1] <= y - multilayer.VIA_RADIUS_MM and y + multilayer.VIA_RADIUS_MM <= area[3]


def test_area_contains_new_vias_when_route_changes_layer(board):
    area = [2, 2, 18, 8]
    routing = {"segments": [["USB_D+", 10, 2, 10, 8, "F.Cu"]], "vias": []}
    result = repair(board, routing, ["SENSOR"], area)
    assert not result["findings"]
    assert result["routing"]["vias"]
    for _, x, y in result["routing"]["vias"]:
        assert area[0] <= x - multilayer.VIA_RADIUS_MM and x + multilayer.VIA_RADIUS_MM <= area[2]
        assert area[1] <= y - multilayer.VIA_RADIUS_MM and y + multilayer.VIA_RADIUS_MM <= area[3]
