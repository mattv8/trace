"""Separate analytical TPS63802 cycle and steady-state estimate.

The phase waveform uses a first-order CCM approximation: L / R is much
longer than a switching period. Negative valley current identifies DCM,
where the reported waveform is an extrapolation rather than a DCM solution.
This is not independent hardware or silicon characterization. Intermediate
switching frequencies interpolate TI's three no-load typical points.
Defaults combine TI SLVSEU9D typicals with explicit modeling assumptions;
see ConverterParams for their provenance.
"""

import math
from dataclasses import dataclass, fields
from typing import Literal, NamedTuple

_BISECT_STEPS = 60
_LIMIT_TOL = 1e-12
_DROPOUT_TOL = 1e-9
_PROBE_DELTA_V = 1e-4
_GRID_STEPS = 210


@dataclass(frozen=True)
class ConverterParams:
    """Typical inductance (§8.3), switch resistances and currents (§8.5).

    Capacitance, DCR, ESR, crossover band and
    common-phase share are explicit circuit or modeling assumptions.
    """
    inductance_h: float = 0.47e-6
    capacitance_f: float = 22e-6
    r_buck_hs_ohm: float = 0.047
    r_buck_ls_ohm: float = 0.030
    r_boost_hs_ohm: float = 0.043
    r_boost_ls_ohm: float = 0.018
    dcr_ohm: float = 0.0
    esr_ohm: float = 0.0
    quiescent_a: float = 11e-6
    boost_peak_a: float = 5.0
    buck_peak_a: float = 3.8
    crossover_band_v: float = 0.2
    common_phase_share: float = 0.8

    def __post_init__(self):
        for field in fields(self):
            _finite(field.name, getattr(self, field.name))
        for name in ("inductance_h", "capacitance_f", "boost_peak_a", "buck_peak_a"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        for name in ("r_buck_hs_ohm", "r_buck_ls_ohm", "r_boost_hs_ohm", "r_boost_ls_ohm",
                     "dcr_ohm", "esr_ohm", "quiescent_a"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be nonnegative")
        if not 0 < self.crossover_band_v <= 1:
            raise ValueError("crossover_band_v must be in (0, 1]")
        if not 0 < self.common_phase_share < 1:
            raise ValueError("common_phase_share must be in (0, 1)")


class OperatingPoint(NamedTuple):
    vin_v: float
    vout_target_v: float
    vout_actual_v: float
    load_a: float
    mode: Literal["boost", "buck-boost", "buck"]
    d1: float
    d2: float
    inductor_avg_a: float
    input_a: float
    conduction_loss_w: float
    efficiency: float
    current_limited: bool
    in_dropout: bool
    shortfall_v: float


class CyclePoint(NamedTuple):
    vin_v: float
    vout_v: float
    load_a: float
    mode: Literal["boost", "buck-boost", "buck"]
    frequency_hz: float
    input_a: float
    inductor_avg_a: float
    peak_a: float
    valley_a: float
    inductor_ripple_a: float
    capacitive_ripple_v: float
    esr_ripple_v: float
    total_ripple_v: float
    efficiency: float
    continuous_conduction: bool
    exceeds_peak_limit: bool


class DropoutBoundary(NamedTuple):
    vout_target_v: float
    load_a: float
    max_drop_v: float
    min_vin_v: float
    limiting_factor: Literal["resistance", "current_limit", "uvlo"]
    inductor_avg_a: float
    peak_a: float
    vout_at_boundary: float


def _finite(name, value):
    try:
        valid = not isinstance(value, bool) and math.isfinite(value)
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError(f"{name} must be finite")


def _validate(vin, vout, load_a):
    for name, value in (("vin", vin), ("vout", vout), ("load_a", load_a)):
        _finite(name, value)
    if not 1.3 <= vin <= 5.5 or not 1.8 <= vout <= 5.2 or load_a < 0:
        raise ValueError("operating point outside supported range")


def switching_frequency_hz(vin: float, vout: float) -> float:
    """Linearly interpolate intermediate values between TI's three no-load typical points."""
    _validate(vin, vout, 0)
    ratio = vin / vout
    boost, buck = 3.0 / 3.45, 4.4 / 3.45
    if ratio <= boost:
        return 2.1e6
    if ratio < 1:
        return 2.1e6 + (1.4e6 - 2.1e6) * (ratio - boost) / (1 - boost)
    if ratio < buck:
        return 1.4e6 + (1.6e6 - 1.4e6) * (ratio - 1) / (buck - 1)
    return 1.6e6


def bridge_resistance(d1: float, d2: float, params: ConverterParams) -> float:
    return (d1 * params.r_buck_hs_ohm + (1 - d1) * params.r_buck_ls_ohm
            + d2 * params.r_boost_hs_ohm + (1 - d2) * params.r_boost_ls_ohm + params.dcr_ohm)


def _blend_and_limit(vin, vout, params):
    half = params.crossover_band_v / 2
    blend = min(1.0, max(0.0, (vin - vout + half) / params.crossover_band_v))
    limit = params.boost_peak_a - (params.boost_peak_a - params.buck_peak_a) * blend
    return blend, limit


def operating_point(vin, vout, load_a, params=ConverterParams()) -> OperatingPoint:
    _validate(vin, vout, load_a)
    blend, limit = _blend_and_limit(vin, vout, params)
    half = params.crossover_band_v / 2
    mode = "boost" if vin - vout <= -half else "buck" if vin - vout >= half else "buck-boost"
    floor = 0.5 * (1 - params.common_phase_share) * 4 * blend * (1 - blend)
    ceiling = 1 - floor
    bhs, bls = params.r_buck_hs_ohm, params.r_buck_ls_ohm
    ohs, ols, dcr = params.r_boost_hs_ohm, params.r_boost_ls_ohm, params.dcr_ohm
    d2 = ceiling
    current = load_a / d2
    denominator = vin - (bhs - bls) * current
    d1 = (d2 * vout + (d2 * ohs + (1 - d2) * ols + bls + dcr) * current) / denominator if denominator > 0 else None
    valid = d1 is not None and 0 <= d1 <= ceiling
    if not valid:
        d1 = ceiling
        b = d1 * vin - (ohs - ols) * load_a
        c = (d1 * bhs + (1 - d1) * bls + ols + dcr) * load_a
        disc = b * b - 4 * vout * c
        d2 = (b + math.sqrt(disc)) / (2 * vout) if disc >= 0 else None
        valid = d2 is not None and 0 < d2 <= ceiling
        if valid:
            current = load_a / d2
    if valid and current <= limit:
        actual, limited, dropout = vout, False, False
    elif load_a > limit:
        d1, d2, current, actual, limited, dropout = 1.0, 1.0, limit, 0.0, True, True
    elif load_a > 0:
        resistance = bhs + ols + dcr
        optimum = (vin - (ohs - ols) * load_a) / (2 * resistance * load_a) if resistance else 1.0
        inverse = min(limit / load_a, max(1.0, optimum))
        d1, d2 = 1.0, 1.0 / inverse
        current = load_a / d2
        actual = max(0.0, min(vout, (vin - bridge_resistance(d1, d2, params) * current) / d2))
        limited, dropout = current >= limit - _LIMIT_TOL, actual < vout - _DROPOUT_TOL
    else:
        raise ValueError("no feasible operating point")
    input_a = d1 * current + params.quiescent_a
    loss = bridge_resistance(d1, d2, params) * current**2
    power_in = vin * input_a
    efficiency = actual * d2 * current / power_in if power_in > 0 else 0.0
    return OperatingPoint(vin, vout, actual, load_a, mode, d1, d2, current, input_a,
                          loss, efficiency, limited, dropout, max(0.0, vout - actual))


def switching_cycle(vin, vout, load_a, params=ConverterParams(), *, frequency_hz=None) -> CyclePoint:
    """Balance delivered charge using slopes from the averaged operating point.

    A zero-output overload clamp is a saturated ceiling, not a periodic
    switching equilibrium. Efficiency is the averaged operating-point value;
    cycle currents are integrated from the approximated waveform.
    """
    op = operating_point(vin, vout, load_a, params)
    frequency = switching_frequency_hz(vin, vout) if frequency_hz is None else frequency_hz
    _finite("frequency_hz", frequency)
    if frequency <= 0:
        raise ValueError("frequency_hz must be positive")
    bhs, bls = params.r_buck_hs_ohm, params.r_buck_ls_ohm
    ohs, ols, dcr = params.r_boost_hs_ohm, params.r_boost_ls_ohm, params.dcr_ohm
    current = op.inductor_avg_a
    charge, discharge = 1 - op.d2, 1 - op.d1
    phases = (
        (charge / frequency, (vin - (bhs + ols + dcr) * current) / params.inductance_h, False),
        (discharge / frequency, (-op.vout_actual_v - (bls + ohs + dcr) * current) / params.inductance_h, True),
        (max(0.0, 1 - charge - discharge) / frequency,
         (vin - op.vout_actual_v - (bhs + ohs + dcr) * current) / params.inductance_h, True),
    )
    relative = area = delivered_zero = connected_time = 0.0
    for duration, slope, connected in phases:
        phase_area = duration * (relative + slope * duration / 2)
        area += phase_area
        if connected:
            delivered_zero += phase_area
            connected_time += duration
        relative += slope * duration
    effective_load = op.d2 * op.inductor_avg_a
    current = (effective_load / frequency - delivered_zero) / connected_time if connected_time else 0.0
    average = current + area * frequency
    currents = [current]
    charges = [0.0]
    capacitor_currents = []
    voltages = []
    charge_c = input_charge = 0.0
    for index, (duration, slope, connected) in enumerate(phases):
        if duration <= 0:
            continue
        if index != 1:
            input_charge += duration * (current + slope * duration / 2)
        cap_current = current - effective_load if connected else -effective_load
        cap_slope = slope if connected else 0.0
        times = [0.0, duration]
        if cap_slope:
            for crossing in (-cap_current / cap_slope,
                             -(cap_current + params.esr_ohm * params.capacitance_f * cap_slope) / cap_slope):
                if 0 < crossing < duration:
                    times.append(crossing)
        for t in times:
            phase_charge = charge_c + cap_current * t + cap_slope * t * t / 2
            phase_current = cap_current + cap_slope * t
            charges.append(phase_charge)
            capacitor_currents.append(phase_current)
            voltages.append(phase_charge / params.capacitance_f + params.esr_ohm * phase_current)
        charge_c += cap_current * duration + cap_slope * duration**2 / 2
        current += slope * duration
        currents.append(current)
    peak, valley = max(currents), min(currents)
    _, limit = _blend_and_limit(vin, vout, params)
    return CyclePoint(vin, op.vout_actual_v, load_a, op.mode, frequency,
                      input_charge * frequency + params.quiescent_a,
                      average, peak, valley, peak - valley,
                      (max(charges) - min(charges)) / params.capacitance_f,
                      params.esr_ohm * (max(capacitor_currents) - min(capacitor_currents)),
                      max(voltages) - min(voltages), op.efficiency, valley >= 0, peak > limit)


def dropout_boundary(vout, load_a, *, max_drop_v=0.05, params=ConverterParams()) -> DropoutBoundary:
    """Locate the first feasible grid interval, then bisect its lower edge.

    Feasible windows narrower than the 20 mV grid spacing may be missed.
    """
    _finite("max_drop_v", max_drop_v)
    if max_drop_v < 0:
        raise ValueError("max_drop_v must be nonnegative")

    def holds(vin):
        op = operating_point(vin, vout, load_a, params)
        cyc = switching_cycle(vin, vout, load_a, params)
        return op.shortfall_v <= max_drop_v and not cyc.exceeds_peak_limit

    if holds(1.3):
        boundary, factor = 1.3, "uvlo"
    else:
        low = 1.3
        for step in range(1, _GRID_STEPS + 1):
            high = 1.3 + 4.2 * step / _GRID_STEPS
            if holds(high):
                break
            low = high
        else:
            raise ValueError("load exceeds TPS63802 capability across 1.3–5.5 V")
        for _ in range(_BISECT_STEPS):
            middle = (low + high) / 2
            if holds(middle):
                high = middle
            else:
                low = middle
        boundary = high
        probe = max(1.3, boundary - _PROBE_DELTA_V)
        factor = ("current_limit" if switching_cycle(probe, vout, load_a, params).exceeds_peak_limit
                  or operating_point(probe, vout, load_a, params).current_limited else "resistance")
    op = operating_point(boundary, vout, load_a, params)
    cyc = switching_cycle(boundary, vout, load_a, params)
    return DropoutBoundary(vout, load_a, max_drop_v, boundary, factor,
                           op.inductor_avg_a, cyc.peak_a, op.vout_actual_v)


def sweep_vin(vins, *, vout=3.45, load_a=1.0, params=ConverterParams()) -> list[CyclePoint]:
    return [switching_cycle(vin, vout, load_a, params) for vin in vins]
