import json
from pathlib import Path

import pytest

from tracecad.engine import Design

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "garage-controller"


def design():
    return json.loads((EXAMPLE / "design.json").read_text())


def test_groups_default_and_removed_references():
    data = design()
    data.pop("schematic_groups", None)
    assert Design.model_validate(data).schematic_groups == {}
    data["schematic_groups"] = {"Section": ["R999999"]}
    assert Design.model_validate(data).schematic_groups == {"Section": ["R999999"]}


@pytest.mark.parametrize("groups", [
    {"A": ["R1", "R1"]},
    {"A": ["R1"], "B": ["r1"]},
    {"A": ["../R1"]},
    {"A": ["R1234567"]},
    {"": ["R1"]},
    {"A": "R1"},
    {"A": [1]},
    [("A", ["R1"])],
    {f"Group {i}": [] for i in range(257)},
    {"A": [f"R{i}" for i in range(257)]},
    {"A": [f"R{i}" for i in range(256)], "B": ["R256"]},
])
def test_invalid_groups_rejected(groups):
    data = design()
    data["schematic_groups"] = groups
    with pytest.raises(ValueError):
        Design.model_validate(data)


def test_garage_groups_cover_combined_design_once():
    data = design()
    groups = data["schematic_groups"]
    refs = [ref for group in groups.values() for ref in group]
    components = data["components"][:]
    for filename in ("power.json", "usb.json"):
        components.extend(json.loads((EXAMPLE / filename).read_text())["components"])
    assert len(groups) in (9, 12)
    assert max(map(len, groups.values())) <= 10
    assert len(refs) == len(set(refs)) == len(components) == 57
    assert set(refs) == {component["ref"] for component in components}
    assert Design.model_validate(data).schematic_groups == groups
