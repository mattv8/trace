import math

import pytest


def test_crossings_return_sample_bounds_with_time_uncertainty():
    from tracecad.sim.measurements.metrics import crossing

    assert crossing((0, 1, 2), (0, 2, 3), 1, "rising", signal_uncertainty=0.1, time_uncertainty_s=0.2) == (
        -0.2, 1.2
    )
    assert crossing((0, 1, 2), (3, 2, 0), 1, "falling", signal_uncertainty=0.1) == (1, 2)


@pytest.mark.parametrize("values", [(0, 0, 0), (0, 2, 0), (0, 1, 2), (0, 0.95, 2), (2, 2, 0)])
def test_crossing_refuses_missing_multiple_or_uncertain_events(values):
    from tracecad.sim.measurements.metrics import crossing

    with pytest.raises(ValueError):
        crossing((0, 1, 2), values, 1, "rising", signal_uncertainty=0.1)


@pytest.mark.parametrize(
    "times,values,threshold,direction,signal_uncertainty,time_uncertainty",
    [
        ((0,), (0,), 1, "rising", 0, 0),
        ((0, 0), (0, 2), 1, "rising", 0, 0),
        ((0, 1), (0,), 1, "rising", 0, 0),
        ((0, 1), (0, math.nan), 1, "rising", 0, 0),
        ((0, 1), (0, 2), math.inf, "rising", 0, 0),
        ((0, 1), (0, 2), 1, "sideways", 0, 0),
        ((0, 1), (0, 2), 1, "rising", -1, 0),
        ((0, 1), (0, 2), 1, "rising", 0, -1),
    ],
)
def test_crossing_rejects_invalid_inputs(times, values, threshold, direction, signal_uncertainty, time_uncertainty):
    from tracecad.sim.measurements.metrics import crossing

    with pytest.raises(ValueError):
        crossing(times, values, threshold, direction, signal_uncertainty=signal_uncertainty,
                 time_uncertainty_s=time_uncertainty)


def test_dc_resistance_uses_signed_voltage_and_current():
    from tracecad.sim.measurements.metrics import dc_resistance

    assert dc_resistance(-2, -0.5) == 4


@pytest.mark.parametrize("voltage,current", [(1, 0), (math.inf, 1), (1, math.nan), (True, 1), (1e308, 1e-308)])
def test_dc_resistance_rejects_invalid_or_zero_current(voltage, current):
    from tracecad.sim.measurements.metrics import dc_resistance

    with pytest.raises(ValueError):
        dc_resistance(voltage, current)


def test_inductance_uses_mean_current_and_declared_ramp_duration():
    from tracecad.sim.measurements.metrics import ramp_inductance

    assert ramp_inductance(5, 1, 3, 0, 2, 2) == pytest.approx(1, abs=0)
    assert ramp_inductance(5, 3, 1, 0, 2, 2) == pytest.approx(-1, abs=0)


@pytest.mark.parametrize(
    "voltage,start_current,end_current,start,end,resistance",
    [(1, 1, 1, 0, 1, 1), (1, 0, 1, 1, 1, 1), (1, 0, 1, 2, 1, 1),
     (math.inf, 0, 1, 0, 1, 1), (1, 0, 1, 0, 1, -1), (1, -1e308, 1e308, 0, 1, 1)],
)
def test_inductance_rejects_invalid_ramp(voltage, start_current, end_current, start, end, resistance):
    from tracecad.sim.measurements.metrics import ramp_inductance

    with pytest.raises(ValueError):
        ramp_inductance(voltage, start_current, end_current, start, end, resistance)
