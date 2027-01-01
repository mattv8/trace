import copy
import math

import pytest
import sexpdata
from pydantic import ValidationError

from tracecad.pcb import generate_pcb
from tracecad.project_footprints import ProjectFootprint, footprint_node
from tracecad.sim import models
from tracecad.sim.parity import board_parity, manufacturing_parity


def definition():
    return {
        "source": "Package drawing",
        "courtyard": {"x": -5, "y": -5, "width": 10, "height": 10},
        "outline": {"x": -4, "y": -4, "width": 8, "height": 8},
        "pads": [
            {"number": "1", "x": -2, "y": 0, "width": 1, "height": 1, "shape": "rect"},
            {"number": "1", "x": 2, "y": 0, "width": 1, "height": 1, "shape": "rect"},
        ],
    }


def test_disjoint_lands_share_one_number():
    node = footprint_node("shared", definition())
    assert [pad[1] for pad in node if isinstance(pad, list) and str(pad[0]) == "pad"] == ["1", "1"]


@pytest.mark.parametrize("x", [-2, -1.5, -1])
def test_same_number_lands_must_not_touch(x):
    data = copy.deepcopy(definition())
    data["pads"][1]["x"] = x
    with pytest.raises(ValidationError):
        ProjectFootprint.model_validate(data)


@pytest.mark.parametrize(("offset", "valid"), [((0.8, 0.8), True), ((0.6, 0.8), False), ((0.5, 0.5), False)])
def test_diagonal_circle_lands_are_checked_by_copper_shape(offset, valid):
    data = definition()
    for pad in data["pads"]:
        pad.update(shape="circle", x=0, y=0)
    data["pads"][1]["x"], data["pads"][1]["y"] = offset
    if valid:
        ProjectFootprint.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            ProjectFootprint.model_validate(data)


@pytest.mark.parametrize(("separation", "valid"), [(0.5, True), (0.4, False), (0.3, False)])
def test_rotated_rectangles_must_not_touch(separation, valid):
    data = definition()
    for pad in data["pads"]:
        pad.update(shape="rect", width=2, height=0.4, angle=45, x=0, y=0)
    offset = separation / math.sqrt(2)
    data["pads"][1].update(x=offset, y=offset)
    if valid:
        ProjectFootprint.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            ProjectFootprint.model_validate(data)


@pytest.mark.parametrize("compare", [board_parity, manufacturing_parity])
def test_project_singleton_cannot_gain_a_second_land(tmp_path, compare):
    data = definition()
    data["pads"].pop()
    part = {"ref": "U1", "footprint": "Project:shared", "pins": {"1": "GND"}}
    design = {"components": [part], "project_footprints": {"shared": data}}
    s = sexpdata.Symbol
    pad = [s("pad"), "1", s("smd"), s("rect"), [s("at"), -2, 0],
           [s("size"), 1, 1], [s("layers"), "F.Cu", "F.Paste", "F.Mask"], [s("net"), 1, "GND"]]
    footprint = [s("footprint"), "Project:shared", [s("property"), "Reference", "U1"], pad]
    root = [s("kicad_pcb"), [s("net"), 1, "GND"], footprint]
    path = tmp_path / "board.kicad_pcb"
    path.write_text(sexpdata.dumps(root))
    assert compare(design, path) == []
    extra = copy.deepcopy(pad)
    extra[4][1] = 2
    footprint.append(extra)
    path.write_text(sexpdata.dumps(root))
    assert compare(design, path)[0]["code"].endswith("_parity_mismatch")


@pytest.mark.parametrize("rotation", [0, 90])
def test_generated_lands_and_model_use_one_logical_pin(tmp_path, rotation):
    geometry = definition()
    geometry["pads"].append({"number": "2", "x": 0, "y": 2, "width": 1, "height": 1, "shape": "rect"})
    part = {"ref": "R1", "value": "1k", "footprint": "Project:shared",
            "x": 10, "y": 10, "rotation": rotation, "pins": {"1": "A", "2": "B"}}
    design = {"width": 40, "height": 40, "layers": 2, "components": [part],
              "project_footprints": {"shared": geometry}}
    path = tmp_path / "board.kicad_pcb"
    assert not [finding for finding in generate_pcb(design, path) if finding["severity"] == "error"]
    root = sexpdata.loads(path.read_text())
    footprint = next(node for node in root if isinstance(node, list) and str(node[0]) == "footprint")
    pads = [node for node in footprint if isinstance(node, list) and str(node[0]) == "pad"]
    assert [pad[1] for pad in pads].count("1") == 2
    assert board_parity(design, path) == []
    manifest = models.resolve(part, {"model": "resistor", "pin_map": {"p": "1", "n": "2"}})
    assert manifest["parameters"]["value"] == 1000


@pytest.mark.parametrize("mutation", ["missing", "extra", "size", "net", "offset"])
def test_parity_detects_changed_project_shared_lands(tmp_path, mutation):
    data = definition()
    part = {"ref": "U1", "footprint": "Project:shared", "pins": {"1": "GND"}}
    design = {"components": [part], "project_footprints": {"shared": data}}
    symbol = sexpdata.Symbol
    pads = [
        [symbol("pad"), "1", symbol("smd"), symbol("rect"), [symbol("at"), x, 0],
         [symbol("size"), 1, 1], [symbol("layers"), "F.Cu", "F.Paste", "F.Mask"],
         [symbol("net"), 1, "GND"]]
        for x in (-2, 2)
    ]
    footprint = [symbol("footprint"), "Project:shared", [symbol("layer"), "F.Cu"],
                 [symbol("at"), 0, 0], [symbol("property"), "Reference", "U1"], *pads]
    root = [symbol("kicad_pcb"), [symbol("net"), 1, "GND"], footprint]
    path = tmp_path / "board.kicad_pcb"
    path.write_text(sexpdata.dumps(root))
    assert board_parity(design, path) == []
    if mutation == "missing":
        footprint.remove(pads[1])
    elif mutation == "extra":
        footprint.append(copy.deepcopy(pads[1]))
    elif mutation == "size":
        pads[1][5][1] = 0.9
    elif mutation == "offset":
        pads[1].append([symbol("mystery_copper"), 1])
    else:
        pads[1][-1] = [symbol("net"), 2, "OTHER"]
        root.insert(2, [symbol("net"), 2, "OTHER"])
    path.write_text(sexpdata.dumps(root))
    assert board_parity(design, path)[0]["code"] == "simulation_parity_mismatch"


@pytest.mark.parametrize("mutation", ["missing", "extra", "size", "net"])
def test_parity_detects_changed_reviewed_stock_lands(tmp_path, mutation):
    s = sexpdata.Symbol
    pads = []
    for x in (-1.975, 0, 1.975):
        for y in (-1.975, 0, 1.975):
            chamfered = x == y == -1.975
            pad = [s("pad"), "49", s("smd"), s("roundrect" if chamfered else "rect"),
                   [s("at"), x, y], [s("size"), 1.45, 1.45],
                   [s("layers"), "F.Cu", "F.Mask", "F.Paste"],
                   *([[s("roundrect_rratio"), 0], [s("chamfer_ratio"), 0.41],
                      [s("chamfer"), s("top_left")]] if chamfered else []),
                   [s("net"), 1, "GND"]]
            pads.append(pad)
    footprint = [s("footprint"), "RF_Module:ESP32-C6-MINI-1",
                 [s("property"), "Reference", "U1"], *pads]
    root = [s("kicad_pcb"), [s("net"), 1, "GND"], footprint]
    design = {"components": [{"ref": "U1", "footprint": footprint[1], "pins": {"49": "GND"}}]}
    path = tmp_path / "stock.kicad_pcb"
    path.write_text(sexpdata.dumps(root))
    assert board_parity(design, path) == []
    if mutation == "missing":
        footprint.remove(pads[1])
    elif mutation == "extra":
        footprint.append(copy.deepcopy(pads[1]))
    elif mutation == "size":
        pads[1][5][1] = 1.4
    else:
        pads[1][-1] = [s("net"), 2, "OTHER"]
        root.insert(2, [s("net"), 2, "OTHER"])
    path.write_text(sexpdata.dumps(root))
    assert board_parity(design, path)[0]["code"] == "simulation_parity_mismatch"
