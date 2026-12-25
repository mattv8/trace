"""Values of a fine mesh on a coarser one, against fields whose answer is known."""

from dataclasses import replace

import numpy as np
import pytest

from tracecad.fields.drawing import GOOD, Drawing, Piece, drawn_on
from tracecad.fields.mesh import Mesh


def _mesh(points, triangles):
    empty = np.empty(0, int)
    return Mesh(np.asarray(points, float), np.asarray(triangles), [], len(triangles), (empty, empty), (empty, empty), (empty, empty, empty))


def _square(cells):
    """1 mm wide, cut into squares of two triangles each."""
    x, y = np.meshgrid(np.linspace(0, 1, cells + 1), np.linspace(0, 1, cells + 1), indexing="ij")
    first = (np.arange(cells)[:, None] * (cells + 1) + np.arange(cells)).ravel()
    corners = np.stack([first, first + cells + 1, first + cells + 2, first + 1], axis=1)
    return _mesh(np.stack([x.ravel(), y.ravel()], axis=1), np.concatenate([corners[:, [0, 1, 2]], corners[:, [0, 2, 3]]]))


def _piece(mesh, density, net="A", *, matters=True, highest=np.inf, course=((1.0,),)):
    middles = mesh.points[mesh.triangles].mean(axis=1)
    course = np.array(course)
    vectors = density(middles)
    return Piece(net, "F.Cu", mesh, vectors if vectors.ndim == 3 else vectors[:, :, None], mesh.points[:, :1] * 0.01, course,
                 course, highest, course[:, 0] if matters else None, np.ones((1, 1)), 0.01)


def _painted(drawn, course, seed=0):
    """Places all over a mesh, their triangle, and the length there as the page paints it: linear between the lengths at the corners."""
    rng = np.random.default_rng(seed)
    triangle = np.repeat(np.arange(len(drawn.mesh.triangles)), 400)
    shares = rng.dirichlet([1, 1, 1], len(triangle))
    corners = drawn.mesh.triangles[triangle]
    sizes = np.linalg.norm(drawn.density @ course, axis=1)
    return (shares[:, :, None] * drawn.mesh.points[corners]).sum(axis=1), triangle, (shares * sizes[corners]).sum(axis=1)


def _spikes(at):
    """Changes from one triangle to the next: 1 A / mm, and 20 in the triangles of one narrow stripe."""
    return np.stack([1 + 19 * (np.abs(at[:, 0] - 0.55) < 0.05), 0 * at[:, 0]], axis=1)


def test_a_density_that_changes_within_a_triangle_is_painted_without_overshoot():
    mesh = _square(10)
    piece = _piece(mesh, _spikes)
    drawn = drawn_on(piece, mesh)
    along = drawn.density[:, 0, 0]
    assert along.min() >= 1 - 1e-6 and along.max() <= 20 + 1e-6
    assert np.abs(drawn.density[:, 1, 0]).max() < 1e-9
    _, triangle, painted = _painted(drawn, np.ones(1))
    calculated = piece.density[triangle, 0, 0]
    measured = np.sqrt(((painted - calculated) ** 2).mean() / (calculated**2).mean())
    assert drawn.error == pytest.approx(measured, abs=0.01)


def test_no_corner_leaves_the_range_around_it_at_any_moment():
    """Three patterns of random triangles, at moments that mix them in every way."""
    rng = np.random.default_rng(3)
    mesh = _square(12)
    course = rng.normal(size=(3, 90))
    piece = _piece(mesh, lambda at: rng.normal(size=(len(at), 2, 3)) * rng.choice([0.1, 5], (len(at), 1, 1)), course=course)
    for coarse in (mesh, _square(4)):
        shown = drawn_on(piece, coarse).density @ course
        own = piece.density @ course
        middles = mesh.points[mesh.triangles].mean(axis=1)
        for corner, at in enumerate(coarse.points):
            beside = (np.abs(middles - at) < 1 / np.sqrt(len(coarse.triangles) / 2) + 1e-9).all(axis=1)
            assert (np.linalg.norm(shown[corner], axis=0) <= np.linalg.norm(own[beside], axis=1).max(axis=0) * (1 + 1e-5)).all()
            assert (shown[corner] <= own[beside].max(axis=0) + 1e-5).all() and (shown[corner] >= own[beside].min(axis=0) - 1e-5).all()


def test_no_corner_exceeds_the_ranked_value():
    mesh = _square(10)
    drawn = drawn_on(_piece(mesh, _spikes, highest=12.0), mesh)
    assert np.linalg.norm(drawn.density[..., 0], axis=1).max() == pytest.approx(12)


def test_a_density_that_changes_evenly_is_kept_on_two_triangles():
    piece = _piece(_square(16), lambda at: np.stack([1 + at[:, 0], 2 * at[:, 1]], axis=1))
    drawn = drawn_on(piece, _square(1))
    np.testing.assert_allclose(drawn.density[..., 0], [[1, 0], [1, 2], [2, 0], [2, 2]], atol=0.07)
    np.testing.assert_allclose(drawn.volts[:, 0], [0, 0, 0.01, 0.01])
    assert drawn.error < 0.06  # The page mixes lengths, not vectors.


def test_the_error_is_what_the_picture_misses_over_the_area():
    """A step from 0 to 1 in the middle. Values within the range leave a line from 0 to 1, which misses it by the root of 1/12."""
    piece = _piece(_square(64), lambda at: np.stack([(at[:, 0] > 0.5) * 1.0, 0 * at[:, 0]], axis=1))
    strip = _mesh([(0, 0), (1, 0), (1, 1), (0, 1)], [(0, 1, 2), (0, 2, 3)])
    assert drawn_on(piece, strip).error == pytest.approx(np.sqrt(1 / 12 / (1 / 2)), rel=0.05)


def test_the_error_of_voltages_counts_at_every_moment():
    """A bend of 1 mV in the middle that only the second moment shows, against a drop of 10 mV."""
    fine = _square(16)
    bend = np.stack([fine.points[:, 0] * 0.01, 0.002 * np.minimum(fine.points[:, 0], 1 - fine.points[:, 0])], axis=1)
    piece = replace(_piece(fine, lambda at: 0 * at + 1), volts=bend, volt_course=np.eye(2), drop=0.01)
    assert drawn_on(piece, _square(1)).error == pytest.approx(0.1, rel=0.01)


def test_copper_drawn_twice_shows_the_same_on_both():
    fine, coarse = _square(16), _square(1)
    twice = _mesh(np.concatenate([coarse.points, coarse.points]), np.concatenate([coarse.triangles, coarse.triangles + 4]))
    drawn = drawn_on(_piece(fine, lambda at: np.stack([1 + 0 * at[:, 0], 3 + 0 * at[:, 0]], axis=1)), twice)
    np.testing.assert_allclose(drawn.density[..., 0], np.tile([1.0, 3.0], (8, 1)), atol=1e-3)


def test_triangles_go_where_the_picture_is_furthest_off():
    """Of three nets only the one with an uneven current gets more, and one whose current does not matter gets none."""
    levels = [_square(1), _square(2), _square(4), _square(8), _square(16)]
    wave = lambda at: np.stack([np.sin(6 * at[:, 0]) + 1.5, 0 * at[:, 0]], axis=1)
    even = lambda at: np.stack([1 + 0 * at[:, 0], 0 * at[:, 0]], axis=1)
    pieces = [_piece(levels[-1], even, "even"), _piece(levels[-1], wave, "wave"), _piece(levels[-1], wave, "idle", matters=False)]
    drawing = Drawing(pieces, lambda net, level: {"F.Cu": levels[level]}, len(levels))
    whole, coarser = drawing.within(1e9)
    assert not coarser and [len(picture.mesh.triangles) for picture in whole] == [512] * 3
    drawn, coarser = drawing.within(drawing.least_bytes() + drawing.size(pieces[1], levels[3]))
    assert coarser and [len(picture.mesh.triangles) for picture in drawn] == [2, 128, 2]
    assert drawn[1].error <= GOOD < max(picture.error for picture in drawing.within(0)[0])
