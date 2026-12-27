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


def with_unlisted_pads(path, names, *net):
    root = sexpdata.loads(path.read_text())
    footprint = next(x for x in root if isinstance(x, list) and x and str(x[0]) == "footprint")
    unconnected = [item for item in pads(root)[0]
                   if not (isinstance(item, list) and item and str(item[0]) == "net")]
    for name in names:
        footprint.append([unconnected[0], name, *unconnected[2:], *([[sexpdata.Symbol("net"), *net]] if net else [])])
    path.write_text(sexpdata.dumps(root))


def test_unconnected_pads_that_the_design_does_not_list_are_named_and_are_no_mismatch(tmp_path):
    path = board(tmp_path)
    with_unlisted_pads(path, ["10", "MP", "9", "MP"])
    assert board_parity(design(), path) == [{
        "severity": "warning", "code": "unlisted_pads", "ref": "R1",
        "message": "R1 has pads that the design does not list: 9, 10, MP. They are unconnected; "
                   "give each an empty net if that is intended.",
    }]


def test_a_long_list_of_unlisted_pads_is_cut(tmp_path):
    path = board(tmp_path)
    with_unlisted_pads(path, [str(number) for number in range(3, 40)])
    message = board_parity(design(), path)[0]["message"]
    assert "3, 4, 5," in message and "31, 32, and 7 more. They are unconnected" in message


def test_a_connected_pad_that_the_design_does_not_list_is_a_mismatch(tmp_path):
    path = board(tmp_path)
    ground = next(item for item in pads(sexpdata.loads(path.read_text()))[0]
                  if isinstance(item, list) and item and str(item[0]) == "net")
    with_unlisted_pads(path, ["MP"], *ground[1:])
    with_unlisted_pads(path, ["MP"])
    assert board_parity(design(), path) == [{
        "severity": "error", "code": "simulation_parity_mismatch",
        "message": "The PCB does not match the simulation design: R1.MP is on GND, but the design does not list it.",
    }]


@pytest.mark.parametrize("name_only", [False, True])
def test_an_unlisted_pad_on_a_no_connect_net_is_a_mismatch(tmp_path, name_only):
    path = board(tmp_path)
    if name_only:
        path.write_text(sexpdata.dumps(name_only_board(path)))
    listed = design()
    del listed["components"][0]["pins"]["2"]
    assert board_parity(listed, path)[0]["message"] == (
        "The PCB does not match the simulation design: R1.2 is on unconnected-(R1-Pad2), but the design does not list it.")


def test_the_order_of_pads_on_the_board_does_not_change_the_finding(tmp_path):
    found = []
    for names in (["4", "04", "3"], ["3", "04", "4"]):
        path = board(tmp_path)
        with_unlisted_pads(path, names)
        found.append(board_parity(design(), path))
    assert found[0] == found[1]
    assert "3, 04, 4." in found[0][0]["message"]


def test_pads_that_share_a_number_are_one_difference(tmp_path):
    changed = design()
    changed["components"][0]["pins"]["MP"] = "VCC"
    path = board(tmp_path)
    with_unlisted_pads(path, ["MP", "MP", "MP"])
    assert board_parity(changed, path)[0]["message"] == (
        "The PCB does not match the simulation design: R1.MP is unconnected, not on VCC.")


def test_a_long_list_of_missing_pads_is_cut(tmp_path):
    changed = design()
    changed["components"][0]["pins"] |= {str(number): "GND" for number in range(3, 40)}
    assert board_parity(changed, board(tmp_path))[0]["message"].endswith("31, 32, and 7 more.")


def test_the_message_names_the_first_differences_and_counts_the_rest(tmp_path):
    path = board(tmp_path)
    changed = design()
    changed["components"][0]["pins"] = {"1": "VCC", "2": "OUT", "3": "GND", "4": "", "5": "A", "6": "B", "7": "C"}
    changed["components"].append({**changed["components"][0], "ref": "R2"})
    message = board_parity(changed, path)[0]["message"]
    assert message == ("The PCB does not match the simulation design: R1 has no pad 3, 4, 5, 6, 7; R1.1 is on GND, not on VCC; "
                       "R1.2 is unconnected, not on OUT; R2 is missing.")
    many = design()
    many["components"].extend({**design()["components"][0], "ref": f"R{number}"} for number in range(2, 12))
    assert board_parity(many, path)[0]["message"].endswith("R4 is missing; and 5 more.")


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


def board_with_mp_pads(path, names, numbers=None):
    root = sexpdata.loads(path.read_text())
    footprint = next(x for x in root if isinstance(x, list) and x and str(x[0]) == "footprint")
    template = pads(root)[1]
    for index, (number, name) in enumerate(zip(numbers or ["MP"] * len(names), names), start=100):
        pad = copy.deepcopy(template)
        pad[1] = number
        net = next(x for x in pad if isinstance(x, list) and x and str(x[0]) == "net")
        net[:] = [sexpdata.Symbol("net"), index, name]
        root.append([sexpdata.Symbol("net"), index, name])
        footprint.append(pad)
    path.write_text(sexpdata.dumps(root))


@pytest.mark.parametrize("count,name_only", [(2, False), (3, False), (2, True), (3, True)])
def test_same_number_no_connect_pads_have_separate_nets(tmp_path, count, name_only):
    path = board(tmp_path)
    base = "unconnected-(R1-PadMP)"
    board_with_mp_pads(path, [base, *(f"{base}_{i}" for i in range(1, count))])
    expected = design()
    expected["components"][0]["pins"]["MP"] = ""
    if name_only:
        path.write_text(sexpdata.dumps(name_only_board(path)))
    assert board_parity(expected, path) == []


@pytest.mark.parametrize("numbers,name", [(["MP", "MP"], "unconnected-(R1-PadMP)"),
                                         (["MP", "2"], "unconnected-(R1-PadMP)_1")])
def test_shared_no_connect_net_is_a_mismatch(tmp_path, numbers, name):
    path = board(tmp_path)
    board_with_mp_pads(path, [name, name], numbers)
    expected = design()
    expected["components"][0]["pins"]["MP"] = ""
    finding = board_parity(expected, path)[0]
    assert finding["code"] == "simulation_parity_mismatch"
    assert f"R1.MP is not the only pad on {name}" in finding["message"]


@pytest.mark.parametrize("suffix", ["_0", "_01", "_x", "_1_1", "1"])
def test_invalid_no_connect_suffix_is_a_mismatch(tmp_path, suffix):
    path = board(tmp_path)
    board_with_mp_pads(path, ["unconnected-(R1-PadMP)" + suffix])
    expected = design()
    expected["components"][0]["pins"]["MP"] = ""
    assert board_parity(expected, path)[0]["code"] == "simulation_parity_mismatch"


def test_no_connect_net_named_for_another_pad_is_a_mismatch(tmp_path):
    path = board(tmp_path)
    board_with_mp_pads(path, ["unconnected-(R1-PadMP)_1"], ["2"])
    assert board_parity(design(), path)[0]["code"] == "simulation_parity_mismatch"


def test_unlisted_pad_on_suffixed_no_connect_net_is_a_mismatch(tmp_path):
    path = board(tmp_path)
    board_with_mp_pads(path, ["unconnected-(R1-PadMP)_1"])
    finding = board_parity(design(), path)[0]
    assert finding["code"] == "simulation_parity_mismatch"
    assert "R1.MP is on unconnected-(R1-PadMP)_1, but the design does not list it" in finding["message"]


def test_suffixed_real_net_is_a_mismatch(tmp_path):
    path = board(tmp_path)
    board_with_mp_pads(path, ["GND_1"], ["1"])
    assert board_parity(design(), path)[0]["code"] == "simulation_parity_mismatch"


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
