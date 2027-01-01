"""Independent steady-state checks on the three ideal PWM cycles in the example."""

import pytest

from examples.converters import tps63802_cycle as pwm
from tracecad.sim.characterization import tps63802_reference as ref


def test_buck_ripple_follows_the_capacitor_charge_triangle():
    point = pwm.cycle(4.4)
    ripple = (4.4 - 3.45) * (3.45 / 4.4) / (1.6e6 * 0.47e-6)
    assert point.peak_a == pytest.approx(1 + ripple / 2)
    assert point.ripple_v == pytest.approx(ripple / (8 * 1.6e6 * 22e-6))


def test_boost_output_is_supplied_by_the_capacitor_while_charging():
    point = pwm.cycle(3.0)
    charge_time = (1 - 3 / 3.45) / 2.1e6
    assert point.peak_a == pytest.approx(3.45 / 3 + 3 * charge_time / (2 * 0.47e-6))
    assert point.ripple_v >= charge_time / 22e-6


@pytest.mark.parametrize("vin", [3.0, 3.45, 4.4])
def test_periodic_bridge_returns_to_the_same_state_and_conserves_power(vin):
    point = pwm.cycle(vin)
    assert point.input_a * vin == pytest.approx(3.45)
    assert point.peak_a > 1
    assert 0 < point.ripple_v < 0.02


def test_no_calculation_outside_the_example_operating_points():
    with pytest.raises(ValueError):
        pwm.cycle(1.8)


@pytest.mark.parametrize("vin", [3.0, 3.45, 4.4])
def test_reference_matches_ideal_example(vin):
    params = ref.ConverterParams(r_buck_hs_ohm=0, r_buck_ls_ohm=0, r_boost_hs_ohm=0,
                                 r_boost_ls_ohm=0, quiescent_a=0)
    actual = ref.switching_cycle(vin, pwm.VOUT, pwm.LOAD_A, params)
    expected = pwm.cycle(vin)
    assert actual.input_a == pytest.approx(expected.input_a, rel=1e-9, abs=0)
    assert actual.peak_a == pytest.approx(expected.peak_a, rel=1e-9, abs=0)
    assert actual.capacitive_ripple_v == pytest.approx(expected.ripple_v, rel=1e-9, abs=0)
    assert actual.total_ripple_v == pytest.approx(expected.ripple_v, rel=1e-9, abs=0)


@pytest.mark.parametrize("params", [ref.ConverterParams(), ref.ConverterParams(dcr_ohm=0.02, esr_ohm=0.01)])
def test_sweep_and_lossy_power_balance(params):
    points = ref.sweep_vin((3.0, 3.2, 3.45, 3.6, 3.8, 4.0, 4.4), params=params)
    assert [p.mode for p in points] == ["boost", "boost", "buck-boost", "buck", "buck", "buck", "buck"]
    for point in points:
        op = ref.operating_point(point.vin_v, pwm.VOUT, pwm.LOAD_A, params)
        assert not op.in_dropout
        assert op.d2 * op.inductor_avg_a == pytest.approx(pwm.LOAD_A, rel=1e-12, abs=0)
        assert op.vin_v * op.input_a == pytest.approx(
            op.vout_actual_v * pwm.LOAD_A + op.conduction_loss_w + op.vin_v * params.quiescent_a,
            rel=1e-12, abs=0,
        )
        assert point.continuous_conduction


def test_resistances_and_dcm():
    base = ref.switching_cycle(3, 3.45, 1)
    esr = ref.switching_cycle(3, 3.45, 1, ref.ConverterParams(esr_ohm=0.03))
    dcr = ref.operating_point(3, 3.45, 1, ref.ConverterParams(dcr_ohm=0.03))
    assert esr.esr_ripple_v > 0
    assert esr.esr_ripple_v == pytest.approx(0.03 * esr.peak_a, rel=1e-12, abs=0)
    assert esr.total_ripple_v > base.total_ripple_v
    assert dcr.efficiency < base.efficiency
    assert ref.switching_cycle(4.4, 3.45, 0.01).continuous_conduction is False


@pytest.mark.parametrize("d1,d2", [(1, 1), (1, 0.7), (0.7, 1), (0.9, 0.8)])
def test_phase_weighted_resistance_matches_bridge(d1, d2):
    params = ref.ConverterParams(dcr_ohm=0.02)
    charge, discharge = 1 - d2, 1 - d1
    common = 1 - charge - discharge
    weighted = (
        charge * (params.r_buck_hs_ohm + params.r_boost_ls_ohm + params.dcr_ohm)
        + discharge * (params.r_buck_ls_ohm + params.r_boost_hs_ohm + params.dcr_ohm)
        + common * (params.r_buck_hs_ohm + params.r_boost_hs_ohm + params.dcr_ohm)
    )
    assert ref.bridge_resistance(d1, d2, params) == pytest.approx(weighted, rel=1e-12, abs=0)


def test_dropout_boundary_monotonicity():
    base = ref.dropout_boundary(3.45, 1)
    assert ref.dropout_boundary(3.45, 1.5).min_vin_v > base.min_vin_v
    for params in (ref.ConverterParams(dcr_ohm=0.05),
                   ref.ConverterParams(r_buck_hs_ohm=0.094, r_buck_ls_ohm=0.06,
                                       r_boost_hs_ohm=0.086, r_boost_ls_ohm=0.036),
                   ref.ConverterParams(boost_peak_a=4)):
        assert ref.dropout_boundary(3.45, 1, params=params).min_vin_v >= base.min_vin_v


@pytest.mark.parametrize("kwargs", [
    {"inductance_h": 0}, {"capacitance_f": float("nan")},
    {"r_buck_hs_ohm": -1}, {"r_buck_ls_ohm": -1}, {"r_boost_hs_ohm": -1}, {"r_boost_ls_ohm": -1},
    {"quiescent_a": -1}, {"boost_peak_a": 0}, {"buck_peak_a": 0},
    {"crossover_band_v": 0}, {"common_phase_share": 1}, {"inductance_h": True},
    {"quiescent_a": float("inf")}, {"dcr_ohm": -1}, {"esr_ohm": -1},
    {"crossover_band_v": 1.1}, {"common_phase_share": 0},
])
def test_invalid_params(kwargs):
    with pytest.raises(ValueError):
        ref.ConverterParams(**kwargs)


@pytest.mark.parametrize("vin,vout,load", [(1.2, 3.45, 1), (3, 5.3, 1), (3, 3.45, -1), (float("nan"), 3, 1),
                                           (True, 3.45, 1), (3, True, 1), (3, 3.45, True)])
def test_invalid_operating_point(vin, vout, load):
    with pytest.raises(ValueError):
        ref.operating_point(vin, vout, load)


@pytest.mark.parametrize("vin,frequency", [
    (3.0, 2.1e6), (3.2, 1.788888888888889e6), (3.45, 1.4e6),
    (3.8, 1.473684210526316e6), (4.4, 1.6e6),
])
def test_switching_frequency(vin, frequency):
    assert ref.switching_frequency_hz(vin, pwm.VOUT) == pytest.approx(frequency, rel=1e-12, abs=0)


@pytest.mark.parametrize("load,params,factor", [
    (1, ref.ConverterParams(), "uvlo"),
    (1.5, ref.ConverterParams(), "current_limit"),
    (1, ref.ConverterParams(r_buck_hs_ohm=0.15, r_buck_ls_ohm=0.15,
                            r_boost_hs_ohm=0.15, r_boost_ls_ohm=0.15), "resistance"),
])
def test_boundary_limiting_factors(load, params, factor):
    assert ref.dropout_boundary(pwm.VOUT, load, params=params).limiting_factor == factor


@pytest.mark.parametrize("load", [3.0, 3.1])
def test_heavy_load_boundary_with_infeasible_high_voltage(load):
    if load == 3.1:
        assert ref.switching_cycle(5.5, pwm.VOUT, load).exceeds_peak_limit
    boundary = ref.dropout_boundary(pwm.VOUT, load)
    assert 1.3 < boundary.min_vin_v < 5.5
    assert not ref.switching_cycle(boundary.min_vin_v, pwm.VOUT, load).exceeds_peak_limit
    assert ref.switching_cycle(boundary.min_vin_v - 1e-4, pwm.VOUT, load).exceeds_peak_limit


def test_boundary_rejects_load_without_feasible_grid_point():
    with pytest.raises(ValueError, match="load exceeds TPS63802 capability"):
        ref.dropout_boundary(pwm.VOUT, 10)


@pytest.mark.parametrize("vin", [3.35, 3.45, 3.55])
def test_duties_are_continuous_across_crossover(vin):
    left = ref.operating_point(vin - 1e-7, pwm.VOUT, pwm.LOAD_A)
    right = ref.operating_point(vin + 1e-7, pwm.VOUT, pwm.LOAD_A)
    assert left.d1 == pytest.approx(right.d1, abs=1e-5)
    assert left.d2 == pytest.approx(right.d2, abs=1e-5)


def test_boolean_frequency_and_drop_are_rejected():
    with pytest.raises(ValueError):
        ref.switching_cycle(3, pwm.VOUT, 1, frequency_hz=True)
    with pytest.raises(ValueError):
        ref.dropout_boundary(pwm.VOUT, 1, max_drop_v=True)
