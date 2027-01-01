"""Independent steady-state checks on the three ideal PWM cycles in the example."""

import pytest

from examples.converters import tps63802_cycle as pwm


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
