"""Thresholds, times and interruptions at coarse solver steps, against the declared values.

The solver picks its steps by the errors of charges. A condition is no charge, so a model that only compares and
integrates counts a whole step on one side. These runs use steps of an eighth of the shortest time that they judge.
"""

import shutil
from dataclasses import replace

import numpy as np
import pytest
from converter_designs import REGULATOR, resistive, switching, transient

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
METHODS = pytest.mark.parametrize("method", ["trap", "gear"])
STEPS = pytest.mark.parametrize("step", [500e-6, 20e-6])
CONVERTER = replace(REGULATOR, parameters={
    "short_circuit_voltage": 0.4, "hiccup_delay": 4e-3, "hiccup_on": 20e-3, "hiccup_off": 40e-3, "soft_start": 4.5e-3})
THRESHOLDS = {"input": (3.8, 3.3), "enable": (1.231, 1.121)}


def ends_running(kind: str, level: float, *, from_below: bool, step: float, method: str) -> bool:
    """Approach a level, stay there for a millisecond, and then rest inside the hysteresis band."""
    rising, falling = THRESHOLDS[kind]
    band, away = 0.5 * (rising + falling), 0.0 if from_below else 2.5 * rising
    points = [[0, 0], [1e-4, away], [8e-3, away], [11e-3, level], [12e-3, level], [15e-3, band], [25e-3, band]]
    wave = {"id": "ramp", "kind": "pwl", "value": 0.0, "points": points}
    sources = ([CONVERTER.supply(**{**wave, "id": "supply"})] if kind == "input" else
               [CONVERTER.supply(kind="pwl", points=[[0, 0], [1e-4, 12.0], [25e-3, 12.0]]), {**wave, "net": "START"}])
    result = transient(CONVERTER, 25e-3, step=step, method=method, loads=[resistive(100.0)], sources=sources)
    return result["output"][-1] > 1.5


@METHODS
@STEPS
@pytest.mark.parametrize("kind", THRESHOLDS)
def test_a_threshold_decides_within_a_thousandth(kind, step, method):
    rising, falling = THRESHOLDS[kind]
    assert ends_running(kind, 1.001 * rising, from_below=True, step=step, method=method)
    assert not ends_running(kind, 0.999 * rising, from_below=True, step=step, method=method)
    assert ends_running(kind, 1.001 * falling, from_below=False, step=step, method=method)
    assert not ends_running(kind, 0.999 * falling, from_below=False, step=step, method=method)


def shorted(length: float, edge: float) -> dict:
    corners = [[0, 0.05], [30e-3, 0.05], [30e-3 + edge, 4.0], [30e-3 + length, 4.0], [30e-3 + length + edge, 0.05]]
    return {"net": "RAIL", "id": "short", "current": {"kind": "pwl", "value": 0.05, "knee_v": 0.5, "points": corners}}


@METHODS
@STEPS
def test_a_short_circuit_counts_to_the_declared_time(step, method):
    for share, pauses in ((0.985, False), (1.015, True)):
        length = share * 4e-3
        wave = transient(CONVERTER, 45e-3 + length, step=step, method=method, loads=[shorted(length, 10e-6)])
        assert (wave["output"][-1] < 1.0) == pauses


@METHODS
def test_a_short_circuit_without_sharp_edges_counts_alike_at_every_step(method):
    """The current passes the limit in the middle of a ramp, where no corner of a source makes the solver stop."""
    def pauses(share: float, step: float) -> bool:
        length = share * 4e-3
        return transient(CONVERTER, 50e-3, step=step, method=method, loads=[shorted(length, 1.7e-3)])["output"][-1] < 1.0

    shares = np.linspace(0.86, 1.0, 15)
    fine = next(share for share in shares if pauses(share, 20e-6))
    assert not pauses(fine - 0.02, 500e-6)
    assert pauses(fine + 0.01, 500e-6)


@METHODS
@pytest.mark.parametrize(("gap", "pauses"), [(0.02, True), (0.6, False)], ids=["brief", "long"])
def test_only_a_long_interruption_restarts_the_count_of_a_short_circuit(gap, pauses, method):
    """Two short circuits of 0.8 times the declared time each. After a brief gap the second one goes on counting."""
    delay = CONVERTER.value("hiccup_delay")
    corners, begins = [[0, 0.05]], 30e-3
    for _ in range(2):
        ends = begins + 0.8 * delay
        corners += [[begins, 0.05], [begins + 1e-6, 4.0], [ends, 4.0], [ends + 1e-6, 0.05]]
        begins = ends + gap * delay
    load = {"net": "RAIL", "id": "short", "current": {"kind": "pwl", "value": 0.05, "knee_v": 0.5, "points": corners}}
    wave = transient(CONVERTER, begins + 15e-3, step=500e-6, method=method, loads=[load])
    assert (wave["output"][-1] < 1.0) == pauses


@METHODS
@pytest.mark.parametrize("form", ["averaged", "switching"])
def test_only_a_noticed_gap_of_the_enable_signal_restarts_soft_start(form, method):
    """The comparator sees 5 V fall to its threshold through a filter of 1 us, which takes 1.5 us."""
    quick = replace(REGULATOR, parameters={"soft_start": 0.6e-3})
    converter = switching(quick, 0.9) if form == "switching" else quick
    step = converter.period / 45 if form == "switching" else 20e-6
    for gap, restarts in ((1.35e-6, False), (1.7e-6, True)):
        command = {"id": "command", "net": "START", "kind": "pwl", "value": 5.0, "points": [
            [0, 5.0], [1e-4, 5.0], [1e-4 + 1e-8, 0.0], [1e-4 + gap, 0.0], [1e-4 + gap + 1e-8, 5.0]]}
        wave = transient(converter, 0.45e-3, step=step, method=method, loads=[resistive(5.58)],
                         sources=[converter.supply(), command], initial_v={"RAIL": converter.output_v})
        assert (wave["output"].min() < 0.8 * converter.output_v) == restarts


@METHODS
@STEPS
def test_soft_start_begins_when_the_input_passes_its_threshold(step, method):
    """On a slow supply ramp nothing else marks that moment."""
    begins, ramp = 1.37e-3, 20e-3
    points = [[0, 0], [begins, 0], [begins + ramp, 24.0], [begins + 1.5 * ramp, 24.0]]
    wave = transient(CONVERTER, begins + 0.6 * ramp, step=step, method=method, loads=[resistive(10.0)],
                     sources=[CONVERTER.supply(kind="pwl", points=points)])
    half = np.interp(0.5 * CONVERTER.output_v, np.maximum.accumulate(wave["output"]), wave["x"])
    assert half - (begins + ramp * 3.8 / 24.0) == pytest.approx(2.25e-3, rel=0.01)
