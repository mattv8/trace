"""The board copies that kisi gets, and the mapping of its answers to places, pairs and neighbours."""

import json
import math
from pathlib import Path

import pytest
from kisi_stub import Stub

from tracecad import impedance
from tracecad.firmware import kisi
from tracecad.sim.parasitics.lines import CrossSection
from tracecad.sim.parasitics.stack import Stackup

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/interconnect/plane-feed"
STACK = json.loads((EXAMPLE / "stack.json").read_text())
TWO_LAYERS = {**STACK, "layers": {"F.Cu": [0.0, 0.035], "B.Cu": [1.565, 0.035]}, "permittivity": [4.5]}

PLANE = """(zone (net "GND") (layer "B.Cu") (filled_polygon (layer "B.Cu") (pts (xy 0 -5) (xy 10 -5) (xy 10 5) (xy 0 5))))"""
BOARD = """(kicad_pcb (version 20260206) (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user))
  (gr_text "a ) in a \\"text" (at 0 0))
  (segment (start 0 0) (end 4 0) (width 0.3) (layer "F.Cu") (net "A"))
  (segment (start 4 0) (end 4 1.2) (width 0.2) (layer "F.Cu") (net "A"))
  (segment (start 0 2) (end 3 2) (width 0.3) (layer "F.Cu") (net "B"))
  (segment (start 1 1) (end 2 1) (width 0.3) (layer "F.Cu") (net "GND"))
  %s)"""


@pytest.fixture
def stub(tmp_path, monkeypatch):
    made = Stub(tmp_path)
    monkeypatch.setattr(kisi, "SHA256", made.digest)
    monkeypatch.setattr(kisi, "NODE", made.node())
    monkeypatch.setenv("TRACE_KISI", str(made.program))
    monkeypatch.delenv("TRACE_EMULATOR_DIR", raising=False)
    return made


@pytest.fixture
def board(tmp_path):
    def write(text=BOARD % PLANE):
        path = tmp_path / "board.kicad_pcb"
        path.write_text(text)
        return path

    return write


def places(answer):
    return [(entry["layer"], entry["from_mm"], entry["to_mm"], entry["width_mm"], entry["ohm"]) for entry in answer["segments"]]


# --- places --------------------------------------------------------------------------------------

def test_every_trace_gets_its_impedance_with_its_place(stub, board):
    answer = impedance.calculate(board(), TWO_LAYERS, ["A"])["nets"]["A"]
    assert places(answer) == [("F.Cu", [0.0, 0.0], [4.0, 0.0], 0.3, 50.0), ("F.Cu", [4.0, 0.0], [4.0, 1.2], 0.2, 50.0)]
    assert {(entry["net"], entry["source"], entry["uncertainty_pct"]) for entry in answer["segments"]} == {("A", "kisi", 2.0)}
    assert (answer["state"], answer["reason"], answer["net"], answer["precise"]) == ("ready", None, "A", False)
    assert answer["crosstalk"] == [{"net": "B", "near_pct": 5.0, "far_pct": 1.0, "parallel_mm": 4.0, "gap_mm": 0.2,
                                    "edge_ps": 35}]


def test_a_change_of_impedance_starts_a_new_entry():
    pieces = tuple(impedance.Piece(track, "A", "F.Cu", (x, 0.0), (x + 1, 0.0), (x + 0.5, 0.0), 0.3, True)
                   for x, track in enumerate((0, 0, 0, 0, 1)))
    ohms = (50.0, 50.1, 60.0, None, 60.0)
    rows = [{"rough_formula_mm": 0, "worst": [{"net": f"x{index}", "z_mean": ohm}]}
            for index, ohm in enumerate(ohms) if ohm is not None]
    results = [{"name": "pieces", "net": None, "exit": 0, "ended": "complete", "output": json.dumps({"classes": rows})}]
    found = impedance._segments(pieces, results)["A"]
    assert [(entry["from_mm"][0], entry["to_mm"][0], entry["ohm"]) for entry in found] == [
        (0.0, 2.0, 50.05), (2.0, 3.0, 60.0), (4.0, 5.0, 60.0)]


def test_solved_fields_replace_the_formula(stub, board):
    answer = impedance.calculate(board(), TWO_LAYERS, ["A"], precise=True)["nets"]["A"]
    assert {(entry["ohm"], entry["uncertainty_pct"]) for entry in answer["segments"]} == {(51.0, 1.0)}
    assert answer["precise"] is True
    with pytest.raises(ValueError, match="one net at a time"):
        impedance.calculate(board(), TWO_LAYERS, ["A", "B"], precise=True)


def test_uncertainty_names_what_the_formula_cannot_know():
    piece = impedance.Piece(0, "A", "In1.Cu", (0, 0), (1, 0), (0.5, 0), 0.2, True)
    assert impedance._formula_uncertainty(piece, rough=False) == 11.0
    assert impedance._formula_uncertainty(piece, rough=True) == 25.0
    assert impedance._formula_uncertainty(impedance.replace(piece, over_plane=False), rough=False) == 15.0


def test_nets_without_values_say_why(stub, board):
    nets = impedance.calculate(board(), TWO_LAYERS, ["GND", "NOPE", "A"])["nets"]
    assert nets["NOPE"]["state"] == "unavailable"
    assert "no traces" in nets["NOPE"]["reason"]
    assert nets["GND"]["state"] == "unavailable"
    assert "poured copper" in nets["GND"]["reason"]
    assert nets["A"]["state"] == "ready"


def test_kisi_is_not_started_when_no_net_has_a_trace(stub, board):
    impedance.calculate(board(), TWO_LAYERS, ["NOPE"])
    assert not stub.log.exists()


def test_boards_with_numbered_nets_and_arcs_are_cut_too(board):
    text = """(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal)) (net 0 "") (net 1 "A") (net 2 "GND")
      (arc (start 0 0) (mid 1 0.4) (end 2 0) (width 0.3) (layer "F.Cu") (net 1))
      (segment (start 2 0) (end 3 0) (width 0.3) (layer "F.Cu") (net 1)))"""
    parsed = impedance.read_board(board(text), frozenset(["A"]))
    assert [(piece.start, piece.end) for piece in parsed.pieces] == [((0, 0), (2, 0)), ((2, 0), (2.5, 0)), ((2.5, 0), (3, 0))]
    copy = impedance._pieces_board(parsed)
    assert copy.count("(arc ") == 1
    assert '(net 3 "x0")' in copy
    assert "(net 1))" not in copy
    again = impedance._parsed(copy, frozenset(["x1"]))
    assert [(piece.start, piece.end) for piece in again.pieces] == [((2, 0), (2.5, 0))]


def test_large_boards_get_longer_pieces(board, monkeypatch):
    monkeypatch.setattr(impedance, "MAX_PIECES", 4)
    assert 1 <= len(impedance.read_board(board(), frozenset(["A"])).pieces) <= 5


# --- pairs ---------------------------------------------------------------------------------------

def test_pairs_are_found_by_name():
    nets = frozenset(["USB_DP", "USB_DM", "CLK+", "CLK-", "TXP", "TXN", "LAMP", "P", "N", "GND"])
    pairs = impedance.find_pairs(nets)
    assert pairs["USB_DP"] == ("USB_DM", "USB_DP")
    assert pairs["USB_DM"] == ("USB_DP", "USB_DN")
    assert (pairs["CLK-"], pairs["TXN"]) == (("CLK+", "CLK-"), ("TXP", "TXN"))
    assert set(pairs) == {"USB_DP", "USB_DM", "CLK+", "CLK-", "TXP", "TXN"}


def test_a_renamed_pair_never_takes_the_name_of_another_net():
    assert impedance.find_pairs(frozenset(["DDP", "DDM", "DDN"])) == {"DDP": ("DDN", "DDP"), "DDN": ("DDP", "DDN")}


def pair_answer(**mixed):
    return {"net": "USB_DN", "differential": True, "impedance": {"mean": 91.0},
            "accuracy": {"impedance": {"uncertainty_pct": 8}}, "via_details": [
                {"from": "F.Cu", "to": "B.Cu", "drill_mm": 0.3, "z_ohm": 70, "stub_mm": 0, "return_path": "gnd", "model": "ladder (pair)"}],
            "crosstalk": {"aggressors": []},
            "mixed_mode": {"tdr": {"zdiff_min": 88, "zdiff_max": 95, "zcommon_min": 26, "zcommon_max": 30}, "coupled_mm": 9,
                           "skew_ps": 1.5, "warnings": [], **mixed}}


@pytest.mark.parametrize(("warnings", "skew"), [([], 1.5), (["net splits into 3 parts (…)"], None)])
def test_a_pair_reports_both_modes_and_only_a_meaningful_skew(warnings, skew):
    parsed = impedance.Board("", ("F.Cu",), {}, (), frozenset(["USB_DP", "USB_DM"]), (), False)
    entry = {"name": "net", "net": "USB_DN", "exit": 0, "ended": "complete", "output": json.dumps(pair_answer(warnings=warnings))}
    answer = impedance._answer("USB_DM", parsed, [{}], entry, impedance.find_pairs(parsed.routed))
    assert answer["pairs"] == [{"with": "USB_DP", "differential_ohm": 91.0, "common_ohm": 28.0, "uncertainty_pct": 8.0,
                                "differential_range_ohm": [88.0, 95.0], "common_range_ohm": [26.0, 30.0], "coupled_mm": 9.0,
                                "skew_ps": skew}]
    assert answer["vias"][0]["ohm"] == 70.0


# --- the stack -----------------------------------------------------------------------------------

def test_the_declared_stack_reaches_kisi(board):
    parsed = impedance.read_board(EXAMPLE / "board.kicad_pcb", frozenset(["V5"]))
    given = impedance._stack({**STACK, "assumed": True}, parsed)
    assert given["dielectrics"] == [{"index": 0, "epsilon_r": 4.4, "thickness": 0.2}, {"index": 1, "epsilon_r": 4.6, "thickness": 1.095},
                                    {"index": 2, "epsilon_r": 4.4, "thickness": 0.2}]
    assert [layer["thickness"] for layer in given["copper"]] == [0.035, 0.0175, 0.0175, 0.035]
    assert given["mask_epsilon_r"] == 1.0
    assert impedance._stack({**STACK, "solder_mask": [0.02, 3.5]}, parsed)["mask_thickness"] == 0.02


@pytest.mark.parametrize(("stack", "words"), [
    (None, "no layer stack"), ({}, "not complete"), (STACK, "The layer stack has"), ({**TWO_LAYERS, "permittivity": None}, "permittivity"),
    ({**TWO_LAYERS, "permittivity": [0.5]}, "dielectric"),
])
def test_a_stack_that_does_not_fit_is_refused(stub, board, stack, words):
    with pytest.raises(ValueError, match=words):
        impedance.calculate(board(), stack, ["A"])


# --- hostile and broken input --------------------------------------------------------------------

@pytest.mark.parametrize("text", ["", "junk", "(kicad_pcb", "(kicad_pcb (segment))", "(" * 5000, '(kicad_pcb (layers (0 "F.Cu" signal))',
                                  '(kicad_pcb (layers (0 "X.Cu" signal)))'])
def test_a_broken_board_is_refused_in_one_sentence(stub, board, text):
    with pytest.raises(ValueError, match="board file"):
        impedance.calculate(board(text), TWO_LAYERS, ["A"])


def test_a_huge_board_is_refused_unread(stub, board, monkeypatch):
    monkeypatch.setattr(kisi, "MAX_BOARD_BYTES", 100)
    with pytest.raises(ValueError, match="larger than"):
        impedance.calculate(board(), TWO_LAYERS, ["A"])


@pytest.mark.parametrize(("mode", "words"), [
    ("cut", "not valid JSON"), ("nan", "not valid JSON"), ("other", "another form"), ("refuse", "refused the board: expected"),
    ("flood", "longer than allowed")])
def test_a_wrong_answer_is_refused_by_name(stub, board, monkeypatch, mode, words):
    monkeypatch.setattr(kisi, "NODE", stub.node(mode))
    with pytest.raises(ValueError, match=words):
        impedance.calculate(board(), TWO_LAYERS, ["A"])


def test_a_wrong_answer_for_one_net_keeps_its_impedance():
    parsed = impedance.Board("", ("F.Cu",), {}, (), frozenset(["A"]), (), False)
    for output, words in (('{"net": "B"}', "another net"), ('{"net": "A"}', "another form"), ("[]", "not valid JSON")):
        entry = {"name": "net", "net": "A", "exit": 0, "ended": "complete", "output": output}
        answer = impedance._answer("A", parsed, [{"ohm": 50.0}], entry, {})
        assert (answer["state"], answer["segments"], answer["vias"]) == ("ready", [{"ohm": 50.0}], [])
        assert words in answer["reason"]


def test_a_missing_kisi_is_said_plainly(board, monkeypatch, tmp_path):
    monkeypatch.delenv("TRACE_EMULATOR_DIR", raising=False)
    monkeypatch.setenv("TRACE_KISI", str(tmp_path / "absent"))
    with pytest.raises(ValueError, match="kisi is not installed"):
        impedance.calculate(board(), TWO_LAYERS, ["A"])


# --- the real program ----------------------------------------------------------------------------

@pytest.mark.skipif(kisi.digest(kisi.program()) != kisi.SHA256, reason="needs kisi 0.3.5: set TRACE_KISI")
def test_kisi_agrees_with_our_own_lines_on_the_plane_feed(monkeypatch):
    monkeypatch.delenv("TRACE_EMULATOR_DIR", raising=False)
    answer = impedance.calculate(EXAMPLE / "board.kicad_pcb", STACK, ["V5"])["nets"]["V5"]
    stack = Stackup(**STACK)
    for layer, downwards in (("F.Cu", True), ("B.Cu", False)):
        line = CrossSection(0.3, stack.layers[layer][1], stack.side(layer, True, "In1.Cu" if downwards else None),
                            stack.side(layer, False, None if downwards else "In1.Cu"))
        own = math.sqrt(line.surface_inductance() / line.capacitance())
        found = {entry["ohm"] for entry in answer["segments"] if entry["layer"] == layer}
        assert len(found) == 1
        assert found.pop() == pytest.approx(own, rel=0.05)
    assert len(answer["vias"]) == 2
