"""A run that declares its starting voltages: they are the only history the converter may claim.

Soft start stands where the output is, the amplifier rests, the inductor is empty and no fault has
been timed. The counterparts are runs that need no such rule, because their supply starts at zero.
"""

import random
import shutil
from dataclasses import replace

import numpy as np
import pytest
from converter_designs import (
    FAST,
    GENERIC,
    PROBES,
    REGULATOR,
    Converter,
    current,
    design,
    inner_states,
    random_converter,
    resistive,
    switching,
    transient,
    waveforms,
    with_parts,
)

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
FORMS = ("averaged", "switching")
RAMP_PERIODS = 250  # Short enough for the switching form.
# How far the reverse current may pass its limit for a short time. The guide states the share of the averaged form.
PASSES_LIMIT = {"averaged": 1.06, "switching": 1.02}


def converter_of(form: str, averaged: Converter) -> Converter:
    quick = replace(averaged, parameters={**averaged.parameters, "soft_start": RAMP_PERIODS * averaged.period})
    return switching(quick, 0.0) if form == "switching" else quick


def started(form: str, converter: Converter, ramps: float, load: dict, **bench) -> dict[str, np.ndarray]:
    """A run whose duration is given in soft-start times."""
    step = converter.period / (40 if form == "switching" else 2)
    return transient(converter, ramps * converter.value("soft_start"), step=step, loads=[load], **bench)


def output_at(wave: dict[str, np.ndarray], moments: np.ndarray) -> np.ndarray:
    return np.interp(moments, wave["x"], wave["output"])


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("averaged", [FAST, REGULATOR], ids=["fast", "regulator"])
def test_a_discharged_output_gets_the_whole_soft_start(form, averaged):
    """As in a run whose supply appears at time zero, which has no history at all."""
    converter = converter_of(form, averaged)
    load = resistive(5 * converter.output_v / converter.rated_a)
    appears = converter.supply(kind="pwl", points=[[0, 0], [1e-6, converter.vin]])
    declared = started(form, converter, 1.3, load, initial_v={"RAIL": 0.0})
    powered = started(form, converter, 1.3, load, sources=[appears])
    assert declared["output"][-1] > 0.5 * converter.output_v
    assert powered["output"][-1] > 0.5 * converter.output_v
    # Before that, single pulses of the least size decide the output.
    moments = np.linspace(0.1, 1.29, 60) * converter.value("soft_start")
    assert output_at(declared, moments) == pytest.approx(output_at(powered, moments), abs=0.025 * converter.output_v)
    assert declared["inductor"].max() == pytest.approx(powered["inductor"].max(), rel=0.1)


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("averaged", [FAST, REGULATOR], ids=["fast", "regulator"])
@pytest.mark.parametrize("share", [0.3, 0.8])
def test_soft_start_goes_on_from_a_partly_charged_output(form, averaged, share):
    converter = converter_of(form, averaged)
    load = resistive(20 * converter.output_v / converter.rated_a)
    wave = started(form, converter, 1.3 - share, load, initial_v={"RAIL": share * converter.output_v})
    ramp = np.linspace(0.05, 0.95 - share, 20)
    expected = (share + ramp) * converter.output_v
    assert output_at(wave, ramp * converter.value("soft_start")) == pytest.approx(expected, abs=0.03 * converter.output_v)
    assert wave["output"].min() > (share - 0.03) * converter.output_v
    assert wave["output"].max() < 1.015 * converter.output_v


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("averaged", [FAST, REGULATOR], ids=["fast", "regulator"])
@pytest.mark.parametrize("share", [0.99, 1.0, 1.01])
def test_an_output_near_its_final_level_stays_in_regulation(form, averaged, share):
    """The amplifier has not integrated the small error before the start, so nothing surges."""
    converter = converter_of(form, averaged)
    wave = started(form, converter, 0.5, current(0.02 * converter.rated_a), initial_v={"RAIL": share * converter.output_v})
    assert wave["output"].max() < max(share + 0.004, 1.015) * converter.output_v
    assert wave["output"].min() > min(share, 1.0) * converter.output_v * 0.985
    assert wave["output"][-1] == pytest.approx(converter.output_v, rel=0.012)


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("forced_pwm", [0.0, 1.0], ids=["diode emulation", "forced PWM"])
def test_a_converter_that_is_off_starts_from_the_beginning_whatever_its_output_shows(form, forced_pwm):
    """Forced PWM begins after soft start, so it leaves the charge alone as well (TI SNVSBB6C, section 7.3.7)."""
    converter = converter_of(form, replace(REGULATOR, parameters={"forced_pwm": forced_pwm}))
    ramp = converter.value("soft_start")
    held, wakes = 0.5 * converter.output_v, 0.3 * ramp
    command = {"id": "command", "net": "START", "kind": "pwl", "value": 0.0,
               "points": [[0, 0], [wakes, 0], [wakes + 1e-6, 5.0], [2 * ramp, 5.0]], "resistance_ohm": 1.0}
    wave = started(form, converter, 1.2, resistive(1e4), initial_v={"RAIL": held}, sources=[converter.supply(), command])
    waiting = output_at(wave, np.linspace(0, wakes + 0.45 * ramp, 20))
    assert waiting == pytest.approx(np.full(20, held), rel=0.03)
    assert output_at(wave, np.array([wakes + 0.75 * ramp])) == pytest.approx([0.75 * converter.output_v], rel=0.04)


def test_forced_pwm_begins_at_the_same_moment_in_both_forms():
    """The output stands above its set point through the whole soft start. Only then the converter pulls it down."""
    ramp = 0.4e-3
    converter = replace(GENERIC, vin=9.0, inductance=5.6e-6, capacitance=33e-6, top_ohm=25e3,
                        parameters={"forced_pwm": 1.0, "soft_start": ramp})
    command = {"id": "command", "net": "START", "kind": "pwl", "value": 0.0, "points": [[0, 0], [5e-6, 0], [5.1e-6, 5.0]]}
    released = {}
    for form in FORMS:
        step = converter.period / (45 if form == "switching" else 2)
        wave = transient(switching(converter, 0.0) if form == "switching" else converter, 1.3 * ramp, step=step, loads=[resistive(1e4)],
                         sources=[converter.supply(), command], initial_v={"RAIL": 3.3})
        assert wave["output"][wave["x"] < 5e-6 + 0.98 * ramp].min() > 3.28
        assert wave["output"][-1] == pytest.approx(converter.output_v, rel=0.01)
        assert wave["inductor"].min() > -PASSES_LIMIT[form] * 0.5 * converter.value("peak_limit")
        released[form] = wave["x"][np.flatnonzero(wave["output"] > 3.25)[-1]]
    assert released["averaged"] == pytest.approx(released["switching"], abs=6 * converter.period)


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("step_s", [0.5e-6, 1e-6, 5e-6])
def test_the_reverse_limit_holds_for_the_current_that_flows(step_s, method):
    converter = replace(GENERIC, vin=9.0, inductance=5.6e-6, capacitance=33e-6, top_ohm=25e3,
                        parameters={"forced_pwm": 1.0, "soft_start": 0.8e-3})
    wave = transient(converter, 0.4e-3, step=step_s, method=method, loads=[resistive(1e4)], initial_v={"RAIL": 3.3})
    assert -PASSES_LIMIT["averaged"] * 0.5 * converter.value("peak_limit") < wave["inductor"].min() < -0.35 * converter.value("peak_limit")
    assert wave["output"][-1] == pytest.approx(converter.output_v, rel=0.01)


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("reltol", [1e-3, 1e-5])
def test_forced_pwm_begins_without_a_load(method, reltol):
    """The current reverses at once there, and the peak of its ripple passes zero. The duty cycle may not jump at that moment."""
    source = random.Random(230)
    base = random_converter(source)
    converter = replace(base, parameters={**base.parameters, "forced_pwm": 1.0, "soft_start": 5e-3})
    wave = transient(converter, 0.4e-3, step=25e-6, loads=[], sources=[converter.supply(resistance_ohm=3e-3)],
                     initial_v={"RAIL": 0.99 * converter.output_v}, solver={"method": method, "reltol": reltol, "max_step_s": 25e-6})
    assert wave["inductor"].min() < 0
    assert wave["output"][-1] == pytest.approx(converter.output_v, rel=0.01)


def highly_charged(capacitance: float) -> tuple[Converter, dict]:
    """An output at 1.6 times its set point, which forced PWM brings down at its reverse limit."""
    converter = replace(GENERIC, capacitance=capacitance, parameters={"forced_pwm": 1.0, "soft_start": 20e-6})
    return converter, {"loads": [resistive(1e4)], "initial_v": {"RAIL": 1.6 * converter.output_v}}


def test_the_averaged_form_brings_a_highly_charged_output_down_too_fast():
    """The pulses alternate at the limit, and their average is less than that of a regular pattern."""
    needed = {}
    for form in FORMS:
        converter, bench = highly_charged(300e-6)
        wave = transient(converter_of(form, converter), 150 * converter.period, step=converter.period / 30, **bench)
        needed[form] = wave["x"][np.nonzero(wave["output"] < 1.05 * converter.output_v)[0][0]]
    assert 0.55 < needed["averaged"] / needed["switching"] < 0.85


def test_a_highly_charged_output_that_needs_long_is_refused_by_name():
    converter, bench = highly_charged(1e-3)
    with pytest.raises(ValueError, match="REVERSE_LIMIT: U4: .*charged far above its set point"):
        transient(converter, 400 * converter.period, step=converter.period, **bench)


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("stopped_s", [3e-6, 40e-6])
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_a_brief_stop_is_followed_by_a_whole_soft_start(form, stopped_s, method):
    """The load discharges the output much faster than soft start raises it, so the output shows the ramp."""
    converter = converter_of(form, REGULATOR)
    ramp, stops = converter.value("soft_start"), 0.2 * converter.value("soft_start")
    command = {"id": "command", "net": "START", "kind": "pwl", "value": 5.0, "resistance_ohm": 1.0, "points": [
        [0, 5.0], [stops, 5.0], [stops + 1e-7, 0.0], [stops + stopped_s, 0.0], [stops + stopped_s + 1e-7, 5.0]]}
    step = converter.period / 40 if form == "switching" else 0.03 * ramp
    wave = transient(converter, 1.4 * ramp, step=step, method=method, loads=[resistive(1.1 * converter.output_v / converter.rated_a)],
                     sources=[converter.supply(), command], initial_v={"RAIL": converter.output_v})
    shares = np.array([0.5, 0.7, 0.9])
    assert output_at(wave, stops + stopped_s + shares * ramp) == pytest.approx(shares * converter.output_v, rel=0.06)


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("stopped_s", [1.55e-6, 1.7e-6, 2e-6, 3e-6])
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_what_starts_again_starts_at_its_beginning(tmp_path, form, stopped_s, method):
    """The comparator sees 5 V fall to its threshold within 1.5 us. The stop then lasts until all that it resets is empty."""
    restart = {"short_circuit_voltage": 0.4, "hiccup_delay": 0.5e-3, "hiccup_on": 1e-3, "hiccup_off": 2e-3, "soft_start": 0.4e-3}
    converter = replace(REGULATOR, parameters=restart)
    converter = switching(converter, 0.0) if form == "switching" else converter
    stops, step = 0.3e-3, converter.period / 40 if form == "switching" else 20e-6
    command = {"id": "command", "net": "START", "kind": "pwl", "value": 5.0, "resistance_ohm": 1.0, "points": [
        [0, 5.0], [stops, 5.0], [stops + 1e-8, 0.0], [stops + stopped_s, 0.0], [stops + stopped_s + 1e-8, 5.0]]}
    states = {"ss": 1.0, "active": 1.0, "overload": 1.0, "ampx": converter.value("peak_limit") / converter.value("current_gain")}
    circuit = design(converter, {"analysis": "tran", "duration_s": stops + 20e-6, "step_s": step, "probes": PROBES,
                                 "solver": {"method": method, "max_step_s": step}, "sources": [converter.supply(), command],
                                 "loads": [resistive(converter.output_v)], "initial_v": {"RAIL": 0.0}})
    inside = inner_states(circuit, ("run", *states), tmp_path)
    before = np.searchsorted(inside["x"], stops)
    assert inside["ss"][before] > 0.7
    restarted = before + np.flatnonzero((inside["run"][before:-1] < 0.5) & (inside["run"][before + 1:] > 0.5))
    assert len(restarted) == 1
    assert {label: inside[label][restarted[0]] / full for label, full in states.items()} == pytest.approx(
        dict.fromkeys(states, 0.0), abs=0.01)


def first_burst(wave: dict[str, np.ndarray], level_a: float, gap: float) -> float:
    """When the inductor current first stays below a level for longer than this gap."""
    delivering = wave["x"][wave["inductor"] > level_a]
    interrupted = np.flatnonzero(np.diff(delivering) > gap)
    return float(delivering[interrupted[0]] if len(interrupted) else delivering[-1])


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(("share", "pauses_after"), [(1.0, 0.15e-3), (0.0, 0.6e-3)], ids=["settled", "from the beginning"])
def test_the_short_circuit_timers_start_empty(form, share, pauses_after):
    """A short that exists at time zero is timed from there, and a converter that begins its start gets hiccup_on."""
    trip = {"short_circuit_voltage": 0.4, "hiccup_delay": 0.15e-3, "hiccup_on": 0.6e-3, "hiccup_off": 0.5e-3, "soft_start": 0.1e-3}
    converter = replace(REGULATOR, parameters=trip)
    if form == "switching":
        converter = switching(converter, 0.0)
    wave = started(form, converter, 9, resistive(0.05 * converter.output_v / converter.rated_a),
                   initial_v={"RAIL": share * converter.output_v})
    assert first_burst(wave, 0.5 * converter.value("valley_limit"), 0.2e-3) == pytest.approx(pauses_after, abs=0.09e-3)


def test_an_output_that_is_not_declared_starts_settled():
    """Another net carries the declared charge; the converter runs as if its supply had always been on."""
    converter = REGULATOR
    bench = {"analysis": "tran", "duration_s": 0.5e-3, "step_s": 2e-6, "sources": [converter.supply()],
             "loads": [{"net": "STORE", "id": "leak", "resistance_ohm": 1e3}, {"net": "STORE", "capacitance_f": 1e-6}],
             "probes": [{"id": "output", "kind": "voltage", "net": "RAIL"}, {"id": "store", "kind": "voltage", "net": "STORE"}],
             "initial_v": {"STORE": 2.0}}
    link = ({"ref": "R2", "value": "1e6", "pins": {"1": "STORE", "2": "RETURN"}}, {"model": "resistor", "pin_map": {"p": "1", "n": "2"}})
    wave = waveforms(with_parts(design(converter, bench), link))
    assert wave["store"][0] == pytest.approx(2.0, rel=1e-3)
    assert wave["output"] == pytest.approx(np.full(len(wave["x"]), converter.output_v), rel=0.01)
