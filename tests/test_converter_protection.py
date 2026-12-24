"""Start, stop, current limit and restart of both step-down forms, against their declared times and levels."""

import random
import shutil
from dataclasses import replace
from itertools import pairwise

import numpy as np
import pytest
from converter_designs import (
    GENERIC,
    PROBES,
    REGULATOR,
    Converter,
    current,
    design,
    inner_states,
    mean,
    pulses,
    random_converter,
    resistive,
    switching,
    transient,
)

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
FORMS = pytest.mark.parametrize("form", ["averaged", "switching"])
# Times short enough for a cycle-by-cycle run. The soft start reaches the current limit well within hiccup_on.
RESTARTING = {"short_circuit_voltage": 0.3, "hiccup_delay": 60e-6, "hiccup_on": 0.2e-3, "hiccup_off": 0.5e-3,
              "soft_start": 0.2e-3}


def short_circuit(at: float, until: float = 1.0) -> dict:
    return {"net": "RAIL", "id": "short", "current": {"kind": "pwl", "value": 0.0, "knee_v": 1.0, "points": [
        [0, 0.0], [at, 0.0], [at + 1e-6, 40.0], [until, 40.0], [until + 1e-6, 0.0]]}}


def run(converter: Converter, form: str, duration: float, *, load_a: float = 0.0, **bench) -> dict[str, np.ndarray]:
    """Solve one form; a load current starts it near regulation, as the averaged form always does."""
    if form == "averaged":
        return transient(converter, duration, step=converter.period, **bench)
    charged = {"initial_v": {"RAIL": converter.output_v}} if load_a else {}
    return transient(switching(converter, load_a), duration, step=converter.period / 40, **charged, **bench)


def bursts(wave: dict[str, np.ndarray], level: float, gap: float = 30e-6) -> list[tuple[float, float]]:
    """Start and end of every stretch in which the inductor carries more than this current, ignoring its ripple."""
    time, carried = wave["x"], wave["inductor"] > level
    edges = np.flatnonzero(np.diff(np.concatenate([[False], carried, [False]]).astype(int)))
    found = [[time[start], time[min(stop, len(time) - 1)]] for start, stop in edges.reshape(-1, 2)]
    joined = [found[0]]
    for start, stop in found[1:]:
        if start - joined[-1][1] < gap:
            joined[-1][1] = stop
        else:
            joined.append([start, stop])
    return [tuple(pair) for pair in joined]


@FORMS
def test_a_short_circuit_stops_the_converter_and_restarts_it(form):
    """The first burst lasts hiccup_delay from the short; the next ones last hiccup_on from their restart."""
    converter, shorted = replace(GENERIC, parameters=RESTARTING), 0.3e-3
    wave = run(converter, form, 1.9e-3, load_a=0.5, loads=[current(0.5), short_circuit(shorted)])
    first, second, _ = bursts(wave, 2.0)
    assert first[0] == pytest.approx(shorted, abs=5e-6)
    assert first[1] - shorted == pytest.approx(60e-6, abs=15e-6)
    # The pause ends with a soft start, whose current takes a moment to rise.
    restarted = first[1] + 0.5e-3
    assert second[0] == pytest.approx(restarted, abs=0.06e-3)
    assert second[1] - restarted == pytest.approx(0.2e-3, abs=0.02e-3)


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("seed", [0, 4, 32, 90, 156, 158])
def test_a_lasting_short_circuit_repeats_the_declared_times_at_coarse_steps(tmp_path, seed, method):
    """Unrelated converters, with steps of 2 to 20 periods. No cycle may be skipped, shortened or prolonged."""
    source = random.Random(seed)
    converter = random_converter(source)
    delay, on, off = (10**source.uniform(1.5, 2.5) * converter.period for _ in range(3))
    ramp = max(10**source.uniform(1.0, 2.0) * converter.period, 1e-5)
    step = min(source.choice([2, 5, 20]) * converter.period, delay / 5, on / 5)
    converter = replace(converter, parameters={**converter.parameters, "hiccup_delay": delay, "hiccup_on": on, "hiccup_off": off,
                                               "short_circuit_voltage": 0.4 * converter.value("reference"), "soft_start": ramp})
    shorted, cycles = 30 * converter.period, 5
    short = {"net": "RAIL", "id": "short", "current": {"kind": "pwl", "value": 0.0, "knee_v": 0.2 * converter.output_v, "points": [
        [0, 0.0], [shorted, 0.0], [shorted + converter.period, 6 * converter.value("peak_limit")]]}}
    bench = {"analysis": "tran", "duration_s": shorted + delay + cycles * (on + delay + ramp + off), "step_s": step, "loads": [short],
             "probes": PROBES, "sources": [converter.supply()], "solver": {"method": method, "max_step_s": step}}
    inside = inner_states(design(converter, bench), ("run",), tmp_path)
    changes = inside["x"][1:][np.diff(inside["run"] > 0.5)]
    stops, restarts = changes[0::2], changes[1::2]
    assert len(restarts) >= cycles - 1
    # The count begins when the amplifier has risen to the current limit.
    assert 0.99 * delay < stops[0] - shorted < 1.01 * delay + 60 * converter.period
    assert restarts - stops[:len(restarts)] == pytest.approx(np.full(len(restarts), off), rel=0.01)
    running = stops[1:] - restarts[:len(stops) - 1]
    assert running.min() > 0.99 * max(on, delay)
    assert running.max() < 1.01 * (max(on, ramp) + delay) + 60 * converter.period


@FORMS
def test_the_converter_recovers_when_the_short_circuit_ends(form):
    converter = replace(GENERIC, parameters=RESTARTING)
    wave = run(converter, form, 1.5e-3, load_a=0.5, loads=[current(0.5), short_circuit(0.2e-3, until=0.5e-3)])
    assert np.interp(0.6e-3, wave["x"], wave["output"]) < 0.05
    assert mean(wave, "output", 1.45e-3, 1.5e-3) == pytest.approx(converter.output_v, rel=0.01)


@FORMS
def test_a_slow_start_without_current_limit_is_no_short_circuit(form):
    """Feedback stays below the trip voltage much longer than hiccup_on, but the current never reaches its limit."""
    converter = replace(GENERIC, parameters={**RESTARTING, "soft_start": 1.1e-3})
    ramp = converter.supply(kind="pwl", points=[[0, 0], [2e-6, converter.vin], [2e-3, converter.vin]])
    wave = run(converter, form, 1.25e-3, loads=[resistive(converter.output_v / 1.0)], sources=[ramp])
    low = wave["x"][wave["output"] < 0.3 / 0.8 * converter.output_v]
    assert low[-1] > 2 * RESTARTING["hiccup_on"]
    assert wave["inductor"].max() < 0.5 * converter.value("valley_limit")
    assert wave["output"][-1] == pytest.approx(converter.output_v, rel=0.01)


@FORMS
def test_deep_dropout_is_no_short_circuit(form):
    """The amplifier asks for the limit, but the maximum duty cycle holds the output down, not the current limit."""
    converter = replace(GENERIC, vin=4.2, top_ohm=172.5e3, parameters=RESTARTING)
    held = 0.95 * converter.vin
    assert held / converter.output_v * converter.value("reference") < RESTARTING["short_circuit_voltage"]
    load = {"loads": [resistive(held / 0.5)]}
    if form == "averaged":
        wave = transient(converter, 3e-3, step=converter.period, **load)
    else:
        wave = transient(switching(converter, 0.5), 1.4e-3, step=converter.period / 40, initial_v={"RAIL": held}, **load)
    settled = wave["output"][wave["x"] > 0.6e-3]
    assert settled.min() > 0.9 * held


def test_figure_7_5_short_circuit_of_the_lmr36510a():
    """SNVSBD7B figure 7-5, 1 ms per pixel: bursts of 4.0, 25.3 and 25.3 ms with pauses of 94.9 ms.

    Section 7.3.3 gives about 20 ms for the bursts after a restart and 94 ms for the pause.
    """
    wave = transient(REGULATOR, 0.32, step=1e-4, loads=[resistive(50.0), short_circuit(0.02)])
    found = bursts(wave, 0.6)
    widths = [stop - start for start, stop in found]
    pauses = [later[0] - earlier[1] for earlier, later in pairwise(found)]
    assert widths[0] == pytest.approx(4.0e-3, abs=1e-3)
    assert all(19e-3 < width < 26.3e-3 for width in widths[1:3])
    assert pauses[:2] == pytest.approx([94.9e-3, 94.9e-3], abs=2e-3)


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


@FORMS
def test_disabling_stops_the_current_at_once(form):
    converter = GENERIC if form == "averaged" else switching(GENERIC, 1.5)
    period, stop = converter.period, 0.6e-3
    command = {"id": "command", "net": "START", "kind": "pwl", "value": 5, "points": [[0, 5], [stop, 5], [stop + 1e-7, 0]]}
    bench = {"initial_v": {"RAIL": converter.output_v}} if form == "switching" else {}
    wave = transient(converter, stop + 40 * period, step=period / 40, loads=[current(1.5)],
                     sources=[converter.supply(), command], **bench)
    assert mean(wave, "inductor", stop - 20 * period, stop) == pytest.approx(1.5, rel=0.02)
    # The enable comparator sees 5 V fall to its 1.1 V threshold through a 1 us filter.
    noticed = stop + 1.6e-6
    # The current freewheels through the body diode: 1.5 A plus half the ripple against 1.8 V + 0.7 V.
    fallen = noticed + 1.5 * (1.5 + 0.7) * converter.inductance / 2.5
    assert np.abs(wave["inductor"][wave["x"] > fallen]).max() < 0.15
    assert np.abs(wave["inductor"][wave["x"] > stop + 20 * period]).max() < 0.02
