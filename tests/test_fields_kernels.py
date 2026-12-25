"""Integrals of 1/R over flat cells against numerical quadrature, and convolutions against direct sums."""

import numpy as np
import pytest

from tracecad.fields import kernels


def _between_cells(dx, dy, z, pitch, points=24):
    nodes, weights = np.polynomial.legendre.leggauss(points)
    u, w = nodes * pitch / 2, weights * pitch / 2
    x, y, x2, y2 = np.meshgrid(u, u, u + dx, u + dy, indexing="ij")
    weight = np.einsum("i,j,k,l->ijkl", w, w, w, w)
    return (weight / np.sqrt((x - x2) ** 2 + (y - y2) ** 2 + z**2)).sum() / (4 * np.pi * pitch**2)


@pytest.mark.parametrize("dx, dy, z", [(0.0, 0.0, 0.3), (0.25, 0.0, 0.2), (1.0, 0.5, 0.0), (20.0, 3.0, 0.2)])
def test_mutual_integral_of_two_cells(dx, dy, z):
    value = kernels.between_cells(np.array([dx]), np.array([dy]), z, 0.25)[0]
    assert value == pytest.approx(_between_cells(dx, dy, z, 0.25), rel=2e-4)


def test_own_integral_of_a_square():
    """Known mean of 1/R over a unit square with itself: 4 (ln(1 + sqrt 2) + (1 - sqrt 2) / 3)."""
    exact = 4 * (np.log(1 + np.sqrt(2)) + (1 - np.sqrt(2)) / 3)
    assert kernels.between_cells(np.zeros(1), np.zeros(1), 0.0, 1.0)[0] * 4 * np.pi == pytest.approx(exact, rel=1e-9)


@pytest.mark.parametrize("dx, dy, z", [(0.0, 0.0, 0.2), (0.125, 0.25, 0.0), (9.0, 2.0, 0.2)])
def test_integral_from_a_point_to_a_cell(dx, dy, z):
    nodes, weights = np.polynomial.legendre.leggauss(400)
    u, w = nodes * 0.125, weights * 0.125
    x, y = np.meshgrid(u + dx, u + dy, indexing="ij")
    direct = (np.outer(w, w) / np.sqrt(x**2 + y**2 + z**2)).sum() / (4 * np.pi * 0.25**2)
    assert kernels.point_to_cell(np.array([dx]), np.array([dy]), z, 0.25)[0] == pytest.approx(direct, rel=5e-3)


def test_convolution_is_the_sum_over_all_pairs():
    rng = np.random.default_rng(1)
    source = rng.normal(size=(9, 7))
    space = kernels.Space((9, 7), 0.25)
    result = space.back(space.forward(source) * space.transform(lambda x, y: kernels.between_cells(x, y, 0.2, 0.25)))
    x, y = np.meshgrid(np.arange(9) * 0.25, np.arange(7) * 0.25, indexing="ij")
    direct = [[(kernels.between_cells(x - a, y - b, 0.2, 0.25) * source).sum() for b in y[0]] for a in x[:, 0]]
    np.testing.assert_allclose(result, direct, rtol=1e-4, atol=1e-6)
