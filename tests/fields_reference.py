"""Independent analytical reference formulas for 3D PCB field verification.

All quantities are in SI units: metres (m), amperes (A), ohms (ohm),
teslas (T), farads (F), and dimensionless relative permittivity.
Uses NumPy and the Python standard library only.
"""

from __future__ import annotations

import math
from typing import overload

import numpy as np
from numpy.typing import ArrayLike, NDArray

MU0: float = 4.0e-7 * math.pi
C0: float = 299_792_458.0
EPS0: float = 1.0 / (MU0 * C0 * C0)
ETA0: float = MU0 * C0

_COLLINEAR_TOL: float = 1.0e-30
_HJ_A_COEFF: float = 1.0 / 49.0
_HJ_A_SCALE_NUM: float = 52.2
_HJ_A_OFFSET_DEN: float = 0.432
_HJ_A_LOG2_COEFF: float = 1.0 / 18.7
_HJ_A_LOG2_SCALE: float = 18.1
_HJ_B_SCALE: float = 0.564
_HJ_B_EXP: float = 0.053
_HJ_F_SCALE: float = 30.666
_HJ_F_EXP: float = 0.7528
_HJ_THICKNESS_K: float = 6.517


def _require_positive(value: float, name: str) -> None:
    if value <= 0.0:
        raise ValueError(f"{name} must be positive, got {value}")


def _require_non_negative(value: float, name: str) -> None:
    if value < 0.0:
        raise ValueError(f"{name} must be non-negative, got {value}")


@overload
def strip_over_plane(
    y: float, width: float, height: float, current: float
) -> float: ...


@overload
def strip_over_plane(
    y: NDArray[np.floating], width: float, height: float, current: float
) -> NDArray[np.float64]: ...


def strip_over_plane(
    y: float | ArrayLike, width: float, height: float, current: float
) -> float | NDArray[np.float64]:
    """Return sheet current density K(y) (A/m) in an infinite PEC plane under a uniform thin strip.

    The strip has width ``width`` centered at y = 0, lies at distance ``height``
    above the plane, and carries total current ``current``. Returns the return
    sheet current density in the return direction (positive for positive current,
    integrating over (-inf, +inf) to ``current``).

    Source: Method of images integrated across a uniform strip; Ott,
    *Electromagnetic Compatibility Engineering* (2009), ch. 11; Paul,
    *Introduction to Electromagnetic Compatibility* (2nd ed., 2006).
    """
    _require_positive(width, "width")
    _require_positive(height, "height")
    is_scalar = np.ndim(y) == 0
    y_arr = np.asarray(y, dtype=np.float64)
    angle = np.arctan2(
        width * height,
        height * height + y_arr * y_arr - 0.25 * width * width,
    )
    density = (current / (math.pi * width)) * angle
    if is_scalar:
        return float(density)
    return np.asarray(density, dtype=np.float64)


def filament_field(
    points: ArrayLike,
    start: ArrayLike,
    end: ArrayLike,
    current: float,
) -> NDArray[np.float64]:
    """Magnetic flux density B (T) of a straight filament segment by Biot-Savart.

    ``points`` has shape ``(..., 3)``; ``start`` and ``end`` have shape ``(3,)``.
    Points directly on the segment evaluate to zero vector.

    Source: Biot-Savart law for a finite straight segment in the compact
    vector form of Hanson & Hirshman, *Phys. Plasmas* 9(10), 4410-4412 (2002).
    """
    pts = np.asarray(points, dtype=np.float64)
    if pts.ndim == 0 or pts.shape[-1] != 3:
        raise ValueError(f"points must have trailing dimension 3, got shape {pts.shape}")
    r1 = np.asarray(start, dtype=np.float64)
    r2 = np.asarray(end, dtype=np.float64)
    if r1.shape != (3,) or r2.shape != (3,):
        raise ValueError("start and end must be 3-vectors")

    vec_a = pts - r1
    vec_b = pts - r2
    len_a = np.linalg.norm(vec_a, axis=-1)
    len_b = np.linalg.norm(vec_b, axis=-1)
    ab = len_a * len_b
    dot = np.sum(vec_a * vec_b, axis=-1)
    cross = np.cross(vec_a, vec_b)
    cross_sq = np.sum(cross * cross, axis=-1)

    # Avoid catastrophic cancellation when a and b are nearly anti-parallel.
    safe_diff = np.where(ab - dot > 0.0, ab - dot, 1.0)
    ab_plus_dot = np.where(dot >= 0.0, ab + dot, cross_sq / safe_diff)
    denom = ab * ab_plus_dot
    safe_denom = np.where(denom > _COLLINEAR_TOL, denom, 1.0)
    prefactor = np.where(
        denom > _COLLINEAR_TOL,
        (MU0 * current / (4.0 * math.pi)) * (len_a + len_b) / safe_denom,
        0.0,
    )
    return np.asarray(prefactor[..., None] * cross, dtype=np.float64)


def strip_field(
    points: ArrayLike,
    start: ArrayLike,
    end: ArrayLike,
    width: float,
    current: float,
    filaments: int = 32,
) -> NDArray[np.float64]:
    """Magnetic flux density B (T) of a straight flat horizontal strip by Biot-Savart.

    The strip runs from ``start`` to ``end`` with uniform transverse width ``width``
    lying horizontally (perpendicular to both the strip axis and +z), discretized
    into ``filaments`` equal-current midpoint filaments.

    Source: Superposition of finite straight Biot-Savart filaments (Hanson &
    Hirshman, *Phys. Plasmas* 9(10), 4410-4412, 2002) via midpoint quadrature.
    """
    _require_non_negative(width, "width")
    if filaments < 1:
        raise ValueError(f"filaments must be >= 1, got {filaments}")
    r1 = np.asarray(start, dtype=np.float64)
    r2 = np.asarray(end, dtype=np.float64)
    if r1.shape != (3,) or r2.shape != (3,):
        raise ValueError("start and end must be 3-vectors")
    if width == 0.0 or filaments == 1:
        return filament_field(points, r1, r2, current)

    delta = r2 - r1
    horiz_len = math.hypot(float(delta[0]), float(delta[1]))
    if horiz_len == 0.0:
        raise ValueError("strip must have nonzero horizontal projection to define width")
    transverse = np.array([-delta[1] / horiz_len, delta[0] / horiz_len, 0.0], dtype=np.float64)

    offsets = ((np.arange(filaments, dtype=np.float64) + 0.5) / filaments - 0.5) * width
    fil_current = current / filaments
    pts = np.asarray(points, dtype=np.float64)
    total = np.zeros(pts.shape, dtype=np.float64)
    for offset in offsets:
        shift = offset * transverse
        total += filament_field(pts, r1 + shift, r2 + shift, fil_current)
    return total


@overload
def loop_axis_field(z: float, radius: float, current: float) -> float: ...


@overload
def loop_axis_field(
    z: NDArray[np.floating], radius: float, current: float
) -> NDArray[np.float64]: ...


def loop_axis_field(
    z: float | ArrayLike, radius: float, current: float
) -> float | NDArray[np.float64]:
    """On-axis magnetic flux density B_z(z) (T) of a circular current loop.

    Source: Biot-Savart law on the symmetry axis of a circular loop; Jackson,
    *Classical Electrodynamics* (3rd ed., 1999), sec. 5.5; Griffiths,
    *Introduction to Electrodynamics* (4th ed., 2013), ex. 5.6.
    """
    _require_positive(radius, "radius")
    is_scalar = np.ndim(z) == 0
    z_arr = np.asarray(z, dtype=np.float64)
    bz = (MU0 * current * radius * radius) / (2.0 * (radius * radius + z_arr * z_arr) ** 1.5)
    if is_scalar:
        return float(bz)
    return np.asarray(bz, dtype=np.float64)


def two_contacts(sheet_ohm: float, radius: float, distance: float) -> float:
    """Exact resistance (ohm) between two equal circular contacts on an infinite sheet.

    Formula: ``(sheet_ohm / pi) * acosh(distance / (2 * radius))``.

    Source: Bipolar conformal mapping / two-cylinder duality; Smythe,
    *Static and Dynamic Electricity* (3rd ed., 1968), sec. 4.13.
    """
    _require_positive(sheet_ohm, "sheet_ohm")
    _require_positive(radius, "radius")
    if distance < 2.0 * radius:
        raise ValueError(
            f"distance ({distance}) must be at least 2 * radius ({2.0 * radius})"
        )
    return (sheet_ohm / math.pi) * math.acosh(distance / (2.0 * radius))


def annulus(sheet_ohm: float, inner: float, outer: float) -> float:
    """Exact radial resistance (ohm) of a uniform annular conducting sheet.

    Formula: ``(sheet_ohm / (2 * pi)) * ln(outer / inner)``.

    Source: Radial integration of Ohm's law on a 2D sheet; Smythe,
    *Static and Dynamic Electricity* (3rd ed., 1968), sec. 4.11.
    """
    _require_positive(sheet_ohm, "sheet_ohm")
    _require_positive(inner, "inner")
    if outer <= inner:
        raise ValueError(f"outer ({outer}) must exceed inner ({inner})")
    return (sheet_ohm / (2.0 * math.pi)) * math.log(outer / inner)


def bar(sheet_ohm: float, length: float, width: float) -> float:
    """Exact resistance (ohm) of a uniform rectangular conducting bar.

    Formula: ``sheet_ohm * (length / width)``.

    Source: Definition of sheet resistance R_s = rho / t and Ohm's law.
    """
    _require_positive(sheet_ohm, "sheet_ohm")
    _require_positive(length, "length")
    _require_positive(width, "width")
    return sheet_ohm * (length / width)


def _hj_z01(u: float) -> float:
    """Air-filled zero-thickness microstrip impedance Z_01(u) (Hammerstad & Jensen 1980, eqs. 1-2)."""
    f_u = 6.0 + (2.0 * math.pi - 6.0) * math.exp(-((_HJ_F_SCALE / u) ** _HJ_F_EXP))
    return (ETA0 / (2.0 * math.pi)) * math.log(f_u / u + math.hypot(1.0, 2.0 / u))


def _hj_eps_eff_zero_thickness(u: float, permittivity: float) -> float:
    """Zero-thickness effective permittivity (Hammerstad & Jensen 1980, eqs. 3-5)."""
    u4 = u**4
    a_u = (
        1.0
        + _HJ_A_COEFF * math.log((u4 + (u / _HJ_A_SCALE_NUM) ** 2) / (u4 + _HJ_A_OFFSET_DEN))
        + _HJ_A_LOG2_COEFF * math.log(1.0 + (u / _HJ_A_LOG2_SCALE) ** 3)
    )
    b_er = _HJ_B_SCALE * (((permittivity - 0.9) / (permittivity + 3.0)) ** _HJ_B_EXP)
    return 0.5 * (permittivity + 1.0) + 0.5 * (permittivity - 1.0) * ((1.0 + 10.0 / u) ** (-a_u * b_er))


def microstrip(
    width: float,
    height: float,
    thickness: float,
    permittivity: float,
) -> tuple[float, float]:
    """Effective relative permittivity and characteristic impedance (ohm) of a microstrip.

    Returns ``(eps_eff, z0_ohm)`` for strip width ``width``, substrate height
    ``height``, strip thickness ``thickness``, and substrate relative permittivity
    ``permittivity``.

    Source: E. Hammerstad & O. Jensen, "Accurate Models for Microstrip
    Computer-Aided Design," IEEE MTT-S International Microwave Symposium Digest,
    May 1980, pp. 407-409, eqs. (1)-(9).
    """
    _require_positive(width, "width")
    _require_positive(height, "height")
    _require_non_negative(thickness, "thickness")
    if permittivity < 1.0:
        raise ValueError(f"permittivity must be >= 1.0, got {permittivity}")

    u = width / height
    if thickness > 0.0:
        t_norm = thickness / height
        coth_val = 1.0 / math.tanh(math.sqrt(_HJ_THICKNESS_K * u))
        delta_u1 = (t_norm / math.pi) * math.log(
            1.0 + (4.0 * math.e) / (t_norm * coth_val * coth_val)
        )
        delta_ur = 0.5 * (1.0 + 1.0 / math.cosh(math.sqrt(permittivity - 1.0))) * delta_u1
        u1 = u + delta_u1
        ur = u + delta_ur
    else:
        u1 = u
        ur = u

    z01_u1 = _hj_z01(u1)
    z01_ur = _hj_z01(ur)
    eps_eff_0 = _hj_eps_eff_zero_thickness(ur, permittivity)
    eps_eff = eps_eff_0 * (z01_u1 / z01_ur) ** 2
    z0_ohm = z01_ur / math.sqrt(eps_eff_0)
    return eps_eff, z0_ohm


def parallel_plates(area: float, gap: float, permittivity: float) -> float:
    """Parallel-plate capacitance (F) ignoring fringing.

    Formula: ``EPS0 * permittivity * area / gap``, where ``permittivity`` is
    the dimensionless relative permittivity of the dielectric.

    Source: Gauss's law for an infinite parallel-plate capacitor; Griffiths,
    *Introduction to Electrodynamics* (4th ed., 2013), sec. 2.5.
    """
    _require_positive(area, "area")
    _require_positive(gap, "gap")
    _require_positive(permittivity, "permittivity")
    return EPS0 * permittivity * area / gap
