import pytest
from pydantic import ValidationError

from tracecad.enclosure import Enclosure, report


def box(id, low, high, **extra):
    return {"id": id, "min": low, "max": high, **extra}


def design():
    return {
        "width": 10, "height": 8,
        "components": [{"ref": "J1", "x": 2, "y": 3, "rotation": 90}],
        "enclosure": {
            "origin": [10, 20, 5], "rotation": 90, "thickness": 1.6,
            "walls": [], "cutouts": [], "obstacles": [],
            "parts": [
                box("plug", [0, 0, 0], [2, 1, 1], ref="J1", kind="plug"),
                box("body", [0, 0, 2], [1, 1, 3], ref="J1", kind="component"),
            ],
        },
    }


def test_rotation_applies_to_board_and_footprint():
    result = report(design())
    assert result["envelopes"]["board"]["min"] == [2, 20, 3.4]
    assert result["envelopes"]["parts"][0]["min"] == [5, 21, 5]
    assert result["envelopes"]["parts"][0]["max"] == [7, 22, 6]


@pytest.mark.parametrize(("rotation", "low", "high"), [
    (0, [10, 20, 3.4], [20, 28, 5]),
    (90, [2, 20, 3.4], [10, 30, 5]),
    (180, [0, 12, 3.4], [10, 20, 5]),
    (270, [10, 10, 3.4], [18, 20, 5]),
])
def test_board_rotation(rotation, low, high):
    data = design()
    data["enclosure"]["rotation"] = rotation
    board = report(data)["envelopes"]["board"]
    assert board["min"] == low
    assert board["max"] == high


def test_wall_cutout_and_obstacle_intersections():
    data = design()
    data["enclosure"]["walls"] = [box("wall", [5, 21, 5], [7, 22, 6])]
    data["enclosure"]["cutouts"] = [box("hole", [5, 21, 5], [7, 22, 6])]
    assert report(data)["status"] == "clear"
    data["enclosure"]["cutouts"][0]["max"][0] = 6
    result = report(data)
    assert result["status"] == "interference"
    assert result["findings"][0]["depth_mm"] == 1
    assert result["findings"][0]["ref"] == "J1"


def test_cutout_splits_wall_intersection_into_multiple_pieces():
    data = design()
    data["enclosure"]["walls"] = [box("wall", [5, 21, 5], [7, 22, 6])]
    data["enclosure"]["cutouts"] = [box("hole", [5.5, 21, 5], [6.5, 22, 6])]
    findings = report(data)["findings"]
    assert [item["intersection"] for item in findings] == [
        {"min": [5, 21, 5], "max": [5.5, 22, 6]},
        {"min": [6.5, 21, 5], "max": [7, 22, 6]},
    ]


@pytest.mark.parametrize(("part_count", "incomplete"), [(64, False), (65, True)])
def test_interference_findings_cap(part_count, incomplete):
    data = design()
    data["enclosure"]["obstacles"] = [box(f"obstacle{i}", [5, 21, 5], [7, 22, 6]) for i in range(64)]
    data["enclosure"]["parts"] = [
        box(f"part{i}", [0, 0, 0], [2, 1, 1], ref="J1", kind="component")
        for i in range(part_count)
    ]
    result = report(data)
    assert len(result["findings"]) == 4096
    assert result["incomplete"] is incomplete


def test_missing_component_envelope_is_unknown():
    data = design()
    data["components"].append({"ref": "R1", "x": 1, "y": 1, "rotation": 0})
    assert report(data)["unknown_refs"] == ["R1"]
    assert report(data)["status"] == "unknown"


def test_board_intersects_obstacle():
    data = design()
    data["enclosure"]["obstacles"] = [box("battery", [3, 21, 3], [4, 22, 4])]
    assert report(data)["status"] == "interference"


def test_pin_intersects_battery_below_board():
    data = design()
    data["enclosure"]["parts"].append(box("pin", [0, 0, -4], [1, 1, -2], ref="J1", kind="pin"))
    data["enclosure"]["obstacles"] = [box("battery", [6, 21, 0], [7, 22, 3])]
    finding = next(f for f in report(data)["findings"] if f["kind"] == "pin")
    assert finding["obstacle_id"] == "battery"
    assert finding["depth_mm"] == 1


def test_pin_without_body_does_not_claim_clear():
    data = design()
    data["enclosure"]["parts"] = data["enclosure"]["parts"][:1]
    assert report(data)["unknown_refs"] == ["J1"]


@pytest.mark.parametrize("change", [
    {"origin": [0, float("nan"), 0]}, {"thickness": 0}, {"rotation": 45},
    {"walls": [box("x", [0, 0, 0], [0, 1, 1])]},
    {"walls": [box("plug", [0, 0, 0], [1, 1, 1])]},
])
def test_invalid_enclosure_rejected(change):
    data = design()["enclosure"] | change
    with pytest.raises(ValidationError):
        Enclosure.model_validate(data)
