"""The gap between the two inputs of a break-before-make multiplexer, against closed forms.

While both paths are off the output storage alone feeds the load. The droop then follows from the load,
the storage and the declared delay, whatever solver, step or model produced it.
"""

import math

import pytest
from mux_circuits import (
    ON_RESISTANCE,
    STIFF_OHM,
    Waves,
    circuit,
    dc,
    drawing,
    multiplexer,
    pwl,
    resistive,
    simulate,
)

SWITCH_AT = 1e-3
TYPICAL_DELAY = 6.2e-6
RELEASE_V = 0.017  # The new path waits until the rail is this close above its input: SLVSFG1A section 6.5.
ESR_OHM = 0.03
SECOND_VERSION = "6cce08bc9ca4fad9a754f6ac75f6fcaa29a6e27d610fdd9a96fdee29625799ec"


def delayed(delay: float) -> dict:
    return multiplexer(parameters=dict.fromkeys(
        ("switchover_delay", "switchover_delay_1v8", "switchover_delay_5v"), delay))


def transfer(main: float, aux: float, storage: str, load: dict, mux: dict | None = None, **bench) -> dict:
    """PR1 goes low within a microsecond and moves the rail from MAIN to AUX."""
    select = pwl("SELECT", (0, 2.0), (SWITCH_AT, 2.0), (SWITCH_AT + 1e-6, 0.0))
    bench = {"duration_s": 3e-3, "step_s": 5e-5, "loads": [load],
             "sources": [dc("MAIN", main), dc("AUX", aux), dc("MODE", 3.0), select], **bench}
    return circuit(bench, [("C1", storage, "RAIL", "GND")], mux)


def assert_one_gap(waves: Waves, delay: float) -> None:
    """A path needs time to open and to close, so the gap may exceed the declared delay but never fall short."""
    assert waves.order() == ["main", "", "aux"]
    gap, = waves.unpowered()
    assert delay <= gap <= 1.01 * delay


def droop_tolerance(droop: float) -> float:
    return 0.005 * droop + 1e-4


@pytest.mark.parametrize("amperes", [0.05, 0.5])
@pytest.mark.parametrize("delay", [TYPICAL_DELAY, 2 * TYPICAL_DELAY, 6 * TYPICAL_DELAY])
@pytest.mark.parametrize("microfarads", [20, 47, 330])
def test_constant_current_droop(microfarads, delay, amperes):
    # A ceramic capacitor keeps only part of its nominal value at its working voltage.
    corners = [{"id": "calibrated", "variations": {"C1": {"derating": 0.5, "esr_ohm": ESR_OHM}}}]
    waves = simulate(transfer(3.3, 3.3, f"{microfarads}uF", drawing(amperes), delayed(delay), corners=corners))
    settled = 3.3 - amperes * (ON_RESISTANCE + STIFF_OHM)
    droop = amperes * ESR_OHM + amperes * delay / (0.5e-6 * microfarads)
    assert waves.lowest("rail") == pytest.approx(settled - droop, abs=droop_tolerance(droop))
    assert_one_gap(waves, delay)


@pytest.mark.parametrize("delay", [TYPICAL_DELAY, 2 * TYPICAL_DELAY, 6 * TYPICAL_DELAY])
@pytest.mark.parametrize("microfarads", [10, 47, 330])
def test_resistive_droop(microfarads, delay):
    load = 6.6
    waves = simulate(transfer(3.3, 3.3, f"{microfarads}uF", resistive(load), delayed(delay)))
    settled = 3.3 * load / (load + ON_RESISTANCE + STIFF_OHM)
    droop = settled * (1 - math.exp(-delay / (load * 1e-6 * microfarads)))
    assert waves.lowest("rail") == pytest.approx(settled - droop, abs=droop_tolerance(droop))
    assert_one_gap(waves, delay)


@pytest.mark.parametrize("delay", [TYPICAL_DELAY, 2 * TYPICAL_DELAY, 6 * TYPICAL_DELAY])
def test_transfer_to_a_lower_input_undershoots_it(delay):
    """TI SLVSEA3F section 9.3.7: the delay only starts once the output has fallen to the new input."""
    amperes, farads = 0.5, 47e-6
    waves = simulate(transfer(5.0, 3.3, "47uF", drawing(amperes), delayed(delay)))
    droop = amperes * delay / farads
    assert waves.lowest("rail") == pytest.approx(3.3 + RELEASE_V - droop, abs=droop_tolerance(droop) + 1e-3)
    fall = 5.0 - amperes * (ON_RESISTANCE + STIFF_OHM) - 3.3 - RELEASE_V
    gap, = waves.unpowered()
    assert gap == pytest.approx(fall * farads / amperes + delay, rel=0.02)
    assert waves.order() == ["main", "", "aux"]


@pytest.mark.parametrize("above_v", [0.015, 0.025, 0.03, 0.04])
def test_input_slightly_below_the_rail_connects_only_at_the_release_level(above_v):
    """The rail never gets 42 mV above the new input, so reverse blocking has not tripped there before."""
    amperes, farads, series = 0.05, 330e-6, ON_RESISTANCE + STIFF_OHM
    waves = simulate(transfer(3.3 + above_v, 3.3, "330uF", drawing(amperes), delayed(TYPICAL_DELAY)))
    assert waves.order() == ["main", "", "aux"]
    gap, = waves.unpowered()
    wait = max(above_v - amperes * series - RELEASE_V, 0) * farads / amperes
    assert gap == pytest.approx(wait + TYPICAL_DELAY, rel=0.05, abs=1e-7)
    # What is left of the release level when the path closes drives a short current into the new input.
    left = min(above_v - amperes * series, RELEASE_V) - amperes * TYPICAL_DELAY / farads
    assert min(waves["aux-current"]) == pytest.approx(-left / series, rel=0.1)


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_step_and_method_do_not_change_the_droop(method):
    """The bench step is far longer than the gap, so the model has to make the solver resolve it."""
    amperes, delay, farads = 0.5, TYPICAL_DELAY, 47e-6
    lows = []
    for step in (3e-4, 5e-5, 2.5e-5, 1.25e-5):
        for reltol in (1e-2, 1e-3, 1e-5, 1e-7):
            solver = {"method": method, "reltol": reltol}
            waves = simulate(transfer(3.3, 3.3, "47uF", drawing(amperes), delayed(delay), step_s=step, solver=solver))
            assert_one_gap(waves, delay)
            lows.append(waves.lowest("rail"))
    droop = amperes * delay / farads
    exact = 3.3 - amperes * (ON_RESISTANCE + STIFF_OHM) - droop
    assert max(abs(low - exact) for low in lows) < droop_tolerance(droop)
    assert max(lows) - min(lows) < 0.01 * droop


@pytest.mark.parametrize(("volts", "delay"), [(1.8, 17.7e-6), (3.3, 6.2e-6), (4.15, 7.1e-6), (5.0, 8e-6), (5.5, 8e-6)])
def test_typical_delay_follows_the_new_input(volts, delay):
    """SLVSFG1A section 6.6 lists 1.8, 3.3 and 5 V; the model interpolates and does not extrapolate."""
    waves = simulate(transfer(volts, volts, "47uF", drawing(0.2)))
    assert_one_gap(waves, delay)


@pytest.mark.parametrize(("volts", "amperes", "microfarads", "delay"), [
    (1.8, 0.2, 22, 5e-7), (12.0, 2.0, 100, 1e-4), (24.0, 1.0, 47, 2.5e-4), (48.0, 0.5, 22, 1e-3)])
def test_generic_multiplexer_outside_the_range_of_the_tps2116(volts, amperes, microfarads, delay):
    mux = multiplexer("power_mux", parameters={"on_resistance": 0.02, "switchover_delay": delay})
    waves = simulate(transfer(volts, volts, f"{microfarads}uF", drawing(amperes), mux, duration_s=2 * SWITCH_AT + 5 * delay))
    droop = amperes * delay / (1e-6 * microfarads)
    settled = volts - amperes * (0.02 + STIFF_OHM)
    assert waves.lowest("rail") == pytest.approx(settled - droop, abs=droop_tolerance(droop))
    assert_one_gap(waves, delay)


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_values_that_the_guide_sets_beside_those_of_ti(method):
    """TI's model and its measured waveform are not in this repository. These are the values of `tps2116` next to them."""
    solver = {"method": method}
    for volts, reached in ((3.3, 6.2e-6), (5.0, 8e-6)):
        waves = simulate(transfer(volts, volts, "10uF", resistive(10.0), solver=solver))
        lowest = min(zip(waves["rail"], waves.times, strict=True))[1]
        assert lowest - (SWITCH_AT + 5e-7) == pytest.approx(reached, rel=0.02)  # PR1 passes 1 V half way down.
        assert_one_gap(waves, reached)
    assert simulate(transfer(5.0, 3.3, "10uF", resistive(10.0), solver=solver)).lowest("rail") == pytest.approx(3.12, abs=5e-3)


def test_second_version_has_no_gap():
    """The limitation that version 3 removes. Saved designs keep it until they are bound to version 3."""
    saved = simulate(transfer(3.3, 3.3, "47uF", drawing(0.5), multiplexer(digest=SECOND_VERSION)))
    current = simulate(transfer(3.3, 3.3, "47uF", drawing(0.5)))
    settled = 3.3 - 0.5 * (ON_RESISTANCE + STIFF_OHM)
    assert not saved.unpowered()
    assert settled - saved.lowest("rail") < 1e-3
    assert settled - current.lowest("rail") > 0.06
