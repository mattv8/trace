"""Copper on a grid: which faces conduct, and which places without copper the current has to go around."""

import numpy as np
import pytest
import shapely
from shapely.geometry import Point, box

from tracecad.fields.raster import Grid, filled, sheet

GRID = Grid((0.0, 0.0), 0.25, (40, 24))


def test_scan_conversion_agrees_with_point_in_polygon():
    shape = box(1.1, 1.3, 8.7, 5.2).difference(Point(4, 3).buffer(0.9)).union(Point(8.7, 3).buffer(0.7))
    xs, ys = GRID.fine_centres(4)
    expected = shapely.contains_xy(shape, *np.meshgrid(xs, ys, indexing="ij"))
    np.testing.assert_array_equal(filled(shape, xs, ys), expected)


def test_solid_copper_conducts_everywhere_but_at_its_border():
    copper = sheet(GRID, [("GND", box(0, 0, 10, 6))])
    assert (copper.open_x[1:-1] == 1).all() and (copper.open_y[:, 1:-1] == 1).all()
    assert not copper.open_x[[0, -1]].any() and not copper.open_y[:, [0, -1]].any()
    assert copper.nets == ("GND",) and (copper.label == 1).all()


def test_a_slot_narrower_than_a_cell_still_blocks_the_current():
    halves = box(0, 0, 10, 6).difference(box(4.95, -1, 5.1, 7))
    copper = sheet(GRID, [("GND", halves)])
    crossing = copper.open_x[18:23].min(axis=0)
    assert not crossing.any()


def test_faces_open_as_far_as_the_copper_reaches():
    copper = sheet(GRID, [("GND", box(0, 0, 10, 3.125))])
    assert copper.open_x[10, 12] == pytest.approx(0.5)


def test_two_nets_in_one_cell_stay_apart():
    copper = sheet(GRID, [("A", box(0, 0, 5.05, 6)), ("B", box(5.2, 0, 10, 6))])
    assert set(np.unique(copper.label)) == {1, 2}
    different = copper.label[:-1] != copper.label[1:]
    assert not copper.open_x[1:-1][different].any()


def test_holes_get_one_group_each_and_the_outside_is_zero():
    copper = sheet(GRID, [("GND", box(0.5, 0.5, 9.5, 5.5).difference(Point(3, 3).buffer(0.5)).difference(Point(7, 3).buffer(0.5)))])
    groups = copper.groups()
    assert groups[0, 0] == groups[-1, -1] == -1
    holes = {int(groups[12, 12]), int(groups[28, 12])}
    assert len(holes) == 2 and -1 not in holes
    assert np.bincount(groups[groups >= 0])[sorted(holes)].min() > 1
