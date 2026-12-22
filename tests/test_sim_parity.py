import copy

import pytest
import sexpdata

from tracecad.pcb import generate_pcb
from tracecad.sim.parity import board_parity


def design():
    return {
        "width": 40, "height": 40, "layers": 2,
        "components": [{
            "ref": "R1", "value": "1k", "footprint": "missing:part",
            "x": 10, "y": 10, "pins": {"1": "GND", "2": ""},
        }],
    }


def board(tmp_path):
    path = tmp_path / "board.kicad_pcb"
    generate_pcb(design(), path)
    return path


def pads(root):
    footprint = next(x for x in root if isinstance(x, list) and x and str(x[0]) == "footprint")
    return [x for x in footprint if isinstance(x, list) and x and str(x[0]) == "pad"]


def test_generated_board_matches_including_no_connect(tmp_path):
    assert board_parity(design(), board(tmp_path)) == []


def test_mismatch_and_duplicate_pad_are_detected(tmp_path):
    path = board(tmp_path)
    root = sexpdata.loads(path.read_text())
    pin = pads(root)[0]
    duplicate = copy.deepcopy(pin)
    net = next(x for x in duplicate if isinstance(x, list) and x and str(x[0]) == "net")
    net[2] = "wrong"
    footprint = next(x for x in root if isinstance(x, list) and x and str(x[0]) == "footprint")
    footprint.append(duplicate)
    path.write_text(sexpdata.dumps(root))
    assert board_parity(design(), path)


def test_missing_mapping_and_unreadable_board_are_detected(tmp_path):
    path = board(tmp_path)
    expected = design()
    expected["components"][0]["pins"]["3"] = "GND"
    assert board_parity(expected, path)
    path.write_text("(broken")
    assert board_parity(design(), path)


def test_no_connect_on_connected_net_is_rejected(tmp_path):
    path = board(tmp_path)
    root = sexpdata.loads(path.read_text())
    first, second = pads(root)
    first_net = next(x for x in first if isinstance(x, list) and x and str(x[0]) == "net")
    second_net = next(x for x in second if isinstance(x, list) and x and str(x[0]) == "net")
    second_net[:] = copy.deepcopy(first_net)
    path.write_text(sexpdata.dumps(root))
    assert board_parity(design(), path)


def name_only_board(path):
    root = sexpdata.loads(path.read_text())
    root[:] = [item for item in root if not (
        isinstance(item, list) and item and str(item[0]) == "net"
    )]
    for pad in pads(root):
        for item in pad:
            if isinstance(item, list) and item and str(item[0]) == "net":
                item[:] = [item[0], item[2]]
    return root


def test_kicad_name_only_nets_match_including_no_connect(tmp_path):
    path = board(tmp_path)
    path.write_text(sexpdata.dumps(name_only_board(path)))
    assert board_parity(design(), path) == []


@pytest.mark.parametrize("format", ["numbered", "name_only"])
def test_wrong_pad_net_blocks_parity_in_both_formats(tmp_path, format):
    path = board(tmp_path)
    root = name_only_board(path) if format == "name_only" else sexpdata.loads(path.read_text())
    first, second = pads(root)
    first_net = next(item for item in first if isinstance(item, list) and item and str(item[0]) == "net")
    second_net = next(item for item in second if isinstance(item, list) and item and str(item[0]) == "net")
    second_net[:] = copy.deepcopy(first_net)
    path.write_text(sexpdata.dumps(root))
    assert board_parity(design(), path)[0]["code"] == "simulation_parity_mismatch"


@pytest.mark.parametrize("assignment", [
    [sexpdata.Symbol("net"), 999, "GND"],
    [sexpdata.Symbol("net"), 1],
    [sexpdata.Symbol("net"), sexpdata.Symbol("GND")],
    [sexpdata.Symbol("net"), ""],
])
def test_unknown_or_malformed_net_assignment_fails_closed(tmp_path, assignment):
    path = board(tmp_path)
    root = sexpdata.loads(path.read_text())
    pad = pads(root)[0]
    net = next(item for item in pad if isinstance(item, list) and item and str(item[0]) == "net")
    net[:] = assignment
    path.write_text(sexpdata.dumps(root))
    assert board_parity(design(), path)[0]["code"] == "simulation_parity_unavailable"


def test_unknown_name_only_assignment_is_mismatch(tmp_path):
    path = board(tmp_path)
    root = name_only_board(path)
    net = next(item for item in pads(root)[0] if isinstance(item, list) and item and str(item[0]) == "net")
    net[1] = "unexpected"
    path.write_text(sexpdata.dumps(root))
    assert board_parity(design(), path)[0]["code"] == "simulation_parity_mismatch"
