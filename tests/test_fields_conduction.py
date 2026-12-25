"""Direct current through real outlines against closed forms and the extractor of PR 48."""

import json
from pathlib import Path

import fields_reference as reference
import numpy as np
import pytest
from parasitics_boards import FOUR_LAYERS, BoardText

from tracecad.fields.board import Board
from tracecad.fields.conduction import Copper, Drive
from tracecad.sim.parasitics.extraction import extract
from tracecad.sim.parasitics.stack import Stackup

PLANE_FEED = Path(__file__).parents[1] / "examples/interconnect/plane-feed"
SHEET_OHM = FOUR_LAYERS.resistivity_ohm_m / 35e-6


def _conductors(text, tmp_path, net, currents, pitch=0.25):
    board = Board.read(text.design, text.write(tmp_path), FOUR_LAYERS)
    return Copper(board, pitch).conduct(net, Drive.between(currents))


def test_a_straight_track_has_the_resistance_of_a_bar(tmp_path):
    text = BoardText().part("J1", p1=("SIG", 5, 5)).part("R1", p1=("SIG", 25, 5)).track("SIG", (5, 5), (25, 5), width=0.3)
    flow = _conductors(text, tmp_path, "SIG", {("J1", "1"): 1.0, ("R1", "1"): -1.0})
    drop = flow.pad_volts["J1", "1"][0] - flow.pad_volts["R1", "1"][0]
    # The flow narrows at both square pads, by about ln(4) / pi of the width at each.
    assert drop == pytest.approx(reference.bar(SHEET_OHM, 19.2, 0.3), rel=0.015)
    assert drop > reference.bar(SHEET_OHM, 19.2, 0.3) * 0.999


def test_two_vias_into_a_plane(tmp_path):
    text = (BoardText().part("J1", p1=("GND", 15, 20)).part("J2", p1=("GND", 25, 20)).plane("GND", (0, 0, 40, 40))
            .via("GND", 15, 20).via("GND", 25, 20))
    flow = _conductors(text, tmp_path, "GND", {("J1", "1"): 1.0, ("J2", "1"): -1.0})
    drop = flow.pad_volts["J1", "1"][0] - flow.pad_volts["J2", "1"][0]
    area = np.pi * (0.175**2 - 0.15**2)
    barrels = 2 * FOUR_LAYERS.resistivity_ohm_m * 0.5 / area * 1e3
    plane = reference.two_contacts(SHEET_OHM, 0.15, 10)
    # The border of this plane adds a little to the resistance of an endless one.
    assert drop - barrels == pytest.approx(plane, rel=0.12)


def test_plane_feed_agrees_with_the_extractor():
    design, stack = json.loads((PLANE_FEED / "design.json").read_text()), Stackup(**json.loads((PLANE_FEED / "stack.json").read_text()))
    pads = [("J1", "1"), ("J2", "1"), ("C1", "1")]
    known = extract(design, PLANE_FEED / "board.kicad_pcb", "V5", pads, stack, return_net="GND")
    copper = Copper(Board.read(design, PLANE_FEED / "board.kicad_pcb", stack), 0.2)
    matrix = np.zeros((2, 2))
    for one in (0, 1):
        away, back = pads[one + 1], (pads[one + 1][0], "2")
        feed = copper.conduct("V5", Drive.between({pads[0]: 1.0, away: -1.0}))
        ground = copper.conduct("GND", Drive.between({back: 1.0, ("J1", "2"): -1.0}))
        for other in (0, 1):
            there, below = pads[other + 1], (pads[other + 1][0], "2")
            matrix[one, other] = (feed.pad_volts[pads[0]][0] - feed.pad_volts[there][0]
                                  + ground.pad_volts[below][0] - ground.pad_volts["J1", "2"][0])
    expected = np.array(known.resistance_ohm)
    assert (matrix >= expected * known.resistance.low).all() and (matrix <= expected * known.resistance.high).all()
    # The extractor counts track up to the middle of both pads, 1.7 mm of 39 mm more than lies between them.
    assert matrix[0, 0] == pytest.approx(expected[0, 0] * (1 - 1.7 / 39), rel=0.02)


def test_pads_that_no_copper_joins_are_named(tmp_path):
    text = BoardText().part("J1", p1=("SIG", 5, 5)).part("R1", p1=("SIG", 25, 5)).track("SIG", (5, 5), (15, 5))
    with pytest.raises(ValueError, match=r"SIG.*R1\.1"):
        _conductors(text, tmp_path, "SIG", {("J1", "1"): 1.0, ("R1", "1"): -1.0})
