import copy

import pytest
import sexpdata
from pydantic import ValidationError

from tracecad import pcb
from tracecad.engine import Design
from tracecad.project_footprints import ProjectFootprint, footprint_node


@pytest.fixture
def definition():
    return {
        "source": "Maker datasheet, page 5",
        "courtyard": {"x": -3, "y": -3, "width": 6, "height": 6},
        "outline": {"x": -2, "y": -2, "width": 4, "height": 4},
        "pads": [
            {"number": "1", "x": -1, "y": 0, "width": 1, "height": 1, "shape": "circle"},
            {"number": "A2", "x": 1, "y": 0, "width": 1, "height": 2, "shape": "oval", "drill": 0.5},
        ],
    }


def test_native_node_roundtrip_and_geometry(definition):
    node = footprint_node("example", definition)
    assert sexpdata.loads(sexpdata.dumps(node)) == node
    component = {"footprint": "Project:example", "x": 10, "y": 20, "pins": {"1": "a", "A2": "b"}}
    pads = [part for part in node if isinstance(part, list) and str(part[0]) == "pad"]
    assert [str(pad[2]) for pad in pads] == ["smd", "thru_hole"]
    assert [pcb._pad_geometry(pad, component)[1] for pad in pads] == [(9, 20), (11, 20)]
    assert pcb._courtyard(node, component).bounds == (7, 17, 13, 23)
    assert footprint_node("example", definition) == node


@pytest.mark.parametrize(("path", "value"), [
    (("source",), ""), (("source",), "line\nbreak"), (("source",), "x" * 513),
    (("courtyard", "x"), float("nan")), (("outline", "width"), float("inf")),
    (("outline", "height"), 0.049), (("outline", "x"), 301),
    (("outline", "x"), 2), (("pads", 0, "x"), 3),
    (("pads", 0, "number"), "bad/path"), (("pads", 0, "shape"), "roundrect"),
    (("pads", 0, "width"), 2), (("pads", 1, "drill"), 1.1),
    (("pads", 1, "drill"), 0), (("pads", 1, "number"), "1"),
    (("pads",), []), (("pads",), [{}] * 257),
    (("outline", "file"), "other.kicad_mod"), (("path",), "/tmp/a"),
])
def test_rejects_invalid_definitions(definition, path, value):
    changed = copy.deepcopy(definition)
    target = changed
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValidationError):
        ProjectFootprint.model_validate(changed)


@pytest.mark.parametrize("identifier", ["../bad", "", "Foo", "a" * 41])
def test_rejects_invalid_identifiers(definition, identifier):
    with pytest.raises(ValueError):
        footprint_node(identifier, definition)


def test_containment_respects_native_precision(definition):
    definition["courtyard"] = {"x": -0.3, "y": -0.3, "width": 0.6, "height": 0.6}
    definition["outline"] = {"x": -0.3, "y": -0.3, "width": 0.6, "height": 0.6}
    definition["pads"] = [{"number": "1", "x": 0.2, "y": 0, "width": 0.2, "height": 0.2, "shape": "rect"}]
    ProjectFootprint.model_validate(definition)
    definition["pads"][0]["x"] = 0.200002
    with pytest.raises(ValidationError, match="pads must fit"):
        ProjectFootprint.model_validate(definition)


def test_placed_pad_budget_counts_each_instance_and_other_pins(definition):
    definition["pads"] = [
        {"number": str(i), "x": 0, "y": 0, "width": 1, "height": 1, "shape": "rect"}
        for i in range(256)
    ]
    design = {
        "name": "test", "width": 20, "height": 20, "layers": 2,
        "project_footprints": {"example": definition},
        "components": [
            {"ref": f"U{i}", "value": "part", "footprint": "Project:example",
             "x": 1, "y": 1, "pins": {"0": ""}}
            for i in range(8)
        ],
    }
    Design.model_validate(design)
    design["components"].append(
        {"ref": "R1", "value": "part", "footprint": "Other:part", "x": 1, "y": 1, "pins": {"1": ""}}
    )
    with pytest.raises(ValidationError, match="2048"):
        Design.model_validate(design)


def test_connected_pin_budget_retains_existing_message(definition):
    design = {
        "name": "test", "width": 20, "height": 20, "layers": 2,
        "components": [
            {"ref": f"U{i}", "value": "part", "footprint": "Other:part", "x": 1, "y": 1,
             "pins": {str(pin): "" for pin in range(256)}}
            for i in range(9)
        ],
    }
    with pytest.raises(ValidationError, match="design exceeds 2048 connected pins"):
        Design.model_validate(design)
