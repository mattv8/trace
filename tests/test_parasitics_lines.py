"""Cross-section constants against exact solutions, published values and an independent boundary-element solver."""

import math
from itertools import pairwise

import numpy as np
import parasitics_reference as reference
import pytest

from tracecad.sim.parasitics.lines import (
    EPS0,
    MU0,
    CrossSection,
    Side,
    mean_log_distance,
    plane_loss,
)

AIR = Side((), False)
COPPER_OHM_M = 1.72e-8

# Track width and dielectric height in mm for 35 um copper, from fine-line inner layers to a two-layer power track.
GEOMETRIES = [(width, height) for height in (0.1, 0.2, 0.5, 1.5) for width in (0.15, 0.3, 1.0, 3.0)]


def surface(width, thickness, height, permittivity=1.0):
    return CrossSection(width, thickness, Side(((height, permittivity),), True), AIR)


def _elliptic(modulus):
    a, b = 1.0, math.sqrt(1 - modulus**2)
    for _ in range(60):
        a, b = (a + b) / 2, math.sqrt(a * b)
    return math.pi / 2 / a


def _incomplete(angle, squared, power, points=20001):
    t = np.linspace(0, angle, points)
    values = (1 - squared * np.sin(t)**2)**power
    step = t[1] - t[0]
    return step / 3 * (values[0] + values[-1] + 4 * values[1:-1:2].sum() + 2 * values[2:-1:2].sum())


def _exact_strip_over_ground(modulus):
    """Width over height and C'/eps0 of a thin strip in air, from the conformal map of two equal strips (Love 1923)."""
    squared, complement = modulus**2, 1 - modulus**2
    whole, other = _elliptic(modulus), _elliptic(math.sqrt(complement))
    energy = _incomplete(math.pi / 2, complement, 0.5)
    angle = math.asin(math.sqrt((1 - energy / other) / complement))
    ratio = 4 / math.pi * (other * _incomplete(angle, complement, 0.5) - energy * _incomplete(angle, complement, -0.5))
    return ratio, 2 * other / whole, squared


@pytest.mark.parametrize("modulus", [0.9, 0.3, 0.1, 0.01, 0.001])
def test_thin_strip_over_ground_matches_the_exact_conformal_solution(modulus):
    ratio, exact, _ = _exact_strip_over_ground(modulus)
    assert surface(ratio, 0.0, 1.0).capacitance() / EPS0 == pytest.approx(exact, rel=3e-3)
    assert reference.capacitance(ratio, 0.0, 1.0, []) / EPS0 == pytest.approx(exact, rel=3e-4)


@pytest.mark.parametrize("ratio", [0.2, 1.0, 3.0])
def test_thin_strip_between_grounds_matches_cohns_exact_solution(ratio):
    exact = 4 * _elliptic(math.tanh(math.pi * ratio / 2)) / _elliptic(1 / math.cosh(math.pi * ratio / 2))
    half = Side(((0.5, 4.4),), True)
    assert CrossSection(ratio, 0.0, half, half).capacitance() / EPS0 == pytest.approx(4.4 * exact, rel=3e-3)
    assert reference.capacitance(ratio, 0.0, 0.5, [], lid=1.0) / EPS0 == pytest.approx(exact, rel=3e-4)


@pytest.mark.parametrize("ratio", [0.1, 0.5, 1.0, 3.0, 10.0])
@pytest.mark.parametrize("permittivity", [2.2, 4.4, 10.0])
def test_effective_permittivity_matches_hammerstad_and_jensen(ratio, permittivity):
    # E. Hammerstad, O. Jensen, IEEE MTT-S 1980, quoted to 0.2 % for thin strips; see qucs.github.io/tech/node75.html.
    a = (1 + math.log((ratio**4 + (ratio / 52)**2) / (ratio**4 + 0.432)) / 49
         + math.log(1 + (ratio / 18.1)**3) / 18.7)
    b = 0.564 * ((permittivity - 0.9) / (permittivity + 3))**0.053
    published = (permittivity + 1) / 2 + (permittivity - 1) / 2 * (1 + 10 / ratio)**(-a * b)
    filled = surface(ratio, 0.0, 1.0, permittivity).capacitance() / surface(ratio, 0.0, 1.0).capacitance()
    assert filled == pytest.approx(published, rel=3e-3)


def test_strip_line_inductance_matches_the_published_nbs_value():
    # Brooke, Hoer, Love, J. Res. NBS 71C, 59 (1967): b = W = 0.5 cm, 0.025 cm between the inner tapes, outer tapes
    # 2 cm wide give 0.201344 uH/m at high frequency. Infinite planes and closed side walls lower it slightly.
    half = Side(((2.375, 1.0),), True)
    assert CrossSection(5.0, 0.25, half, half).surface_inductance() * 1e6 == pytest.approx(0.201344, rel=0.01)


@pytest.mark.parametrize("thickness", [0.0175, 0.035, 0.07])
@pytest.mark.parametrize("width, height", GEOMETRIES)
def test_surface_inductance_stays_within_half_a_percent(width, height, thickness):
    expected = reference.external_inductance(width, thickness, height)
    assert surface(width, thickness, height).surface_inductance() == pytest.approx(expected, rel=6e-3, abs=0)


@pytest.mark.parametrize("width, height", GEOMETRIES)
def test_capacitance_of_every_layer_stays_within_five_percent(width, height):
    thickness, cover = 0.035, 0.2
    below = reference.Slab(height, 4.4)
    assert surface(width, thickness, height, 4.4).capacitance() == pytest.approx(
        reference.capacitance(width, thickness, height, [below]), rel=0.05, abs=0)
    buried = CrossSection(width, thickness, Side(((height, 4.4),), True), Side(((cover, 4.0),), False))
    assert buried.capacitance() == pytest.approx(
        reference.capacitance(width, thickness, height, [below, reference.Slab(height + thickness + cover, 4.0)]), rel=0.05, abs=0)
    mixed = CrossSection(width, thickness, Side(((height / 2, 4.6), (height / 2, 3.2)), True), AIR)
    assert mixed.capacitance() == pytest.approx(
        reference.capacitance(width, thickness, height, [reference.Slab(height / 2, 3.2), reference.Slab(height, 4.6)]),
        rel=0.05, abs=0)
    closed = CrossSection(width, thickness, Side(((height, 4.4),), True), Side(((2 * height, 4.4),), True))
    assert closed.capacitance() == pytest.approx(
        4.4 * reference.capacitance(width, thickness, height, [], lid=3 * height + thickness), rel=0.02, abs=0)


@pytest.mark.parametrize("permittivity", [2.2, 4.4])
@pytest.mark.parametrize("length, width, height", [
    (0.8, 0.8, 0.2), (1.7, 1.7, 0.5), (3.0, 0.8, 0.5), (1.8, 1.1, 1.5), (0.8, 0.8, 1.5), (6.0, 1.0, 1.0)])
def test_open_ends_give_pads_the_capacitance_of_a_three_dimensional_plate(length, width, height, permittivity):
    line = surface(width, 0.0, height, permittivity)
    pad = line.capacitance() * (length + 2 * line.end_extension()) * 1e-3
    assert pad == pytest.approx(reference.plate_capacitance(length, width, height, permittivity), rel=0.085, abs=0)


def test_lengthening_the_plate_adds_the_exact_capacitance_of_a_strip():
    ratio, exact, _ = _exact_strip_over_ground(0.1)
    longer, shorter = (reference.plate_capacitance(length, ratio, 1.0, 1.0, panels=20) for length in (24.0, 16.0))
    assert (longer - shorter) / 8e-3 / EPS0 == pytest.approx(exact, rel=0.01)


def _over_copper(width, height, plane_mm):
    """Resistive filaments of a 35 um track and a 40 mm wide plane, crowded beneath the track."""
    scale = 0.35 * height
    edges = scale * np.sinh(np.linspace(-1, 1, 91) * math.asinh(20 / scale))
    depths = np.linspace(-plane_mm, 0, 4)
    plane = np.array([(a, b, c, d) for a, b in pairwise(edges) for c, d in pairwise(depths)])
    track = reference._split(reference.Strip(-width / 2, width / 2, height, height + 0.035), 24, 6)
    return lambda frequencies: reference.line_impedance([track], [plane], COPPER_OHM_M, frequencies)


@pytest.mark.parametrize("width, height, plane_mm", [(0.3, 0.465, 0.035), (0.25, 1.5, 0.035), (1.0, 0.5, 0.0175)])
def test_inductance_lies_between_even_and_surface_current(width, height, plane_mm):
    solve = _over_copper(width, height, plane_mm)
    distance = 2 * height + 0.035 + plane_mm
    even = MU0 / (2 * math.pi) * (mean_log_distance(0, distance, width, width)
                                  - mean_log_distance(0, 0, width + 0.035, width + 0.035))
    formed = 2 * COPPER_OHM_M / (plane_mm * 1e-3) / (math.pi * MU0 * height * 1e-3)
    (_, slow), (_, middle), (_, fast) = solve([1e3, formed, 1e8])
    assert middle == pytest.approx(even, rel=0.03)
    assert surface(width, 0.035, height).surface_inductance() < fast < even
    # Below the formation frequency the plane's resistance spreads the return and the inductance rises.
    assert slow > 1.15 * even


@pytest.mark.parametrize("width, height", [(0.3, 0.465), (1.0, 0.2), (0.25, 1.5)])
@pytest.mark.parametrize("frequency", [3e6, 1e7, 3e7])
def test_resistance_estimate_is_a_close_upper_bound(width, height, frequency):
    (exact, _), = _over_copper(width, height, 0.035)([frequency])
    flat = COPPER_OHM_M / (width * 0.035e-6) + plane_loss(width, height + 0.035, COPPER_OHM_M / 35e-6)
    estimate = math.hypot(flat, surface(width, 0.035, height).skin_resistance(COPPER_OHM_M, frequency))
    assert exact <= estimate <= 1.25 * exact


def test_geometry_outside_the_model_is_refused():
    with pytest.raises(ValueError, match="half its width"):
        surface(0.1, 0.06, 0.2)
    with pytest.raises(ValueError, match="return plane"):
        CrossSection(0.3, 0.035, AIR, AIR)
