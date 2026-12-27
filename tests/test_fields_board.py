"""Reading copper: whatever cannot be drawn takes only its own net away."""

import pytest
from parasitics_boards import FOUR_LAYERS, BoardText

from tracecad.fields.board import Board


def _simple():
    return (BoardText().part("J1", p1=("SIG", 5, 5), p2=("GND", 5, 8)).part("R1", p1=("SIG", 15, 5), p2=("GND", 15, 8))
            .track("SIG", (5, 5), (15, 5)).via("GND", 5, 9).track("GND", (5, 8), (5, 9)).plane("GND", (0, 0, 20, 12)))


def _read(text, tmp_path):
    return Board.read(text.design, text.write(tmp_path), FOUR_LAYERS)


def test_reads_tracks_pads_vias_and_fills(tmp_path):
    board = _read(_simple(), tmp_path)
    signal, ground = board.nets["SIG"], board.nets["GND"]
    assert [(track.width, track.layer) for track in signal.tracks] == [(0.3, "F.Cu")]
    assert set(signal.pads) == {("J1", "1"), ("R1", "1")}
    assert [barrel.layers for barrel in ground.barrels] == [("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")]
    assert ground.fills["In1.Cu"].area == pytest.approx(240)
    assert not board.refused


def test_an_unfilled_zone_refuses_only_its_net(tmp_path):
    text = _simple().raw('(zone (net "SIG") (layer "B.Cu") (fill yes) (polygon (pts (xy 0 0) (xy 5 0) (xy 5 5) (xy 0 5))))')
    board = _read(text, tmp_path)
    assert set(board.refused) == {"SIG"} and "not filled" in board.refused["SIG"]
    assert "GND" in board.nets and "SIG" not in board.nets


def test_curved_tracks_and_back_side_pads_are_supported(tmp_path):
    text = _simple().raw('(arc (start 15 5) (mid 17 7) (end 15 9) (width 0.3) (layer "B.Cu") (net "SIG"))')
    text.components.append({"ref": "U1", "pins": {"1": "SIG"}})
    text.raw('(footprint "Test:U1" (layer "B.Cu") (at 15 9 90) (property "Reference" "U1") '
             '(pad "1" smd rect (at 1 0 90) (size 0.8 0.4) (layers "B.Cu" "B.Mask") (net "SIG")))')
    signal = _read(text, tmp_path).nets["SIG"]
    assert signal.other["B.Cu"][0].length > 5
    pad = signal.pads["U1", "1"]
    assert pad.layers == ("B.Cu",) and pad.at == pytest.approx((15, 8))


def test_the_board_must_match_the_design(tmp_path):
    text = _simple()
    path = text.write(tmp_path)
    text.components[0]["pins"]["1"] = "OTHER"
    with pytest.raises(ValueError, match="does not match"):
        Board.read(text.design, path, FOUR_LAYERS)


def test_same_number_no_connect_pads_stay_on_separate_nets(tmp_path):
    text = BoardText()
    text.components.append({"ref": "J1", "pins": {"MP": ""}})
    text.raw('(footprint "Test:J1" (layer "F.Cu") (at 0 0) (property "Reference" "J1") '
             '(pad "MP" smd rect (at 5 5) (size 0.8 0.8) (layers "F.Cu") (net "unconnected-(J1-PadMP)")) '
             '(pad "MP" smd rect (at 10 5) (size 0.8 0.8) (layers "F.Cu") (net "unconnected-(J1-PadMP)_1")))')
    result = _read(text, tmp_path)
    first = result.nets["unconnected-(J1-PadMP)"].pads["J1", "MP"]
    second = result.nets["unconnected-(J1-PadMP)_1"].pads["J1", "MP"]
    assert first.at == (5, 5) and second.at == (10, 5)
    assert first.shape.disjoint(second.shape)
