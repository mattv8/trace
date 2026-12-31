"""The averaged step-down model against the switching form, loss formulas and unrelated random converters."""

import random
import shutil
from dataclasses import replace

import numpy as np
import pytest
from converter_designs import (
    FAST,
    GENERIC,
    HIGH_VOLTAGE,
    REGULATOR,
    Converter,
    current,
    load_step,
    mean,
    pulses,
    random_converter,
    resistive,
    solve,
    switching,
    transient,
)
from converter_reference import ripple_current

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
ALL = pytest.mark.parametrize("converter", [GENERIC, HIGH_VOLTAGE, FAST, REGULATOR],
                              ids=["12-1.8V-500kHz", "48-12V-200kHz", "5-1V-1.5MHz", "24-5V-LMR36510A"])
SEEDS = range(12)


def interpolated_mean(wave, name, start, end):
    time, values = wave["x"], wave[name]
    assert time[0] <= start < end <= time[-1]
    inside = (time > start) & (time < end)
    points = np.concatenate(([start], time[inside], [end]))
    return np.trapezoid(np.interp(points, time, values), points) / (end - start)


def test_interpolated_mean_includes_window_endpoints():
    wave = {"x": np.array([0.0, 1.0, 2.0]), "v": np.array([0.0, 2.0, 0.0])}
    assert interpolated_mean(wave, "v", 0.5, 1.5) == pytest.approx(1.5, abs=0)


def operating_point(converter: Converter, load: dict) -> dict[str, float]:
    return {name: values[0] for name, values in solve(converter, {"analysis": "op", "loads": [load]}).items()}


@ALL
@pytest.mark.parametrize("share", [0.02, 0.3, 1.0])
def test_operating_point_is_the_average_of_the_switching_form(converter, share):
    load = share * converter.rated_a
    period, settle, cycles = converter.period, 300 if share > 0.1 else 1000, 40 if share > 0.1 else 400
    point = operating_point(converter, current(load))
    wave = transient(switching(converter, load), (settle + cycles) * period, step=period / 50, loads=[current(load)],
                     record_from=settle * period, initial_v={"RAIL": converter.output_v})
    # From pulse to pulse. A window of any other length holds one pulse more or less, which is 0.5% of the input current.
    begins = pulses(wave, converter.vin / 2)[:, 0]
    window = begins[0], begins[-1]
    # While pulses are skipped the regulator holds the valley, so half of that ripple is missing here.
    skipping = share < 0.1
    assert point["output"] == pytest.approx(interpolated_mean(wave, "output", *window), rel=2e-3 if skipping else 2e-5)
    # The input current of the switching form itself moves by 0.3% with the step size.
    assert point["input"] == pytest.approx(interpolated_mean(wave, "input", *window), rel=0.01 if skipping else 5e-3)


@pytest.mark.parametrize("share", [0.1, 0.5, 1.0])
@pytest.mark.parametrize("converter", [replace(GENERIC, vin=4.2, top_ohm=60e3), replace(REGULATOR, vin=4.9)],
                         ids=["generic", "LMR36510A"])
def test_operating_point_in_dropout_is_the_average_of_the_switching_form(converter, share):
    """The pulses stretch to the maximum on-time, so the losses follow the load current and the lower frequency."""
    load, period = share * converter.rated_a, converter.period
    point = operating_point(converter, current(load))
    wave = transient(switching(converter, load), 1560 * period, step=period / 50, loads=[current(load)],
                     record_from=1500 * period, initial_v={"RAIL": point["output"]})
    window = wave["x"][0], wave["x"][-1]
    assert point["output"] < 0.98 * converter.output_v
    assert point["output"] == pytest.approx(mean(wave, "output", *window), rel=5e-4)
    assert point["input"] == pytest.approx(mean(wave, "input", *window), rel=5e-3)


@ALL
def test_input_power_is_the_output_power_and_the_physical_losses(converter):
    load = converter.rated_a
    point = operating_point(converter, current(load))
    vin, output, frequency = converter.vin, point["output"], 1 / converter.period
    high, low = converter.value("high_resistance"), converter.value("low_resistance")
    duty = (output + load * (low + converter.winding_ohm)) / vin
    ripple = ripple_current(vin, output, converter.inductance, frequency)
    conduction = (load**2 + ripple**2 / 12) * (duty * high + (1 - duty) * low) + load**2 * converter.winding_ohm
    # The body diode conducts in both dead times and until the high side has taken over the current.
    conducting = 2 * converter.value("dead_time") + converter.value("overlap_time")
    freewheeling = conducting * frequency * converter.value("diode_voltage") * load
    edges = frequency * vin * (converter.value("switch_capacitance") * vin + converter.value("gate_charge")
                               + converter.value("overlap_time") * load)
    losses = conduction + freewheeling + edges + converter.value("quiescent") * vin
    assert vin * point["input"] - output * load == pytest.approx(losses, rel=0.03)


@pytest.mark.parametrize("converter", [GENERIC, REGULATOR], ids=["12-1.8V", "24-5V"])
@pytest.mark.parametrize("scenario", ["load", "light-load", "line", "startup"])
def test_transients_follow_the_switching_form(converter, scenario):
    period, rated = converter.period, converter.rated_a
    duration, charged = 580 * period, {"initial_v": {"RAIL": converter.output_v}}
    middle, late = 170 * period, 380 * period
    start_a, bench, limit = 0.5 * rated, {}, 0.1
    if scenario in ("load", "light-load"):
        start_a = (0.5 if scenario == "load" else 0.05) * rated
        bench = {"loads": [load_step(converter, start_a, rated, middle, late)]}
        limit = 0.1 if scenario == "load" else 0.25
    elif scenario == "line":
        line = converter.supply(kind="pwl", points=[[0, converter.vin], [middle, converter.vin], [
            middle + 5 * period, 0.6 * converter.vin], [late, 0.6 * converter.vin], [late + 5 * period, converter.vin]])
        bench, limit = {"loads": [current(start_a)], "sources": [line]}, 0.35
    else:
        converter = replace(converter, parameters={**converter.parameters, "soft_start": 260 * period})
        ramp = converter.supply(kind="pwl", points=[[0, 0], [period, converter.vin], [duration, converter.vin]])
        bench = {"loads": [resistive(converter.output_v / start_a)], "sources": [ramp]}
        start_a, charged, limit = 0.0, {}, 0.05

    fine = transient(switching(converter, start_a), duration, step=period / 40, **charged, **bench)
    averaged = transient(converter, duration, step=period, **bench)
    # Compare averages over one period, sampled each period.
    grid = np.arange(20, 570) * period
    charge = np.concatenate([[0], np.cumsum(np.diff(fine["x"]) * (fine["output"][1:] + fine["output"][:-1]) / 2)])
    smooth = np.diff(np.interp(np.append(grid, grid[-1] + period), fine["x"], charge)) / period
    model = np.interp(grid + period / 2, averaged["x"], averaged["output"])
    reference = converter.output_v if scenario == "startup" else np.ptp(smooth)
    assert np.sqrt(np.mean((model - smooth)**2)) < limit * reference
    if scenario != "line":
        assert np.ptp(model) == pytest.approx(np.ptp(smooth), rel=0.06)


def test_dropout_entry_and_recovery():
    converter = REGULATOR
    period = converter.period
    line = converter.supply(kind="pwl", points=[[0, 12], [0.2e-3, 12], [0.4e-3, 4.6], [1.2e-3, 4.6], [1.4e-3, 12], [2e-3, 12]])
    bench = {"loads": [current(0.5)], "sources": [line]}
    held = (0.9e-3, 1.2e-3)
    fine = transient(switching(converter, 0.5), 2e-3, step=period / 40, record_from=held[0],
                     initial_v={"RAIL": converter.output_v}, **bench)
    averaged = transient(converter, 2e-3, step=period, **bench)
    assert mean(averaged, "output", *held) == pytest.approx(mean(fine, "output", *held), rel=2e-3)
    assert mean(averaged, "output", *held) < 4.6
    assert averaged["output"].max() == pytest.approx(fine["output"].max(), rel=0.02)
    assert averaged["output"][-1] == pytest.approx(converter.output_v, rel=5e-3)


@pytest.mark.parametrize("seed", SEEDS)
def test_unrelated_converters_survive_supply_ramp_brownout_and_removal(seed):
    """A board-level run with coarse steps: no stall, and no current fed back while the supply is the higher side."""
    source = random.Random(1000 + seed)
    converter = random_converter(source)
    vin, output, rated = converter.vin, converter.output_v, converter.rated_a
    low = max(source.uniform(0.7, 1.05) * output, 3.0)
    supply = converter.supply(kind="pwl", resistance_ohm=0.02 * output / rated, points=[
        [0, 0], [source.choice([1e-5, 1e-3, 1e-2]), vin], [0.03, vin], [0.0305, low], [0.035, low], [0.03505, vin],
        [0.043, vin], [0.044, 0], [0.05, 0]])
    demand = {"net": "RAIL", "id": "load", "current": {
        "kind": "pwl", "value": 0.1 * rated, "knee_v": 0.3,
        "points": [[0, 0.1 * rated], [0.02, 0.1 * rated], [0.020001, 0.9 * rated], [0.026, 0.9 * rated],
                   [0.026001, 0.1 * rated]]}}
    storage = {"net": "FEED", "capacitance_f": 5e-6 * rated}
    wave = transient(converter, 0.05, step=50e-6, loads=[demand, storage], sources=[supply])
    time = wave["x"]
    assert time[-1] == pytest.approx(0.05)
    for settled in (0.018, 0.0255, 0.0425):
        assert np.interp(settled, time, wave["output"]) == pytest.approx(output, rel=0.015)
    powered = ((time > 0.0055) & (time < 0.030)) | ((time > 0.03506) & (time < 0.043))
    assert wave["input"][powered].min() > -0.02 * rated
