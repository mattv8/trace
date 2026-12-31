"""The electric solution against the cross-section solver of PR 48 and against plain plates."""

import fields_reference as reference
import numpy as np
import pytest
from shapely.geometry import box

from tracecad.fields.electric import Plates
from tracecad.fields.raster import Grid
from tracecad.sim.parasitics.lines import CrossSection
from tracecad.sim.parasitics.stack import Stackup

STACK = Stackup({"F.Cu": (0.0, 0.035), "In1.Cu": (0.235, 0.0175), "In2.Cu": (1.3475, 0.0175), "B.Cu": (1.565, 0.035)},
                1.72e-8, 20.0, 0.025, 0.1, permittivity=(4.4, 4.6, 4.4))


def _farad_per_metre(width, pitch, layer="F.Cu"):
    """From the charge on the middle of a 24 mm track over a wide plane."""
    grid = Grid((0, 0), pitch, (round(30 / pitch), round(16 / pitch)))
    middle = 8 + 0.37 * pitch
    copper = {layer: [("SIG", box(3, middle - width / 2, 27, middle + width / 2))], "In1.Cu": [("GND", box(0, 0, 30, 16))]}
    plates = Plates(grid, STACK, copper)
    charge = plates.charges({"SIG": np.ones(1), "GND": np.zeros(1)})[0, STACK.names.index(layer)]
    cells = slice(round(10 / pitch), round(20 / pitch))
    return charge[cells].sum() / 10e-3


@pytest.mark.parametrize("width", [0.15, 0.3, 1.0])
@pytest.mark.parametrize("pitch", [0.1, 0.125])
def test_capacitance_of_a_track(width, pitch):
    side = STACK.side("F.Cu", True, "In1.Cu"), STACK.side("F.Cu", False, None)
    known = CrossSection(width, 0.035, *side).capacitance()
    assert _farad_per_metre(width, pitch) == pytest.approx(known, rel=0.05, abs=0)


def test_two_plates_and_the_field_beside_them():
    grid = Grid((0, 0), 0.25, (120, 80))
    copper = {"F.Cu": [("A", box(5, 5, 25, 15))], "In1.Cu": [("B", box(5, 5, 25, 15))]}
    plates = Plates(grid, STACK, copper)
    charge = plates.charges({"A": np.ones(1), "B": np.zeros(1)})
    known = reference.parallel_plates(200e-6, 0.2e-3, 4.4)
    assert charge[0, 0].sum() == pytest.approx(known, rel=0.06, abs=0)
    assert charge[0, 1].sum() == pytest.approx(-known, rel=0.06, abs=0)


def test_the_field_above_a_wide_plate_points_away_and_fades():
    grid = Grid((0, 0), 0.25, (120, 80))
    plates = Plates(grid, STACK, {"F.Cu": [("A", box(1, 1, 29, 19))]})
    solved = plates.solved({"A": np.ones(1)})
    above, far, below = (solved.at_height(height)[0, 60, 40] for height in (0.5, 5.0, -0.5))
    assert above[2] > far[2] > 0 > below[2]
    assert np.abs(above[:2]).max() < 0.1 * above[2]


def test_the_field_along_the_surface_is_strongest_beside_the_edge():
    """Beside a thin half plane the field falls with the root of the distance, and there is none on the copper."""
    grid = Grid((0, 0), 0.1, (300, 160))
    plates = Plates(grid, STACK, {"F.Cu": [("A", box(5, 0, 25, 16))], "In1.Cu": [("B", box(0, 0, 30, 16))]})
    field = np.linalg.norm(plates.solved({"A": np.ones(1), "B": np.zeros(1)}).along_the_surface()[0, :, 80], axis=-1)
    assert not field[60:240].any()
    assert field[49] > 2 * field[46] > 4 * field[40]
