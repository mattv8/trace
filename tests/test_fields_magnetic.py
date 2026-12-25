"""B above and below the board against Biot-Savart."""

import itertools

import fields_boards
import fields_reference as reference
import numpy as np
import pytest
from test_fields_currents import _currents

from tracecad.fields.magnetic import STEP_SHARE, depth_of, levels
from tracecad.fields.sources import Upright, along

BOARD = (0.0, 0.0, 30.0, 20.0)
THICKNESS = 1.6
NOTHING = Upright(np.empty((0, 2)), np.empty((0, 2)), np.empty((0, 1)))


def _places():
    x, y = np.meshgrid(np.arange(30) + 0.5, np.arange(20) + 0.5, indexing="ij")
    return np.stack([x, y], axis=-1).reshape(-1, 2)


def _level(height, pieces, uprights):
    return levels(BOARD, STEP_SHARE * abs(height), [depth_of(height, THICKNESS)], pieces, uprights)[0]


def _right_handed(field):
    """Components on x, y up and z up, from x, KiCad's y (down) and z up."""
    return field * (1, -1, 1)


@pytest.mark.parametrize("height", [0.5, 2.0, -0.5])
def test_a_strip_above_and_below_the_board(height):
    strip = along(np.array([[5.0, 10.0]]), np.array([[25.0, 14.0]]), np.array([0.6]), np.ones((1, 1)), 0.1, 0.0175)
    got = _right_handed(_level(height, [strip], NOTHING).at(_places())[0])
    x, y = _places().T
    z = height if height > 0 else -THICKNESS + height
    points = np.stack([x, -y, np.full_like(x, z)], axis=-1) * 1e-3
    known = reference.strip_field(points, (5e-3, -10e-3, -17.5e-6), (25e-3, -14e-3, -17.5e-6), 0.6e-3, 1.0, 64)
    assert np.linalg.norm(got - known, axis=-1).max() < 0.01 * np.linalg.norm(known, axis=-1).max()


def test_a_closed_loop_with_uprights():
    """Two strips and two vias: the field of a standing rectangle."""
    there = along(np.array([[8.0, 10.0]]), np.array([[22.0, 10.0]]), np.array([0.2]), np.ones((1, 1)), 0.1, 0.0)
    back = along(np.array([[22.0, 10.0]]), np.array([[8.0, 10.0]]), np.array([0.2]), np.ones((1, 1)), 0.1, 1.5)
    vias = Upright(np.array([[22.0, 10.0], [8.0, 10.0]]), np.array([[0.0, 1.5], [0.0, 1.5]]), np.array([[1.0], [-1.0]]))
    got = _right_handed(_level(1.0, [there, back], vias).at(_places())[0])
    corners = np.array([[8, -10, 0], [22, -10, 0], [22, -10, -1.5], [8, -10, -1.5], [8, -10, 0]]) * 1e-3
    x, y = _places().T
    points = np.stack([x, -y, np.ones_like(x)], axis=-1) * 1e-3
    known = sum(reference.filament_field(points, a, b, 1.0) for a, b in itertools.pairwise(corners))
    assert np.linalg.norm(got - known, axis=-1).max() < 0.02 * np.linalg.norm(known, axis=-1).max()


@pytest.mark.parametrize("name, hertz, limit", [("slot", 1e5, 0.03), ("slot", 1e7, 0.05), ("vias", 1e6, 0.05)])
def test_the_field_above_planes_agrees_with_pypeec(tmp_path, name, hertz, limit):
    currents = _currents(name, tmp_path)
    answer = currents.response.at_frequencies(np.array([hertz]), currents.eddy_course.astype(complex))
    size = currents.resistive
    mixing = np.zeros((size + len(answer), 2))
    mixing[:size, 0] = currents.coefficients[:, 0]
    mixing[size:] = np.concatenate([answer.real, answer.imag], axis=1)
    # The reference closes the circuit at the source without a conductor.
    currents.leads.amperes[currents.leads.at[:, 0] < 10] = 0
    pieces, uprights = currents.sources(mixing)
    for height in (0.5, 1.0, 2.0):
        # Heights of the reference count from the middle of the track, 17.5 um below its surface.
        real, imaginary = _level(height - 0.0175, pieces, uprights).at(_places())
        size = np.sqrt((real**2 + imaginary**2).sum(axis=-1)).reshape(30, 20) * 1e6
        known = np.array(fields_boards.reference(name)["results"][str(int(hertz))]["b_mag_uT"][f"{height:.1f}"])
        difference = np.abs(size - known).max() / known.max()
        assert difference < limit


def test_points_on_the_grid_and_between_agree():
    strip = along(np.array([[5.0, 10.0]]), np.array([[25.0, 14.0]]), np.array([0.6]), np.ones((1, 1)), 0.1, 0.0175)
    level = _level(0.5, [strip], NOTHING)
    everywhere = level.everywhere()[0]
    np.testing.assert_allclose(everywhere[60, 57], level.at(np.array([[60 * level.step, 57 * level.step]]))[0, 0], rtol=1e-5)
