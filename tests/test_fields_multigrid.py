"""The solver for resistive networks against direct solutions."""

import numpy as np
import pytest
from scipy import sparse
from scipy.sparse import linalg

from tracecad.fields.multigrid import Multigrid, voltages


def _grid(nx, ny, missing=()):
    kept = np.ones((nx, ny), bool)
    for part in missing:
        kept[part] = False
    number = np.where(kept, np.cumsum(kept).reshape(kept.shape) - 1, -1)
    pairs = np.concatenate([np.stack([a.ravel(), b.ravel()], 1) for a, b in ((number[1:], number[:-1]), (number[:, 1:], number[:, :-1]))])
    pairs = pairs[(pairs >= 0).all(axis=1)]
    return pairs, np.argwhere(kept).astype(float)


def _laplacian(pairs, conductance, count):
    off = sparse.coo_matrix((conductance, pairs.T), shape=(count, count)).tocsr()
    off = off + off.T
    return sparse.csr_array(sparse.diags(np.asarray(off.sum(axis=1)).ravel()) - off)


def test_a_slotted_plane_with_two_drives_in_few_steps():
    pairs, places = _grid(120, 90, [np.s_[60, 5:], np.s_[30:34, 40:44]])
    matrix = _laplacian(pairs, np.ones(len(pairs)), len(places))
    target = np.zeros((len(places), 2))
    target[[5, -7], 0] = 1, -1
    target[[2000, -1], 1] = 2, -2
    solver = Multigrid(matrix, places, np.zeros(len(places), int))
    result = solver.solve(target)
    exact = linalg.spsolve(matrix[1:, 1:].tocsc(), target[1:])
    np.testing.assert_allclose(result[1:] - result[0], exact, atol=1e-6 * np.ptp(exact))
    assert solver.steps < 30


def test_two_planes_joined_by_strong_and_weak_links():
    pairs, places = _grid(40, 40)
    count = len(places)
    links = np.array([[100, 100 + count], [1500, 1500 + count]])
    pairs = np.concatenate([pairs, pairs + count, links])
    matrix = _laplacian(pairs, np.append(np.ones(len(pairs) - 2), [1e4, 1e-3]), 2 * count)
    target = np.zeros((2 * count, 1))
    target[[0, -1], 0] = 1, -1
    solver = Multigrid(matrix, np.concatenate([places, places]), np.repeat([0, 1], count))
    result = solver.solve(target)
    exact = linalg.spsolve(matrix[1:, 1:].tocsc(), target[1:, 0])
    assert np.abs(result[1:, 0] - result[0, 0] - exact).max() < 1e-6 * np.ptp(exact)


def test_elimination_gives_the_same_as_the_copies():
    pairs, places = _grid(60, 40, [np.s_[30, 5:]])
    matrix = _laplacian(pairs, np.ones(len(pairs)), len(places))
    currents = np.zeros((len(places), 1))
    currents[[3, -4], 0] = 1, -1
    direct, copies = voltages(matrix, places, np.zeros(len(places), int), currents), Multigrid(matrix, places, np.zeros(len(places), int)).solve(currents)
    np.testing.assert_allclose(direct - direct[0], copies - copies[0], atol=1e-6 * np.ptp(direct))


def test_separate_copper_needs_its_own_balance():
    pairs, places = _grid(3, 1)
    pairs = np.concatenate([pairs, pairs + 3])
    matrix = _laplacian(pairs, np.ones(4), 6)
    solver = Multigrid(matrix, np.concatenate([places, places]), np.repeat([0, 1], 3))
    result = solver.solve(np.array([[1.0], [0], [-1], [2], [0], [-2]]))
    assert np.diff(result[:, 0])[[0, 1, 3, 4]] == pytest.approx([-1, -1, -2, -2])
