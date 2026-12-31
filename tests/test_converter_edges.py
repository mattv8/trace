"""Edges of the switching form: declared times at the switch pin, pulses of forced PWM, and tight tolerances."""

import random
import shutil
from dataclasses import replace

import numpy as np
import pytest
from converter_designs import (
    GENERIC,
    Converter,
    mean,
    pulses,
    random_converter,
    resistive,
    switching,
    transient,
)

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
METHODS = pytest.mark.parametrize("method", ["trap", "gear"])
# Commutation takes longer than the minimum off-time leaves after the request of the next pulse.
CLOSE_TIMES = {"maximum_on": 4e-6, "minimum_off": 50e-9, "dead_time": 20e-9, "overlap_time": 25e-9}


def stretched(seed: int) -> tuple[Converter, float]:
    """An unrelated converter in dropout with a random combination of allowed times, and its load."""
    if seed == 0:
        return replace(GENERIC, vin=6.0, inductance=20e-6, capacitance=47e-6, top_ohm=80e3, parameters=CLOSE_TIMES), 0.4
    source = random.Random(seed)
    converter = random_converter(source)
    while True:
        shortest_on, shortest_off = (10**source.uniform(-7.8, -6.4) for _ in range(2))
        dead, overlap = 10**source.uniform(-8.6, -7.0), 10**source.uniform(-9.5, -7.3)
        longest = 10**source.uniform(0.1, 1.0) * converter.period
        if (shortest_on + shortest_off < 0.9 * converter.period and dead + overlap < 0.97 * shortest_off
                and dead < shortest_on < longest):
            break
    low = 0.5 * converter.output_v
    times = {"minimum_on": shortest_on, "minimum_off": shortest_off, "maximum_on": longest, "dead_time": dead, "overlap_time": overlap,
             "uvlo_rising": low, "uvlo_falling": 0.9 * low, "enable_rising": 0.6 * low, "enable_falling": 0.5 * low}
    return (replace(converter, vin=converter.output_v, parameters={**converter.parameters, **times}),
            source.uniform(0.5, 0.9) * converter.rated_a)


@METHODS
@pytest.mark.parametrize("seed", range(10))
def test_dropout_keeps_the_declared_times_at_the_switch_pin(seed, method):
    """No pulse lasts longer than maximum_on, and the pin stays low for minimum_off, whatever pulse came before."""
    converter, load_a = stretched(seed)
    held = 0.93 * converter.vin
    cycle = converter.value("maximum_on") + converter.value("minimum_off")
    wave = transient(switching(converter, load_a), 45 * cycle, step=min(converter.period / 45, cycle / 100), method=method,
                     loads=[resistive(held / load_a)], initial_v={"RAIL": held})
    found = pulses(wave, 0.5 * converter.vin)[3:]
    opened, lasted = found[1:, 0] - found[:-1, 1], found[:, 1] - found[:, 0]
    longest, shortest, slack = converter.value("maximum_on"), converter.value("minimum_off"), 1.5e-3 * converter.period
    assert lasted.max() < longest + max(slack, 0.015 * longest)
    # An empty inductor leaves the pin floating, and a pulse that the current ends is resolved to one solver step only.
    judged = (lasted[:-1] > 0.985 * longest) & (found[1:, 2] > 2 * converter.value("zero_cross"))
    assert judged.sum() > 12
    assert np.abs(opened[judged] - shortest).max() < max(slack, 0.015 * shortest)


@METHODS
@pytest.mark.parametrize(("seed", "share"), [(None, 1.18), (None, 0.8), (4, 1.07), (25, 1.16), (35, 1.23), (35, 0.7)])
def test_forced_pwm_regulates_a_light_load_from_above_and_below(seed, share, method):
    """TI describes the mode for the LMR36506 (SNVSBB6C, 7.4.3.3): the frequency stays, and the current may reverse."""
    base = (replace(GENERIC, vin=9.0, inductance=5.6e-6, capacitance=33e-6, top_ohm=25e3) if seed is None else
            random_converter(random.Random(seed)))
    period = base.period
    converter = replace(base, parameters={**base.parameters, "forced_pwm": 1.0, "soft_start": max(60 * period, 1e-5)})
    bench = {"loads": [resistive(1e4 * converter.output_v / converter.rated_a / 3)], "method": method,
             "initial_v": {"RAIL": share * converter.output_v}}
    duration, late = 400 * period, 320 * period
    averaged = transient(converter, duration, step=period, **bench)
    wave = transient(switching(converter, 0.0), duration, step=period / 45, **bench)
    assert mean(wave, "output", late, duration) == pytest.approx(mean(averaged, "output", late, duration), rel=5e-4)
    assert mean(wave, "output", late, duration) == pytest.approx(converter.output_v, rel=5e-3)
    assert min(wave["inductor"].min(), averaged["inductor"].min()) > -0.6 * converter.value("peak_limit")
    found = pulses(wave, 0.5 * converter.vin)
    lasting = found[(found[:, 0] > late) & (found[:, 1] - found[:, 0] > 0.9 * converter.value("minimum_on"))]
    assert len(lasting) == pytest.approx(80, abs=1)


@METHODS
def test_a_study_may_tighten_the_tolerance(method):
    """An ordinary start at a thousandth of the default tolerance, in both forms."""
    base = replace(GENERIC, vin=10.0, inductance=4.7e-6, capacitance=47e-6, top_ohm=20e3, parameters={"soft_start": 0.1e-3})
    for converter, step in ((base, base.period), (switching(base, 0.0), base.period / 45)):
        ends = [transient(converter, 0.2e-3, step=step, loads=[resistive(2.4)], initial_v={"RAIL": 0.0},
                          solver={"method": method, "max_step_s": step, "reltol": reltol})["output"][-1] for reltol in (1e-3, 1e-6)]
        assert min(ends) > 0.5 * converter.output_v
        assert ends[1] == pytest.approx(ends[0], rel=2e-3)
