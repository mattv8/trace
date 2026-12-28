from copy import deepcopy

import pytest

from tracecad.placement import propose


@pytest.fixture
def footprint(tmp_path, monkeypatch):
    library = tmp_path / "Test.pretty"
    library.mkdir()
    (library / "Part.kicad_mod").write_text(
        '(footprint "Part" (layer "F.Cu")'
        ' (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd"))'
        ' (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))


def design(*positions, width=10, height=10):
    return {
        "width": width, "height": height, "constraints": {},
        "components": [
            {"ref": f"R{i}", "footprint": "Test:Part", "x": x, "y": y,
             "rotation": 0, "pins": {"1": "NET"}}
            for i, (x, y) in enumerate(positions, 1)
        ],
    }


def test_collision_resolved_without_mutating_input(footprint):
    board = design((3, 3), (3, 3))
    original = deepcopy(board)
    result = propose(board, [])
    assert board == original
    assert result["unplaced"] == []
    assert result["moved"] == ["R2"]
    assert result["design"]["components"][0] == original["components"][0]
    second = result["design"]["components"][1]
    assert abs(second["x"] - 3) > 2 or abs(second["y"] - 3) > 2
    assert second["pins"] == original["components"][1]["pins"]
    assert second["rotation"] == original["components"][1]["rotation"]
    assert propose(board, []) == result


def test_locked_component_is_reserved_before_other_components(footprint):
    board = design((3, 3), (3, 3))
    result = propose(board, ["R2"])
    assert result["unplaced"] == []
    assert result["moved"] == ["R1"]
    assert result["design"]["components"][1] == board["components"][1]


def test_impossible_and_keepout_report_unplaced(footprint):
    board = design((1, 1), (1, 1), width=2, height=2)
    board["constraints"]["keepouts"] = [{"x": 0, "y": 0, "width": 2, "height": 2}]
    result = propose(board, ["R1"])
    assert result["unplaced"] == ["R1", "R2"]
    assert result["moved"] == []


def test_unknown_footprint_does_not_claim_other_placements(footprint):
    board = design((2, 2), (7, 7))
    board["components"][0]["footprint"] = "Test:Missing"
    result = propose(board, [])
    assert result["unplaced"] == ["R1", "R2"]
    assert result["moved"] == []


def test_conflicting_locked_components_are_both_unplaced(footprint):
    board = design((3, 3), (3, 3))
    result = propose(board, ["R1", "R2"])
    assert result["unplaced"] == ["R1", "R2"]
    assert result["design"] == board


def test_movable_component_avoids_keepout_and_board_edge(footprint):
    board = design((1, 1), width=7, height=7)
    board["constraints"]["keepouts"] = [{"x": 0, "y": 0, "width": 3, "height": 3}]
    result = propose(board, [])
    assert result["unplaced"] == []
    component = result["design"]["components"][0]
    assert 1 <= component["x"] <= 6 and 1 <= component["y"] <= 6
    assert component["x"] - 1 > 3 or component["y"] - 1 > 3


def test_round_courtyard_can_be_placed(footprint, tmp_path):
    path = tmp_path / "Test.pretty/Part.kicad_mod"
    path.write_text(path.read_text().replace(
        '(fp_rect (start -1 -1) (end 1 1)', '(fp_circle (center 0 0) (end 1 0)'))
    assert propose(design((3, 3)), [])["unplaced"] == []
