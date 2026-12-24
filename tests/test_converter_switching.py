"""The switching step-down model against an exact solver and closed forms, through the public path."""

import math
import shutil
from dataclasses import replace

import numpy as np
import pytest
from converter_designs import (
    FAST,
    GENERIC,
    HIGH_VOLTAGE,
    PROBES,
    REGULATOR,
    Converter,
    current,
    mean,
    pulses,
    reference_control,
    reference_plant,
    resistive,
    switching,
    transient,
)
from converter_reference import ripple_current, ripple_voltage, simulate

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
ALL = pytest.mark.parametrize("averaged", [GENERIC, HIGH_VOLTAGE, FAST, REGULATOR],
                              ids=["12-1.8V-500kHz", "48-12V-200kHz", "5-1V-1.5MHz", "24-5V-LMR36510A"])


def settled(converter: Converter, load: dict, cycles: int = 40, settle: int = 260, **bench) -> dict[str, np.ndarray]:
    """The last cycles of a run that starts close to regulation."""
    period = converter.period
    return transient(converter, (settle + cycles) * period, step=period / 50, record_from=settle * period,
                     loads=[load], **{"initial_v": {"RAIL": converter.output_v}, **bench})


@ALL
@pytest.mark.parametrize("method", ["gear", "trap"])
def test_every_pulse_follows_an_exact_event_driven_solver(averaged, method):
    load = averaged.output_v / (0.75 * averaged.rated_a)
    converter = switching(averaged, 0.75 * averaged.rated_a)
    period, cycles = converter.period, 200
    step_at, duration, raised = 100 * period, cycles * period, 1.25 * converter.vin
    line = converter.supply(kind="pwl", points=[[0, converter.vin], [step_at, converter.vin],
                                                [step_at + 1e-9, raised], [duration, raised]])
    wave = transient(converter, duration, step=period / 50, loads=[resistive(load)], method=method,
                     initial_v={"RAIL": converter.output_v}, sources=[line])

    plant, control = reference_plant(converter, load), reference_control(converter)
    exact = simulate([(0, plant), (step_at, replace(plant, vin=raised))], control, duration=duration,
                     output_v=converter.output_v, command_a=0.75 * averaged.rated_a + control.minimum_peak,
                     first_clock=period / 4 - min(5e-9, period / 100))
    measured = pulses(wave, converter.vin / 2)
    expected = np.array([[pulse.start, pulse.stop, pulse.valley, pulse.peak] for pulse in exact.pulses])[:len(measured)]
    ripple = np.median(expected[:, 3] - expected[:, 2])
    assert len(measured) >= cycles - 1
    assert np.abs(measured[:, :2] - expected[:, :2]).max() < 0.005 * period
    assert np.abs(measured[:, 2:] - expected[:, 2:]).max() < 0.02 * ripple
    window = duration - 10 * period, duration
    assert mean(wave, "output", *window) == pytest.approx(exact.mean_output(*window), rel=5e-5)


@pytest.mark.parametrize(("method", "steps_per_cycle"), [("trap", 25), ("trap", 50), ("trap", 100), ("gear", 25), ("gear", 100)])
def test_step_size_and_integration_method_do_not_change_the_result(method, steps_per_cycle):
    load_a = 2.0
    converter = switching(GENERIC, load_a)
    period, load = converter.period, converter.output_v / load_a
    window = 200 * period, 220 * period
    exact = simulate([(0, reference_plant(converter, load))], reference_control(converter), duration=window[1],
                     output_v=converter.output_v, command_a=load_a + converter.value("minimum_peak"),
                     first_clock=period / 4 - 5e-9)
    expected = [pulse for pulse in exact.pulses if pulse.start > window[0]]
    wave = transient(converter, window[1], step=period / steps_per_cycle, record_from=window[0],
                     loads=[resistive(load)], method=method, initial_v={"RAIL": converter.output_v})
    found = pulses(wave, converter.vin / 2)
    on_time = np.mean([pulse.stop - pulse.start for pulse in expected])
    assert np.mean(found[:, 1] - found[:, 0]) == pytest.approx(on_time, abs=0.002 * period)
    assert np.mean(found[:, 3]) == pytest.approx(np.mean([pulse.peak for pulse in expected]), rel=1e-3)
    assert mean(wave, "output", *window) == pytest.approx(exact.mean_output(*window), rel=3e-5)


@ALL
def test_ripple_in_continuous_conduction(averaged):
    converter = switching(averaged, averaged.rated_a)
    wave = settled(converter, current(averaged.rated_a))
    found = pulses(wave, converter.vin / 2)
    frequency = 1 / converter.period
    # The inductor sees the drops of the switches and its winding besides the ideal voltages.
    high = converter.vin - averaged.rated_a * converter.value("high_resistance")
    driven = converter.output_v + averaged.rated_a * converter.winding_ohm
    freewheel = driven + averaged.rated_a * converter.value("low_resistance")
    duty = freewheel / (high + averaged.rated_a * converter.value("low_resistance"))
    expected = freewheel * (1 - duty) / (converter.inductance * frequency)
    assert np.mean(found[:, 3] - found[:, 2]) == pytest.approx(expected, rel=0.03)
    assert expected == pytest.approx(ripple_current(converter.vin, converter.output_v, converter.inductance, frequency),
                                     rel=0.15)
    assert np.ptp(wave["output"]) == pytest.approx(
        ripple_voltage(expected, duty, frequency, capacitance=converter.capacitance, esr_ohm=converter.esr_ohm), rel=0.05)
    assert 1 / np.mean(np.diff(found[:, 0])) == pytest.approx(frequency, rel=1e-3)


def test_discontinuous_conduction_starts_at_half_the_ripple_current():
    ripple = ripple_current(GENERIC.vin, GENERIC.output_v, GENERIC.inductance, 1 / GENERIC.period)
    low = replace(GENERIC, parameters={"minimum_peak": 0.15, "zero_cross": 0.02})

    def idle_share(load_a: float) -> float:
        wave = settled(switching(low, load_a), current(load_a))
        resting = (np.abs(wave["inductor"]) < 0.01).astype(float)
        return float(np.trapezoid(resting, wave["x"]) / (wave["x"][-1] - wave["x"][0]))

    assert idle_share(0.55 * ripple) < 0.005
    # One triangle of current per period carries the load, so its base grows with the square root of the load.
    assert idle_share(0.35 * ripple) == pytest.approx(1 - math.sqrt(0.35 / 0.5), abs=0.02)
    assert idle_share(0.15 * ripple) == pytest.approx(1 - math.sqrt(0.15 / 0.5), abs=0.02)


@pytest.mark.parametrize("averaged", [GENERIC, REGULATOR], ids=["12-1.8V", "24-5V"])
def test_light_load_skips_pulses_of_the_declared_minimum_peak(averaged):
    peak, output, vin = averaged.value("minimum_peak"), averaged.output_v, averaged.vin
    # Each pulse delivers the charge of a triangle, so the load sets the pulse rate.
    charge = averaged.inductance * peak**2 / 2 * (1 / (vin - output) + 1 / output)
    load = 0.3 * charge / averaged.period
    converter = switching(averaged, load)
    wave = settled(converter, current(load), cycles=400, settle=1200)
    found = pulses(wave, vin / 2)
    frequency = 1 / np.mean(np.diff(found[:, 0]))
    assert found[:, 3] == pytest.approx(peak, rel=0.02)
    assert frequency == pytest.approx(load / charge, rel=0.06)
    share = frequency * converter.period
    risen = output * (1 + converter.value("light_load_rise") * (1 - share))
    valley = wave["output"].min()
    assert valley == pytest.approx(risen, rel=1.5e-3)
    assert valley > output


@pytest.mark.parametrize("averaged", [GENERIC, REGULATOR], ids=["12-1.8V", "24-5V"])
def test_dropout_stretches_the_on_time(averaged):
    load = 0.5 * averaged.rated_a
    converter = replace(switching(averaged, load), vin=averaged.output_v * 0.98 if averaged is REGULATOR else 4.2,
                        top_ohm=averaged.top_ohm if averaged is REGULATOR else 60e3)
    wave = settled(converter, current(load), cycles=60, settle=1500)
    found = pulses(wave, 0.7 * converter.vin)
    longest, pause = converter.value("maximum_on"), converter.value("minimum_off")
    frequency = 1 / np.mean(np.diff(found[:, 0]))
    assert frequency == pytest.approx(1 / (longest + pause), rel=0.02)
    share = longest / (longest + pause)
    drop = load * (share * converter.value("high_resistance") + (1 - share) * converter.value("low_resistance")
                   + converter.winding_ohm)
    assert wave["output"].mean() == pytest.approx(share * converter.vin - drop, rel=0.005)


@pytest.mark.parametrize("averaged", [GENERIC, REGULATOR], ids=["12-1.8V", "24-5V"])
def test_soft_start_ramp_and_precharged_output(averaged):
    converter = replace(switching(averaged, 0.0), parameters={**averaged.parameters, "soft_start": 0.4e-3})
    step = converter.period / 40
    ramp = converter.supply(kind="pwl", points=[[0, 0], [2e-6, converter.vin], [1e-3, converter.vin]])
    load = [resistive(converter.output_v / (0.5 * averaged.rated_a))]
    cold = transient(converter, 0.55e-3, step=step, loads=load, sources=[ramp])
    rising = np.interp([0.3 * converter.output_v, 0.8 * converter.output_v],
                       np.maximum.accumulate(cold["output"]), cold["x"])
    # Half of the output voltage takes half of the soft-start time.
    assert np.diff(rising)[0] == pytest.approx(0.5 * 0.4e-3, rel=0.06)
    assert cold["output"].max() < 1.03 * converter.output_v
    held = 0.6 * converter.output_v
    command = {"id": "command", "net": "START", "kind": "pwl", "value": 0, "points": [[0, 0], [2e-5, 0], [2.1e-5, 5]]}
    charged = transient(converter, 0.55e-3, step=step, loads=[resistive(converter.output_v / 1e-3)],
                        sources=[converter.supply(), command], initial_v={"RAIL": held})
    assert charged["output"].min() > 0.995 * held
    assert charged["inductor"].min() > -0.05 * averaged.rated_a
    assert charged["output"][-1] == pytest.approx(converter.output_v, rel=0.02)


def short_circuit(at: float) -> dict:
    return {"net": "RAIL", "id": "short", "current": {
        "kind": "pulse", "low": 0.0, "value": 40.0, "delay_s": at, "rise_s": 1e-6, "fall_s": 1e-6, "width_s": 0.02,
        "period_s": 0.05, "knee_v": 1.0}}


def test_short_circuit_current_is_bounded_by_the_valley_limit():
    converter = switching(GENERIC, 0.5)
    period = converter.period
    wave = transient(converter, 300 * period, step=period / 50, record_from=200 * period,
                     loads=[current(0.5), short_circuit(50 * period)], initial_v={"RAIL": converter.output_v})
    found = pulses(wave, converter.vin / 2)
    # The next pulse waits until the current has fallen to the limit, so the frequency drops.
    assert found[:, 2] == pytest.approx(converter.value("valley_limit"), rel=0.02)
    rising, falling = (converter.vin - wave["output"].mean()) / converter.inductance, found[:, 3] - found[:, 2]
    assert np.mean(found[:, 1] - found[:, 0]) == pytest.approx(np.mean(falling) / rising, rel=0.05)
    assert 1 / np.mean(np.diff(found[:, 0])) < 0.5 / period
    assert found[:, 3].max() < converter.value("peak_limit") + rising * converter.value("minimum_on")


def test_restart_after_a_short_circuit():
    averaged = replace(GENERIC, parameters={"short_circuit_voltage": 0.3, "hiccup_on": 0.2e-3, "hiccup_off": 0.5e-3})
    converter = switching(averaged, 0.5)
    wave = transient(converter, 1.6e-3, step=converter.period / 40, loads=[current(0.5), short_circuit(0.1e-3)],
                     initial_v={"RAIL": converter.output_v})
    found = pulses(wave, converter.vin / 2)
    pauses = np.nonzero(np.diff(found[:, 0]) > 0.1e-3)[0]
    assert len(pauses) == 2
    assert np.diff(found[:, 0])[pauses] == pytest.approx(0.5e-3, rel=0.06)
    running = found[pauses[1], 1] - found[pauses[0] + 1, 0]
    assert running == pytest.approx(0.2e-3, rel=0.1)


def test_enable_and_undervoltage_thresholds_have_hysteresis():
    converter = switching(GENERIC, 0.0)
    corners, levels = [0, 0.2e-3, 0.7e-3, 1.1e-3], [3.0, 4.6, 4.6, 3.0]
    fall = converter.supply(kind="pwl", points=[list(point) for point in zip(corners, levels, strict=True)])
    wave = transient(converter, 1.1e-3, step=converter.period / 40, loads=[resistive(1.0)], sources=[fall])
    found = pulses(wave, 2.0)
    supply = np.interp(found[:, 0], corners, levels)
    assert supply[0] == pytest.approx(converter.value("uvlo_rising"), abs=0.05)
    assert supply[-1] == pytest.approx(converter.value("uvlo_falling"), abs=0.05)
    levels = [0.9, 1.4, 1.4, 0.9]
    command = {"id": "command", "net": "START", "kind": "pwl", "value": 0,
               "points": [list(point) for point in zip(corners, levels, strict=True)]}
    enabled = transient(converter, 1.1e-3, step=converter.period / 40, loads=[resistive(1.0)],
                        sources=[converter.supply(), command])
    found = pulses(enabled, converter.vin / 2)
    level = np.interp(found[:, 0], corners, levels)
    assert level[0] == pytest.approx(converter.value("enable_rising"), abs=0.02)
    assert level[-1] == pytest.approx(converter.value("enable_falling"), abs=0.02)


@pytest.mark.parametrize("averaged", [GENERIC, REGULATOR], ids=["12-1.8V", "24-5V"])
def test_input_capacitor_inductance_sets_the_spike_at_the_pin(averaged):
    """The input current leaves the capacitor within the overlap time, so the spike is L I / t."""
    converter, inductance = switching(averaged, averaged.rated_a), 2e-9
    period = converter.period
    pin = {"id": "pin", "kind": "voltage", "net": "FEED"}
    wave = transient(converter, 330 * period, step=period / 50, record_from=300 * period, loads=[current(averaged.rated_a)],
                     initial_v={"RAIL": converter.output_v, "FEED": converter.vin}, probes=[*PROBES, pin],
                     sources=[converter.supply(resistance_ohm=0.02, inductance_h=2e-7, damping_ohm=2.0)],
                     input_capacitor={"value": 10e-6, "esr_ohm": 1e-3, "esl_h": inductance})
    peak = pulses(wave, converter.vin / 2)[:, 3].mean()
    spike = inductance * peak / converter.value("overlap_time")
    assert wave["pin"].max() - np.median(wave["pin"]) == pytest.approx(spike, rel=0.25)
    assert mean(wave, "output", 301 * period, 329 * period) == pytest.approx(converter.output_v, rel=2e-3)


@pytest.mark.parametrize(("slope", "stable"), [(0.2, False), (1.0, True)])
def test_missing_slope_compensation_alternates_pulses_above_half_duty(slope, stable):
    """Negative control: the current loop is unstable when (1 + Se/Sn) (1 - D) falls below one half."""
    base = replace(HIGH_VOLTAGE, vin=16.0)
    falling = base.output_v / base.inductance
    converter = switching(replace(base, parameters={**base.parameters, "slope_compensation": slope * falling}), 1.5)
    duty, rising = base.output_v / base.vin, (base.vin - base.output_v) / base.inductance
    assert ((1 + slope * falling / rising) * (1 - duty) > 0.5) == stable
    found = pulses(settled(converter, current(1.5)), 8.0)
    alternation = np.abs(np.diff(found[-20:, 3])).mean() / np.mean(found[-20:, 3] - found[-20:, 2])
    assert (alternation < 0.01) if stable else (alternation > 0.1)
