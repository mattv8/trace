"""Independent verification tests for analytical field references and PyPEEC reference data."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from tests import fields_reference as ref
from tests import parasitics_reference as bem

DATA_DIR = Path(__file__).parent / "data" / "fields"
SLOT_JSON = DATA_DIR / "reference_slot.json"
VIAS_JSON = DATA_DIR / "reference_vias.json"
EXPECTED_FREQS = [100_000, 1_000_000, 10_000_000]
EXPECTED_HEIGHTS = ["0.5", "1.0", "2.0"]


def _gauss_legendre(func, low: float, high: float, order: int = 64) -> np.ndarray:
    """Integrate ``func(t)`` on ``[low, high]`` using Gauss-Legendre quadrature."""
    nodes, weights = np.polynomial.legendre.leggauss(order)
    mid = 0.5 * (low + high)
    half = 0.5 * (high - low)
    t = mid + half * nodes
    vals = np.asarray([func(float(ti)) for ti in t], dtype=np.float64)
    return half * np.tensordot(weights, vals, axes=([0], [0]))


# --- 1. strip_over_plane ---


def test_strip_over_plane_matches_numerical_image_integration() -> None:
    width, height, current = 1.0e-3, 0.245e-3, 1.5
    ys = np.array([0.0, 0.25e-3, 0.5e-3, 1.5e-3, 10.0e-3, 50.0e-3])
    got = ref.strip_over_plane(ys, width, height, current)
    expected = np.array(
        [
            float(
                _gauss_legendre(
                    lambda yp, yv=float(y): (current / (math.pi * width))
                    * height
                    / ((yv - yp) ** 2 + height**2),
                    -0.5 * width,
                    0.5 * width,
                    order=96,
                )
            )
            for y in ys
        ]
    )
    assert np.allclose(got, expected, rtol=1e-12, atol=0.0)


def test_strip_over_plane_integrates_to_total_current_and_limits() -> None:
    width, height, current = 1.2e-3, 0.3e-3, 2.5
    # Integrate y in (-inf, +inf) via y = h * tan(theta), dy = h / cos^2(theta) dtheta.
    total = float(
        _gauss_legendre(
            lambda th: ref.strip_over_plane(height * math.tan(th), width, height, current)
            * height
            / (math.cos(th) ** 2),
            -0.5 * math.pi + 1e-7,
            0.5 * math.pi - 1e-7,
            order=256,
        )
    )
    assert math.isclose(total, current, rel_tol=1e-6)

    # Narrow-strip limit (w << h) matches single filament image formula.
    y = 0.4e-3
    narrow = ref.strip_over_plane(y, 1e-6 * height, height, current)
    filament_limit = (current / math.pi) * height / (y * y + height * height)
    assert math.isclose(narrow, filament_limit, rel_tol=1e-10)

    # Close-strip limit (h << w): uniform I/w inside strip, 0 outside.
    close_h = 1e-7 * width
    assert math.isclose(ref.strip_over_plane(0.0, width, close_h, current), current / width, rel_tol=1e-6)
    assert ref.strip_over_plane(width, width, close_h, current) < 1e-6 * (current / width)


# --- 2. filament_field ---


def test_filament_field_matches_biot_savart_quadrature() -> None:
    start = np.array([0.002, -0.003, 0.001])
    end = np.array([0.017, 0.005, -0.002])
    current = 3.2
    seg = end - start
    points = np.array(
        [
            [0.010, 0.002, 0.004],
            [0.002, -0.003, 0.0015],  # near start
            [0.0095, 0.001, -0.0004],  # very close to segment (tests cancellation guard)
            [0.120, -0.080, 0.050],  # far field
            start - 0.5 * seg,  # collinear extension outside segment
        ]
    )
    got = ref.filament_field(points, start, end, current)
    for idx, pt in enumerate(points):
        def integrand(t: float, p=pt) -> np.ndarray:
            r_vec = p - (start + t * seg)
            dist = float(np.linalg.norm(r_vec))
            return np.cross(seg, r_vec) / (dist**3)

        # Split around the closest point along the segment so quadrature resolves near-wire peaks.
        t_proj = float(np.clip(np.dot(pt - start, seg) / np.dot(seg, seg), 0.0, 1.0))
        d_perp = float(np.linalg.norm(pt - (start + t_proj * seg)))
        span = min(0.5, max(d_perp / float(np.linalg.norm(seg)), 1e-3))
        cuts = sorted({0.0, max(0.0, t_proj - span), t_proj, min(1.0, t_proj + span), 1.0})
        integral = sum(
            _gauss_legendre(integrand, cuts[k], cuts[k + 1], order=64)
            for k in range(len(cuts) - 1)
            if cuts[k + 1] > cuts[k]
        )
        expected = (ref.MU0 * current / (4.0 * math.pi)) * integral
        assert np.allclose(got[idx], expected, rtol=1e-11, atol=1e-15)


def test_filament_field_infinite_wire_and_square_loop_limits() -> None:
    current = 2.0
    dist = 0.005
    # Very long wire along +x; at +y, B points in +z with magnitude mu0 * I / (2 * pi * d).
    b_long = ref.filament_field([0.0, dist, 0.0], [-1e3, 0.0, 0.0], [1e3, 0.0, 0.0], current)
    expected_inf = ref.MU0 * current / (2.0 * math.pi * dist)
    assert np.allclose(b_long, [0.0, 0.0, expected_inf], rtol=1e-9, atol=1e-15)

    # Exact center field of a square loop of side a in the z = 0 plane.
    side = 0.02
    half = 0.5 * side
    corners = [
        np.array([-half, -half, 0.0]),
        np.array([half, -half, 0.0]),
        np.array([half, half, 0.0]),
        np.array([-half, half, 0.0]),
    ]
    b_square = sum(
        ref.filament_field([0.0, 0.0, 0.0], corners[k], corners[(k + 1) % 4], current)
        for k in range(4)
    )
    expected_square = 2.0 * math.sqrt(2.0) * ref.MU0 * current / (math.pi * side)
    assert np.allclose(b_square, [0.0, 0.0, expected_square], rtol=1e-13, atol=1e-16)


# --- 3. strip_field ---


def test_strip_field_matches_infinite_strip_closed_form() -> None:
    width = 2.0e-3
    current = 1.5
    half_len = 5.0  # 2500x width -> infinite-strip limit
    pts = np.array(
        [
            [0.0, 0.0, 0.5e-3],
            [0.0, 0.7e-3, 1.0e-3],
            [0.0, -1.5e-3, 2.0e-3],
            [0.0, 2.5e-3, 0.4e-3],
        ]
    )
    got = ref.strip_field(pts, [-half_len, 0.0, 0.0], [half_len, 0.0, 0.0], width, current, filaments=128)
    for idx, (_, y, z) in enumerate(pts):
        by_exact = -(ref.MU0 * current / (2.0 * math.pi * width)) * math.atan2(
            width * z, z * z + y * y - 0.25 * width * width
        )
        bz_exact = (ref.MU0 * current / (4.0 * math.pi * width)) * math.log(
            ((y + 0.5 * width) ** 2 + z * z) / ((y - 0.5 * width) ** 2 + z * z)
        )
        assert np.allclose(got[idx], [0.0, by_exact, bz_exact], rtol=5e-5, atol=1e-12)


def test_strip_field_matches_2d_surface_quadrature_for_rotated_finite_strip() -> None:
    start = np.array([0.001, 0.002, 0.0005])
    end = np.array([0.011, 0.009, 0.0005])
    width = 1.6e-3
    current = 2.2
    point = np.array([0.007, 0.004, 0.0025])

    got_32 = ref.strip_field(point, start, end, width, current, filaments=32)
    got_64 = ref.strip_field(point, start, end, width, current, filaments=64)

    # Independent 2D Gauss-Legendre integral over the rectangular strip surface.
    axis = end - start
    horiz_len = math.hypot(float(axis[0]), float(axis[1]))
    transverse = np.array([-axis[1] / horiz_len, axis[0] / horiz_len, 0.0])
    u_nodes, u_w = np.polynomial.legendre.leggauss(24)
    v_nodes, v_w = np.polynomial.legendre.leggauss(24)
    u_pts = 0.5 * (u_nodes + 1.0)
    v_pts = 0.5 * width * v_nodes
    total = np.zeros(3)
    for iu, u in enumerate(u_pts):
        for iv, v in enumerate(v_pts):
            src = start + u * axis + v * transverse
            r_vec = point - src
            r_mag = float(np.linalg.norm(r_vec))
            total += (0.5 * u_w[iu]) * (0.5 * width * v_w[iv]) * np.cross(axis, r_vec) / (r_mag**3)
    expected = (ref.MU0 * (current / width) / (4.0 * math.pi)) * total
    assert np.allclose(got_64, expected, rtol=2e-5, atol=1e-14)
    # Midpoint quadrature converges at O(1/N^2): doubling filaments cuts error by ~4x.
    err_32 = float(np.linalg.norm(got_32 - expected))
    err_64 = float(np.linalg.norm(got_64 - expected))
    assert err_32 / err_64 > 3.5


# --- 4. loop_axis_field ---


def test_loop_axis_field_matches_polygon_and_limits() -> None:
    radius = 0.015
    current = 1.8
    zs = np.array([0.0, 0.005, 0.02, 0.1])
    got = ref.loop_axis_field(zs, radius, current)

    # Build a 360-segment regular polygon loop in z = 0 and sum filament_field.
    n_seg = 360
    angles = np.linspace(0.0, 2.0 * math.pi, n_seg + 1)
    pts = np.column_stack([np.zeros_like(zs), np.zeros_like(zs), zs])
    b_poly = np.zeros_like(pts)
    for k in range(n_seg):
        p1 = np.array([radius * math.cos(angles[k]), radius * math.sin(angles[k]), 0.0])
        p2 = np.array([radius * math.cos(angles[k + 1]), radius * math.sin(angles[k + 1]), 0.0])
        b_poly += ref.filament_field(pts, p1, p2, current)
    assert np.allclose(b_poly[:, 2], got, rtol=2e-4)
    assert np.allclose(b_poly[:, :2], 0.0, atol=1e-15)

    # Center value and far-field magnetic dipole limit.
    assert math.isclose(ref.loop_axis_field(0.0, radius, current), ref.MU0 * current / (2.0 * radius), rel_tol=1e-14)
    z_far = 50.0 * radius
    moment = current * math.pi * radius * radius
    dipole = ref.MU0 * moment / (2.0 * math.pi * z_far**3)
    assert math.isclose(ref.loop_axis_field(z_far, radius, current), dipole, rel_tol=1e-3)


# --- 5. two_contacts ---


def test_two_contacts_matches_bipolar_equipotential_and_limits() -> None:
    sheet_ohm = 0.5e-3
    radius = 0.4e-3
    for distance in (1.2e-3, 3.0e-3, 20.0e-3):
        got = ref.two_contacts(sheet_ohm, radius, distance)
        # Exact bipolar image centers at x = +/- c where c = sqrt((d/2)^2 - a^2).
        c = math.sqrt((0.5 * distance) ** 2 - radius**2)
        theta = np.linspace(0.0, 2.0 * math.pi, 128, endpoint=False)
        x_rim = 0.5 * distance + radius * np.cos(theta)
        y_rim = radius * np.sin(theta)
        r_plus = np.hypot(x_rim - c, y_rim)
        r_minus = np.hypot(x_rim + c, y_rim)
        # Potential for +1 A at +c and -1 A at -c; must be constant on the circle.
        phi_rim = (sheet_ohm / (2.0 * math.pi)) * np.log(r_minus / r_plus)
        assert np.allclose(phi_rim, phi_rim[0], rtol=1e-13)
        # Resistance between +circle (+phi_rim) and -circle (-phi_rim) is 2 * phi_rim / (1 A).
        assert math.isclose(got, 2.0 * float(phi_rim[0]), rel_tol=1e-13)

    # Far-field limit d >> 2a approaches (Rs / pi) * ln(d / a).
    far_d = 1000.0 * radius
    assert math.isclose(
        ref.two_contacts(sheet_ohm, radius, far_d),
        (sheet_ohm / math.pi) * math.log(far_d / radius),
        rel_tol=1e-5,
    )
    assert ref.two_contacts(sheet_ohm, radius, 2.0 * radius) == 0.0


# --- 6. annulus ---


def test_annulus_matches_numerical_integration_and_thin_ring_limit() -> None:
    sheet_ohm = 4.914e-4
    inner, outer = 0.5e-3, 4.5e-3
    got = ref.annulus(sheet_ohm, inner, outer)
    integrated = float(_gauss_legendre(lambda r: sheet_ohm / (2.0 * math.pi * r), inner, outer, order=64))
    assert math.isclose(got, integrated, rel_tol=1e-12)

    # Series additivity across an intermediate radius.
    mid = 1.7e-3
    assert math.isclose(
        ref.annulus(sheet_ohm, inner, mid) + ref.annulus(sheet_ohm, mid, outer),
        got,
        rel_tol=1e-14,
    )

    # Thin-ring limit matches bar(sheet_ohm, radial_thickness, circumference).
    dr = 1e-5 * inner
    r_mid = inner + 0.5 * dr
    assert math.isclose(
        ref.annulus(sheet_ohm, inner, inner + dr),
        ref.bar(sheet_ohm, dr, 2.0 * math.pi * r_mid),
        rel_tol=1e-10,
    )


# --- 7. bar ---


def test_bar_matches_resistor_grid_and_scaling() -> None:
    sheet_ohm = 0.002
    length, width = 0.015, 0.005
    got = ref.bar(sheet_ohm, length, width)

    # Independent check: discrete nx x ny finite-difference conductance network.
    nx, ny = 30, 10
    dx, dy = length / nx, width / ny
    gx = (dy / dx) / sheet_ohm  # conductance of one horizontal cell step
    # Uniform potential drop across nx series slices of ny parallel cells each:
    r_grid = nx / (ny * gx)
    assert math.isclose(got, r_grid, rel_tol=1e-14)
    # Series and parallel composition identities.
    assert math.isclose(ref.bar(sheet_ohm, length / 2, width) * 2.0, got, rel_tol=1e-14)
    assert math.isclose(ref.bar(sheet_ohm, length, width / 2) / 2.0, got, rel_tol=1e-14)


# --- 8. microstrip ---


def test_microstrip_matches_bem_and_physical_limits() -> None:
    # 1. Air-filled (er = 1) must give exact eps_eff = 1 regardless of thickness.
    for thickness in (0.0, 0.035e-3, 0.1e-3):
        eps_air, _ = ref.microstrip(0.5e-3, 0.25e-3, thickness, 1.0)
        assert math.isclose(eps_air, 1.0, rel_tol=1e-14)

    # 2. Inductance per unit length L = Z0 * sqrt(eps_eff) / c0 is invariant to er.
    for thickness in (0.0, 0.035e-3):
        eps1, z1 = ref.microstrip(0.8e-3, 0.5e-3, thickness, 1.0)
        eps4, z4 = ref.microstrip(0.8e-3, 0.5e-3, thickness, 4.4)
        eps10, z10 = ref.microstrip(0.8e-3, 0.5e-3, thickness, 10.2)
        l1 = z1 * math.sqrt(eps1) / ref.C0
        l4 = z4 * math.sqrt(eps4) / ref.C0
        l10 = z10 * math.sqrt(eps10) / ref.C0
        assert math.isclose(l4, l1, rel_tol=1e-13)
        assert math.isclose(l10, l1, rel_tol=1e-13)

    # 3. Literature alumina benchmarks (Hammerstad & Jensen 1980, w/h = 1, t = 0):
    #    er = 9.8 -> eps_eff ~= 6.579, Z0 ~= 49.29 ohm; er = 10.0 -> eps_eff ~= 6.705, Z0 ~= 48.82 ohm.
    eps_98, z_98 = ref.microstrip(1.0e-3, 1.0e-3, 0.0, 9.8)
    assert math.isclose(eps_98, 6.579, rel_tol=2e-3)
    assert math.isclose(z_98, 49.29, rel_tol=2e-3)
    eps_10, z_10 = ref.microstrip(1.0e-3, 1.0e-3, 0.0, 10.0)
    assert math.isclose(eps_10, 6.705, rel_tol=2e-3)
    assert math.isclose(z_10, 48.82, rel_tol=2e-3)

    # 4. Wide-strip parallel-plate limit (w >> h): eps_eff -> er, Z0 -> eta0 / sqrt(er) * (h / w).
    w_wide, h_thin, er = 2.0, 1.0e-4, 4.2
    eps_w, z_w = ref.microstrip(w_wide, h_thin, 0.0, er)
    assert math.isclose(eps_w, er, rel_tol=5e-4)
    assert math.isclose(z_w, (ref.ETA0 / math.sqrt(er)) * (h_thin / w_wide), rel_tol=1e-3)

    # 5. Cross-check against independent 2D boundary-element electrostatics solver.
    height_mm = 0.5
    for width_mm, thickness_mm, er_val in (
        (0.5, 0.0, 4.2),
        (1.0, 0.0, 4.2),
        (1.0, 0.035, 4.2),
        (0.5, 0.035, 9.8),
    ):
        eps_hj, z0_hj = ref.microstrip(width_mm * 1e-3, height_mm * 1e-3, thickness_mm * 1e-3, er_val)
        c_air = bem.capacitance(width_mm, thickness_mm, height_mm, [])
        c_sub = bem.capacitance(width_mm, thickness_mm, height_mm, [bem.Slab(height_mm, er_val)])
        eps_bem = c_sub / c_air
        z0_bem = 1.0 / (ref.C0 * math.sqrt(c_air * c_sub))
        assert math.isclose(eps_hj, eps_bem, rel_tol=6e-3)
        assert math.isclose(z0_hj, z0_bem, rel_tol=6e-3)


# --- 9. parallel_plates ---


def test_parallel_plates_matches_field_energy_and_microstrip_limit() -> None:
    area, gap, er = 0.02 * 0.03, 0.245e-3, 4.4
    got = ref.parallel_plates(area, gap, er)

    # Independent check via electrostatic energy W = 0.5 * eps0 * er * integral(|E|^2 dV), C = 2W / V^2.
    voltage = 3.3
    e_field = voltage / gap
    energy = float(
        _gauss_legendre(
            lambda _z: 0.5 * ref.EPS0 * er * e_field * e_field * area,
            0.0,
            gap,
            order=16,
        )
    )
    assert math.isclose(got, 2.0 * energy / (voltage * voltage), rel_tol=1e-14)

    # Matches wide-microstrip capacitance per unit length C' = sqrt(eps_eff) / (c0 * Z0).
    w_wide, h_gap = 0.5, 1.0e-4
    eps_w, z_w = ref.microstrip(w_wide, h_gap, 0.0, er)
    c_per_m_microstrip = math.sqrt(eps_w) / (ref.C0 * z_w)
    c_per_m_plates = ref.parallel_plates(w_wide * 1.0, h_gap, er)
    assert math.isclose(c_per_m_plates, c_per_m_microstrip, rel_tol=2e-3)


# --- Input validation ---


def test_validation_rejects_invalid_geometry() -> None:
    with pytest.raises(ValueError):
        ref.strip_over_plane(0.0, 0.0, 1e-3, 1.0)
    with pytest.raises(ValueError):
        ref.filament_field([0.0, 0.0], [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], 1.0)
    with pytest.raises(ValueError):
        ref.strip_field([0.0, 0.0, 1.0], [0.0, 0.0, 0.0], [0.0, 0.0, 1.0], 1e-3, 1.0, 8)
    with pytest.raises(ValueError):
        ref.loop_axis_field(0.0, -1.0, 1.0)
    with pytest.raises(ValueError):
        ref.two_contacts(1e-3, 1e-3, 1.5e-3)
    with pytest.raises(ValueError):
        ref.annulus(1e-3, 2e-3, 1e-3)
    with pytest.raises(ValueError):
        ref.bar(1e-3, -1.0, 1.0)
    with pytest.raises(ValueError):
        ref.microstrip(1e-3, 1e-3, 0.0, 0.5)
    with pytest.raises(ValueError):
        ref.parallel_plates(1e-4, 0.0, 4.0)


# --- PyPEEC 5.8 offline reference datasets ---


def _plane_kx(plane_entry: dict) -> np.ndarray:
    return np.asarray(plane_entry["kx_re"], dtype=np.float64) + 1j * np.asarray(
        plane_entry["kx_im"], dtype=np.float64
    )


def test_pypeec_reference_files_exist_within_size_budget() -> None:
    assert SLOT_JSON.is_file(), f"missing {SLOT_JSON}"
    assert VIAS_JSON.is_file(), f"missing {VIAS_JSON}"
    total_bytes = SLOT_JSON.stat().st_size + VIAS_JSON.stat().st_size
    assert total_bytes <= 200_000, f"combined JSON size {total_bytes} exceeds 200 kB"


@pytest.mark.parametrize("path,expected_case", [(SLOT_JSON, "slot"), (VIAS_JSON, "vias")])
def test_pypeec_reference_schema_and_convergence(path: Path, expected_case: str) -> None:
    data = json.loads(path.read_text())
    assert data["case"] == expected_case
    assert data["solver"]["name"] == "PyPEEC"
    assert data["solver"]["version"].startswith("5.8")
    assert len(data["solver"]["pitches_mm"]) == 2
    assert data["frequencies_hz"] == EXPECTED_FREQS
    assert data["lattice"]["pitch_mm"] == 1.0
    assert len(data["lattice"]["x_mm"]) == 30
    assert len(data["lattice"]["y_mm"]) == 20
    assert data["lattice"]["b_heights_above_track_mm"] == [0.5, 1.0, 2.0]

    conv = data["pitch_convergence"]["by_frequency_hz"]
    for freq in EXPECTED_FREQS:
        f_key = str(freq)
        entry = data["results"][f_key]
        c_entry = conv[f_key]
        for plane_name, diff_pct in c_entry["plane_k_rms_rel_diff_pct"].items():
            assert 0.0 <= diff_pct < 5.0, f"{path.name} {f_key} {plane_name} K diff {diff_pct}%"
        peaks = []
        for h_key in EXPECTED_HEIGHTS:
            b_arr = np.asarray(entry["b_mag_uT"][h_key], dtype=np.float64)
            assert b_arr.shape == (30, 20)
            assert np.all(np.isfinite(b_arr)) and np.all(b_arr >= 0.0)
            # Symmetric geometry across y = 10 mm -> |B| symmetric under y-reversal.
            assert np.allclose(b_arr, b_arr[:, ::-1], rtol=2e-3, atol=1e-2)
            assert 0.0 <= c_entry["b_mag_rms_rel_diff_pct"][h_key] < 5.0
            peaks.append(float(b_arr.max()))
        assert peaks[0] > peaks[1] > peaks[2]


def test_pypeec_slot_current_conservation_and_physics() -> None:
    data = json.loads(SLOT_JSON.read_text())
    for freq in EXPECTED_FREQS:
        res = data["results"][str(freq)]
        gnd = res["planes"]["gnd"]
        assert gnd["x_index_range"] == [0, 30]
        kx = _plane_kx(gnd)
        assert kx.shape == (30, 20)
        # Current across every 1 mm column between source (x=5..5.5) and via (x=24.5..25) sums to -1 A within 1%.
        col_currents = kx[6:24, :].sum(axis=1) * 1.0e-3
        assert np.all(np.abs(col_currents + 1.0) < 0.01)

    # At 10 MHz, away from the slot (x = 9.5 mm), return density under track matches strip_over_plane.
    kx_10m = _plane_kx(data["results"]["10000000"]["planes"]["gnd"])
    y_samples = np.linspace(9.0, 10.0, 64)
    expected_under = float(
        np.mean(ref.strip_over_plane((y_samples - 10.0) * 1e-3, 1.0e-3, 0.245e-3, 1.0))
    )
    assert math.isclose(abs(kx_10m[9, 9]), expected_under, rel_tol=0.05)
    assert math.isclose(abs(kx_10m[9, 10]), expected_under, rel_tol=0.05)

    # Slot detour increases |B| directly over the slot (x = 14.5..15.5 mm) compared to unbroken plane (x = 9.5 mm).
    b_05 = np.asarray(data["results"]["10000000"]["b_mag_uT"]["0.5"], dtype=np.float64)
    assert b_05[14, 9] > b_05[9, 9]


def test_pypeec_vias_current_conservation_and_symmetry() -> None:
    data = json.loads(VIAS_JSON.read_text())
    for freq in EXPECTED_FREQS:
        res = data["results"][str(freq)]
        upper = res["planes"]["gnd_upper"]
        lower = res["planes"]["gnd_lower"]
        assert upper["x_index_range"] == [0, 17]
        assert lower["x_index_range"] == [13, 30]

        kx_up = _plane_kx(upper)
        kx_lo = _plane_kx(lower)
        assert kx_up.shape == (17, 20)
        assert kx_lo.shape == (17, 20)

        # Upper plane carries full -1 A for x = 6.5..13.5 mm (indices 6..13).
        up_cols = kx_up[6:14, :].sum(axis=1) * 1.0e-3
        assert np.all(np.abs(up_cols + 1.0) < 0.01)

        # Lower plane carries full -1 A for x = 16.5..23.5 mm (local indices 3..10 of x_index_range [13, 30]).
        lo_cols = kx_lo[3:11, :].sum(axis=1) * 1.0e-3
        assert np.all(np.abs(lo_cols + 1.0) < 0.01)

        # Ten stitching vias carry +1 A total from lower to upper plane, symmetrically across y = 10 mm.
        vias = np.array([complex(r, im) for r, im in res["stitching_via_currents_A"]])
        assert vias.shape == (10,)
        assert abs(vias.sum() - 1.0) < 0.01
        assert np.allclose(vias, vias[::-1], rtol=1e-3, atol=1e-4)
        # Central pair closest to track carries more current than the outer edge vias.
        assert abs(vias[4]) > 4.0 * abs(vias[0])
