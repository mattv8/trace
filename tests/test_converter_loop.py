"""Loop response of step-down converters: small-signal model, injected sine and sampled-data theory."""

import random
import shutil
from dataclasses import replace

import numpy as np
import pytest
from converter_designs import (
    GENERIC,
    RECOVERING,
    REGULATOR,
    Converter,
    injected_loop,
    load_step,
    random_converter,
    reference_control,
    reference_plant,
    resistive,
    small_signal_loop,
    switching,
    transient,
)
from converter_reference import loop_gain, margins

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


def analytic_loop(converter: Converter, load_ohm: float, frequency: np.ndarray) -> np.ndarray:
    plant = reference_plant(converter, load_ohm)
    plant = replace(plant, winding_ohm=plant.winding_ohm + plant.low_ohm)
    return loop_gain(frequency, plant, reference_control(converter), converter.output_v)


@pytest.mark.parametrize("seed", range(12))
def test_loop_gain_of_unrelated_converters_matches_sampled_data_theory(seed):
    converter = random_converter(random.Random(seed))
    load, frequency = converter.output_v / (0.8 * converter.rated_a), 1 / converter.period
    measured = small_signal_loop(converter, resistive(load), start=frequency / 500, stop=0.49 * frequency, points=1500)
    sweep = np.array(measured.frequency_hz)
    expected = analytic_loop(converter, load, sweep)
    found, theory = measured.margins(), margins(sweep, expected)
    assert found.crossover_hz == pytest.approx(theory.crossover_hz, rel=0.02)
    assert found.phase_deg == pytest.approx(theory.phase_deg, abs=1.0)
    if found.gain_db is not None:
        assert found.gain_db == pytest.approx(theory.gain_db, abs=1.0)
    low = sweep < frequency / 10
    ratio = np.array(measured.gain)[low] / expected[low]
    assert np.abs(20 * np.log10(np.abs(ratio))).max() < 0.3
    assert np.abs(np.degrees(np.angle(ratio))).max() < 2


# In discontinuous conduction the injected measurement itself scatters by 3% with the solver settings.
@pytest.mark.parametrize(("converter", "share", "tolerance"), [(GENERIC, 0.8, 0.03), (REGULATOR, 0.8, 0.03), (
    replace(REGULATOR, capacitance=60e-6, feedforward_f=100e-12), 0.8, 0.03), (
    replace(GENERIC, parameters={"minimum_peak": 0.15, "zero_cross": 0.02}), 0.12, 0.06), (RECOVERING, 0.8, 0.03)],
    ids=["continuous-1.8V", "continuous-5V", "feed-forward-5V", "discontinuous-1.8V", "recovering-limit-5V"])
def test_loop_gain_matches_a_sine_injected_into_the_switching_form(converter, share, tolerance):
    load, frequency = share * converter.rated_a, 1 / converter.period
    resistance = resistive(converter.output_v / load)
    points = [frequency / divisor for divisor in (50, 25, 16, 10, 5)]
    averaged = small_signal_loop(converter, resistance, start=points[0], stop=0.49 * frequency, points=2000)
    gain = np.interp(points, averaged.frequency_hz, np.array(averaged.gain))
    measured = np.array([injected_loop(switching(converter, load), resistance, point) for point in points])
    ratio = gain / measured
    below = np.array(points) <= frequency / 10
    assert np.abs(ratio[below]) == pytest.approx(np.ones(below.sum()), abs=tolerance)
    assert np.abs(np.degrees(np.angle(ratio[below]))).max() < 5
    assert np.abs(ratio) == pytest.approx(np.ones(len(points)), abs=0.12)


def test_a_feed_forward_capacitor_adds_the_phase_that_theory_predicts():
    load, frequency = 5.0, 1 / REGULATOR.period
    found = {}
    for name, capacitance in (("without", None), ("with", 47e-12)):
        converter = replace(REGULATOR, capacitance=45e-6, feedforward_f=capacitance)
        loop = small_signal_loop(converter, resistive(load), start=2e3, stop=0.49 * frequency, points=1500)
        sweep = np.array(loop.frequency_hz)
        found[name] = loop.margins()
        theory = margins(sweep, analytic_loop(converter, load, sweep))
        assert found[name].crossover_hz == pytest.approx(theory.crossover_hz, rel=0.02)
        assert found[name].phase_deg == pytest.approx(theory.phase_deg, abs=1)
    assert found["with"].phase_deg > found["without"].phase_deg + 15


def test_an_unstable_output_network_is_detected_by_both_forms():
    """Negative control: too little output capacitance for the loop gain."""
    stable, period = GENERIC, GENERIC.period
    unstable = replace(GENERIC, capacitance=9e-6, parameters={"compensation_hf_capacitance": 150e-12})
    load = 0.5 * GENERIC.rated_a
    margin = {}
    for name, converter in (("stable", stable), ("unstable", unstable)):
        resistance = converter.output_v / load
        loop = small_signal_loop(converter, resistive(resistance), start=2e3, stop=245e3, points=2000)
        margin[name] = loop.margins().phase_deg
        theory = margins(np.array(loop.frequency_hz), analytic_loop(converter, resistance, np.array(loop.frequency_hz)))
        assert margin[name] == pytest.approx(theory.phase_deg, abs=3)
        at = 150 * period
        bench = {"loads": [load_step(converter, load, 1.2 * load, at, 1.0)]}
        waves = [transient(converter, 500 * period, step=period, **bench),
                 transient(switching(converter, load), 500 * period, step=period / 40,
                           initial_v={"RAIL": converter.output_v}, **bench)]
        ripple = 0.01 * converter.output_v
        residual = [np.ptp(wave["output"][wave["x"] > 420 * period]) for wave in waves]
        assert all((value < ripple) == (name == "stable") for value in residual), (name, residual)
    assert margin["stable"] > 45
    assert margin["unstable"] < 0


def ringing(time: np.ndarray, output: np.ndarray, period: float) -> float:
    """Swing back after the first rebound, as a share of the first dip; zero without a rebound."""
    charge = np.concatenate([[0], np.cumsum(np.diff(time) * (output[1:] + output[:-1]) / 2)])
    grid = np.arange(time[0], time[-1] - period, period / 4)
    smooth = (np.interp(grid + period, time, charge) - np.interp(grid, time, charge)) / period
    error = smooth - smooth[0]
    after_dip = error[int(np.argmin(error)):]
    turns = np.nonzero(np.diff(np.sign(np.diff(after_dip))))[0] + 1
    if len(turns) < 2:
        return 0.0
    return float((after_dip[turns[0]] - after_dip[turns[1]]) / -error.min())


def test_phase_margin_predicts_ringing_after_a_load_step():
    predicted, observed = [], {"averaged": [], "switching": []}
    for capacitance in (16e-6, 22e-6, 28e-6, 40e-6, 90e-6):
        converter = replace(GENERIC, capacitance=capacitance, parameters={"compensation_hf_capacitance": 150e-12})
        load, period = 0.5 * converter.rated_a, converter.period
        base = resistive(converter.output_v / load)
        found = small_signal_loop(converter, base, start=2e3, stop=245e3, points=2000).margins()
        predicted.append(found.phase_deg)
        at = 120 * period
        bench = {"loads": [{**base, "id": "base"}, load_step(converter, 0.0, 0.1 * load, at, 1.0)]}
        duration = at + 8 / found.crossover_hz
        for form, wave in (("averaged", transient(converter, duration, step=period / 4, **bench)),
                           ("switching", transient(switching(converter, load), duration, step=period / 40,
                                                   initial_v={"RAIL": converter.output_v}, **bench))):
            after = wave["x"] > at
            observed[form].append(ringing(wave["x"][after], wave["output"][after], period))
    assert predicted == sorted(predicted)
    assert predicted[0] < 12
    assert predicted[-1] > 45
    for values in observed.values():
        assert values == sorted(values, reverse=True)
        assert values[0] > 0.8
        assert values[-1] < 0.05


def test_a_saturating_inductor_lowers_the_loop_gain():
    """A higher peak also raises the ripple, so the average current follows the command less than one to one."""
    converter = replace(GENERIC, inductance_curve=[[0.0, 1.0], [1.0, 1.0], [5.0, 0.4]])
    load, frequency = resistive(converter.output_v / converter.rated_a), 1 / (25 * GENERIC.period)
    measured = abs(injected_loop(switching(converter, converter.rated_a), load, frequency))
    sweep = {"start": frequency, "stop": 2 * frequency, "points": 3}
    followed, ignored = (abs(small_signal_loop(item, load, **sweep).gain[0]) for item in (converter, GENERIC))
    assert followed == pytest.approx(measured, rel=0.05)
    assert ignored > 1.25 * measured
