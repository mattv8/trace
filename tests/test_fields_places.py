"""Numbers and reasons in sentences."""

from types import SimpleNamespace

import fields_boards
import pytest
from parasitics_boards import BoardText

from tracecad.fields.board import Board
from tracecad.fields.conduction import Copper
from tracecad.fields.impedance import impedances
from tracecad.fields.places import _impedances, quantity


@pytest.mark.parametrize("value, unit, text", [(0.9997, "V", "1 V"), (0.2033, "V", "203 mV"), (999.6e-6, "V", "1 mV"), (-0.5, "A", "-500 mA"),
                                               (0.0, "V", "0 V"), (1e7, "Hz", "10 MHz"), (54.849, "Ω", "54.8 Ω")])
def test_the_prefix_follows_the_rounded_number(value, unit, text):
    assert quantity(value, unit) == text


def _detail(tmp_path, tracks, ground="GND", plane=True):
    """Of the impedance place on a board whose net has 20 mm of 0.3 mm track on the front, and another piece."""
    text = BoardText().part("J1", p1=("SIG", 2, 5)).part("J2", p1=("SIG", 28, 5)).track("SIG", (2, 5), (22, 5), width=0.3)
    for start, end, layer, width in tracks:
        text.track("SIG", start, end, layer=layer, width=width)
    text.via("SIG", 22, 5)
    text.plane("GND", (0, 0, 30, 10), layer="In1.Cu")
    design = {**text.design, "simulation_spec": {"ground": ground}}
    copper = Copper(Board.read(design, text.write(tmp_path), fields_boards.stack("slot")), 0.2)
    pieces = list(impedances(copper))
    if not plane:
        copper.sheets.clear()
    return next(_impedances(SimpleNamespace(copper=copper), pieces))["detail"]


def test_a_farther_plane_explains_the_impedance_before_the_width_does(tmp_path):
    back = [((22, 5), (28, 5), "B.Cu", 0.2)]
    assert _detail(tmp_path, back).endswith("Ω on the front. The ground plane is 1.3 mm away here, not 0.21 mm.")
    assert "The reference plane is 1.3 mm" in _detail(tmp_path, back, ground="OTHER")


def test_another_width_explains_the_impedance_on_the_same_layer(tmp_path):
    assert _detail(tmp_path, [((22, 5), (28, 5), "F.Cu", 0.15)]).endswith("Ω on the front. The track is 0.15 mm wide here, not 0.3 mm.")


def test_without_a_reason_the_text_names_the_usual_piece_only(tmp_path):
    """Same width, and no plane to measure from."""
    detail = _detail(tmp_path, [((22, 5), (28, 5), "B.Cu", 0.3)], plane=False)
    assert detail.endswith("Ω on the front, where most of the net runs")
