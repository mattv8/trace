import json

import pytest
from pydantic import ValidationError

from tracecad.engine import Design, RoutedPathRule, Rules


def path(**changes):
    return {
        "id": "supply",
        "from_pad": "U1.1",
        "to_pad": "U2.1",
        "max_length_mm": 100.0,
        "max_vias": 2,
        **changes,
    }


@pytest.mark.parametrize("return_path", [
    None,
    {"from_pad": "U1.2", "to_pad": "U2.2"},
    {"from_pad": "U1.2", "to_plane": {"net": "GND", "layer": "In1.Cu"}},
])
def test_valid_rules_and_design_round_trip(return_path):
    rule = path(return_path=return_path)
    rules = Rules.model_validate({"routed_paths": [rule]})
    assert (rules.routed_paths[0].return_path is None) == (return_path is None)
    design = Design.model_validate({
        "name": "test-board", "width": 20, "height": 20, "layers": 2,
        "components": [{"ref": "U1", "value": "chip", "footprint": "Test:Chip", "x": 1, "y": 1, "pins": {"1": "VCC"}}],
        "rules": {"routed_paths": [rule]},
    })
    data = design.model_dump(mode="json", exclude_none=True)
    assert data["rules"]["routed_paths"][0]["from_pad"] == "U1.1"
    assert Design.model_validate_json(json.dumps(data)) == design
    assert "routed_paths" in Design.model_json_schema()["$defs"]["Rules"]["properties"]


def test_legacy_rules_serialization():
    rules = Rules.model_validate({"nets": {"GND": []}})
    assert rules.model_dump(mode="json") == {"nets": {"GND": []}, "pads": {}, "values": {}, "evidence": []}
    design = Design.model_validate({
        "name": "legacy", "width": 20, "height": 20, "layers": 2,
        "components": [{"ref": "U1", "value": "chip", "footprint": "Test:Chip", "x": 1, "y": 1, "pins": {"1": "GND"}}],
        "rules": {"nets": {"GND": []}},
    })
    assert design.model_dump(mode="json", exclude_none=True)["rules"] == rules.model_dump(mode="json")


@pytest.mark.parametrize(("changes", "message"), [
    ({"from_pad": "U2.1"}, "routed path endpoints must be distinct"),
    ({"id": "Invalid ID"}, "pattern"),
    ({"unexpected": 1}, "Extra inputs"),
    ({"return_path": {"from_pad": "U1.2"}}, "return_path must specify exactly one"),
    ({"return_path": {"from_pad": "U1.2", "to_pad": "U2.2", "to_plane": {"net": "GND", "layer": "F.Cu"}}},
     "return_path must specify exactly one"),
    ({"return_path": {"from_pad": "U1.2", "to_pad": "U1.2"}}, "return_path endpoints must be distinct"),
    ({"return_path": {"from_pad": "U1.2", "to_plane": {"net": "GND", "layer": "F.Cu", "extra": 1}}},
     "Extra inputs"),
    ({"return_path": {"from_pad": "U1.2", "to_pad": "U2.2", "extra": 1}}, "Extra inputs"),
])
def test_invalid_rules(changes, message):
    with pytest.raises(ValidationError, match=message):
        RoutedPathRule.model_validate(path(**changes))


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf"), True, 10000.1])
def test_invalid_length(value):
    with pytest.raises(ValidationError):
        RoutedPathRule.model_validate(path(max_length_mm=value))


@pytest.mark.parametrize("value", [-1, True, 1.5, 1001])
def test_invalid_vias(value):
    with pytest.raises(ValidationError):
        RoutedPathRule.model_validate(path(max_vias=value))


def test_limits_and_duplicate_ids():
    assert RoutedPathRule.model_validate(path(max_length_mm=10000, max_vias=1000))
    with pytest.raises(ValidationError, match="duplicate routed_path rule ID"):
        Rules.model_validate({"routed_paths": [path(), path()]})
    with pytest.raises(ValidationError):
        Rules.model_validate({"routed_paths": [path(id=f"rule-{n}") for n in range(129)]})
    with pytest.raises(ValidationError, match="Extra inputs"):
        Rules.model_validate({"routed_paths": [path()], "extra": 1})
