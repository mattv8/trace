"""Currents between grid points: their flux through planes and their field above the board."""

import fields_reference as reference
import numpy as np
import pytest

from tracecad.fields.raster import Grid
from tracecad.fields.sources import Nodes, along

GRID = Grid((0.0, 0.0), 0.25, (120, 80))


def _strip(width, depth):
    return along(np.array([[5.0, 10.03]]), np.array([[25.0, 10.03]]), np.array([width]), np.ones((1, 1)), 0.125, depth)


def test_a_line_between_grid_points_keeps_its_current():
    moments = _strip(0.15, 0.0)
    assert moments.amperes_mm[:, 0, 0].sum() == pytest.approx(20)
    spread = Nodes(GRID).spread(moments.at, moments.amperes_mm[:, :, 0])
    assert spread[0].sum() == pytest.approx(20, rel=1e-6)
    assert spread[1].sum() == pytest.approx(0, abs=1e-6)


@pytest.mark.parametrize("width, height", [(0.15, 0.2), (1.0, 0.25)])
def test_flux_of_a_strip_between_two_places(width, height):
    """Between faces at y1 and y2 below a long strip the flux is that of the normal field there."""
    nodes = Nodes(GRID)
    moments = _strip(width, 0.0)
    flux = nodes.flux([moments], [height])[0][0, 0, 60]  # Along x at x = 15 mm.
    y = np.linspace(8.5, 11.5, 4001)
    points = np.stack([np.full_like(y, 15.0), y, np.full_like(y, -height)], axis=1) * 1e-3
    field = reference.strip_field(points, (5e-3, 10.03e-3, 0), (25e-3, 10.03e-3, 0), width * 1e-3, 1.0, 64)[:, 2]
    through = np.concatenate([[0], np.cumsum((field[1:] + field[:-1]) / 2) * (y[1] - y[0]) * 1e-3])
    middles = (np.arange(34, 46) + 0.5) * 0.25
    # Bz = -dAx/dy with z up; depths count downwards, which turns nothing in Ax.
    mean = np.array([through[np.abs(y - middle) <= 0.125].mean() for middle in middles])
    expected = -(mean - mean[0]) * 0.25e-3
    got = flux[34:46] - flux[34]
    np.testing.assert_allclose(got, expected, atol=0.005 * np.ptp(expected))
