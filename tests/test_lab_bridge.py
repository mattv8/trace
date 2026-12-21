import math
import shutil

import pytest

from tracecad.lab_bridge import solve_led


@pytest.mark.parametrize(
    ("times", "volts", "resistance"),
    [
        ([0, 1], [0], 1000),
        ([0, 0], [0, 3.3], 1000),
        ([0, math.nan], [0, 3.3], 1000),
        ([0, 1], [0, math.inf], 1000),
        ([0, 1], [0, 3.3], 0),
        ([0, 1], [0, 3.3], math.nan),
        ([0, 1], [0, "3.3"], 1000),
        ([0, 1], [0, 3.3], True),
    ],
)
def test_invalid_inputs_are_rejected(times, volts, resistance):
    with pytest.raises(ValueError):
        solve_led(times, volts, resistance)


def test_missing_solver_returns_none(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert solve_led([0, 1], [0, 3.3], 220) is None


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
def test_pulse_current_on_original_nonuniform_grid():
    current = solve_led([0, 0.1, 0.101, 1, 1.001, 2], [0, 0, 3.3, 3.3, 0, 0], 220)
    assert current is not None
    assert len(current) == 6
    assert abs(current[0]) < 0.01
    assert 8 < current[2] < 12
    assert 8 < current[3] < 12
    assert abs(current[-1]) < 0.01


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
def test_low_voltage_does_not_light_led():
    current = solve_led([0, 1], [0.2, 0.2], 220)
    assert current is not None
    assert max(abs(value) for value in current) < 0.01
