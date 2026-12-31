"""Triangles for tracks and what joins them."""

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, Point, box

from tracecad.fields import mesh as mesh_module
from tracecad.fields.board import Track
from tracecad.fields.mesh import Outline, mesh_of


def _area(mesh):
    a, b, c = (mesh.points[mesh.triangles[:, k]] for k in range(3))
    return np.abs(np.cross(np.pad(b - a, ((0, 0), (0, 1))), np.pad(c - a, ((0, 0), (0, 1))))[:, 2]).sum() / 2


def test_a_straight_track_is_two_triangles_between_its_ends():
    pads = [box(-0.5, -0.5, 0.5, 0.5), box(19.5, -0.5, 20.5, 0.5)]
    mesh = mesh_of(Outline([Track(LineString([(0, 0), (20, 0)]), "F.Cu", 0.3)], [], pads, [], None), 3)
    assert len(mesh.strips) == 1
    strip = mesh.strips[0]
    assert strip.length == pytest.approx(19 - 2 * 1.25 * 0.3, abs=1e-6)
    copper = shapely.union_all([LineString([(0, 0), (20, 0)]).buffer(0.15), *pads])
    assert _area(mesh) == pytest.approx(copper.area, rel=1e-3)
    assert len(mesh.triangles) < 300


def test_vertices_know_the_contacts_they_touch():
    hole = Point(5, 5).buffer(0.15)
    tracks = [Track(LineString([(0, 5), (5, 5)]), "F.Cu", 0.2), Track(LineString([(5, 5), (5, 0)]), "F.Cu", 0.4)]
    mesh = mesh_of(Outline(tracks, [Point(5, 5).buffer(0.3)], [], [hole], None), 3)
    vertices, contacts = mesh.touching
    assert set(contacts) == {0}
    np.testing.assert_allclose(np.hypot(*(mesh.points[vertices] - (5, 5)).T), 0.15, atol=2e-3)
    assert len(mesh.strips) == 2


def test_copper_that_leads_nowhere_is_drawn_without_refinement():
    mesh = mesh_of(Outline([], [Point(5, 5).buffer(0.3)], [], [Point(5, 5).buffer(0.15)], None), 3)
    assert not mesh.strips and len(mesh.triangles) < 200


def test_diagonal_patch_bounds_candidate_batches(monkeypatch):
    batches = []
    original = shapely.box

    def boxes(*args, **kwargs):
        batches.append(np.size(args[0]))
        return original(*args, **kwargs)

    monkeypatch.setattr(shapely, "box", boxes)
    patch = LineString([(0, 0), (30, 30)]).buffer(0.05)
    squares = mesh_module._squares(patch, 0.1)
    assert squares
    assert len(batches) > 1
    assert max(batches) <= mesh_module._BOX_BATCH
