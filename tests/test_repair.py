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
    assert result["routing"]["segments"][:2] == routing["segments"]
    assert result["routing"]["vias"][:1] == routing["vias"]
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


def test_area_does_not_delete_selected_copper_outside_it(board):
    routing = {"segments": [["SENSOR", 2, 5, 3, 5, "F.Cu"]], "vias": []}
    result = repair(board, routing, ["SENSOR"], [2.5, 4, 18, 6])
    assert "routing" not in result
