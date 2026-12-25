"""Supply changes around a TPS2116, judged on native solver samples.

MAIN is 5 V, AUX is 3.3 V. In priority mode MODE is wired to MAIN and a divider requests AUX below 4.3 V.
"""

import math

import pytest
from mux_circuits import (
    ON_RESISTANCE,
    Waves,
    circuit,
    dc,
    drawing,
    multiplexer,
    pwl,
    resistive,
    simulate,
)

EVENT = 1e-3
STORAGE = ("C1", "47uF", "RAIL", "GND")
PRIORITY = (("R1", "33k", "MAIN", "SELECT"), ("R2", "10k", "SELECT", "GND"))
TRIP_V = 4.3
LOAD_OHM = 10.0
SOURCE_OHM = 0.1


def main(ohms: float = SOURCE_OHM, **changes) -> dict:
    return dc("MAIN", 5.0, ohms, **changes)


def aux(volts: float = 3.3, ohms: float = SOURCE_OHM) -> dict:
    return dc("AUX", volts, ohms)


def plugged(*closed: tuple[float, float]) -> dict:
    return {"contact": {"closed_s": [list(span) for span in closed], "closed_ohm": 1e-3, "open_ohm": 1e7,
                        "transition_s": 1e-6}}


def priority(*sources: dict, load: dict | None = None, parts=(), mux: dict | None = None, **bench) -> Waves:
    bench = {"duration_s": 5e-3, "step_s": 5e-5, "sources": list(sources), "loads": [load or resistive(LOAD_OHM)], **bench}
    return simulate(circuit(bench, [STORAGE, *PRIORITY, *parts], mux, mode="MAIN"))


def manual(select: dict, *sources: dict, load: dict | None = None, mode: float = 3.0, **bench) -> Waves:
    bench = {"duration_s": 5e-3, "step_s": 5e-5, "loads": [load or resistive(LOAD_OHM)],
             "sources": [select, dc("MODE", mode), *(sources or (main(), aux()))], **bench}
    return simulate(circuit(bench, [STORAGE]))


def divided(volts: float, series: float, load: float = LOAD_OHM) -> float:
    return volts * load / (load + series + ON_RESISTANCE)


@pytest.mark.parametrize("analysis", ["op", "tran"])
def test_priority_input_carries_the_load_while_both_are_present(analysis):
    waves = priority(main(), aux(), analysis=analysis)
    assert waves.order() == ["main"]
    assert max(abs(volts - divided(5.0, SOURCE_OHM)) for volts in waves["rail"]) < 1e-3


def test_unplugged_priority_input_hands_over_once():
    waves = priority(main(**plugged((0, EVENT))), aux(), parts=[("C2", "10uF", "MAIN", "GND")])
    assert waves.order() == ["main", "", "aux"]
    (_, _, opened), (_, _, released), _ = waves.supplies()
    # Both capacitors hold MAIN up until the divider trips; then the rail falls to the new input alone.
    held = 57e-6 * LOAD_OHM * math.log(divided(5.0, SOURCE_OHM) / TRIP_V)
    assert opened - EVENT == pytest.approx(held, rel=0.05)
    fall = 47e-6 * LOAD_OHM * math.log(TRIP_V / 3.317)
    assert released - opened == pytest.approx(fall + 6.2e-6, rel=0.05)
    assert waves.lowest("rail") == pytest.approx(divided(3.3, SOURCE_OHM), abs=2e-3)
    assert min(waves["main-current"]) > -1e-6
    assert min(waves["aux-current"]) > -1e-6


def test_shorted_priority_input_drains_the_rail_only_until_the_path_opens():
    short = pwl("MAIN", (0, 5.0), (EVENT, 5.0), (EVENT + 1e-6, 0.0), ohms=SOURCE_OHM)
    waves = priority(short, aux())
    assert waves.order() == ["main", "", "aux"]
    opened = waves.supplies()[0][2]
    # The rail holds MAIN up through the path until the source has fallen to this level.
    tripping = TRIP_V - (divided(5.0, SOURCE_OHM) - TRIP_V) * SOURCE_OHM / ON_RESISTANCE
    tripped = EVENT + 1e-6 * (5.0 - tripping) / 5.0
    assert 0 < opened - tripped < 0.2e-6
    # Until then the storage feeds the falling source through both resistances.
    charge = 5.0 / 1e-6 * (opened - EVENT)**2 / 2 / (SOURCE_OHM + ON_RESISTANCE)
    assert waves.at("rail", EVENT) - waves.at("rail", opened) == pytest.approx(charge / 47e-6, rel=0.15)
    assert waves.at("rail", 4.9e-3) == pytest.approx(divided(3.3, SOURCE_OHM), abs=1e-3)


def sagging(fall_s: float, ohms: float) -> dict:
    return pwl("MAIN", (0, 5.0), (EVENT, 5.0), (EVENT + fall_s, 0.0), ohms=ohms)


def test_slowly_sagging_priority_input_hands_over_at_the_divider_threshold():
    waves = priority(sagging(2e-3, ohms=0.01), aux())
    assert waves.order() == ["main", "", "aux"]
    assert waves.at("main", waves.supplies()[0][2]) == pytest.approx(TRIP_V, abs=0.05)
    assert waves.lowest("rail") > divided(3.3, SOURCE_OHM) - 2e-3


def test_input_that_falls_faster_than_the_rail_is_left_by_reverse_blocking():
    """The rail follows the input down through the path, until 42 mV across it open the path above the threshold."""
    waves = priority(sagging(1e-4, ohms=0.01), aux())
    assert waves.order() == ["main", "", "aux"]
    opened = waves.supplies()[0][2]
    assert waves.at("main", opened) > TRIP_V
    assert min(waves["main-current"]) < -0.042 / ON_RESISTANCE


@pytest.mark.parametrize(("hysteresis_v", "chatters"), [(0.004, True), (0.02, False)])
def test_soft_source_chatters_unless_the_hysteresis_covers_its_rebound(hysteresis_v, chatters):
    """Losing the load lifts MAIN by 49 mV, which is 11 mV at PR1."""
    mux = multiplexer(parameters={"priority_hysteresis": hysteresis_v})
    waves = priority(sagging(2e-2, ohms=0.1), aux(), mux=mux, duration_s=1e-2)
    assert (waves.order().count("main") > 1) == chatters
    assert waves.order()[-1] == "aux"


def returning(ohms: float) -> dict:
    return pwl("MAIN", (0, 0.0), (EVENT, 0.0), (EVENT + 1e-6, 5.0), ohms=ohms)


def test_returning_priority_input_takes_over_once():
    source_ohm = 0.02
    waves = priority(returning(source_ohm), aux())
    assert waves.order() == ["aux", "", "main"]
    gap, = waves.unpowered()
    assert gap == pytest.approx(8e-6, rel=0.01)
    droop = divided(3.3, SOURCE_OHM) * (1 - math.exp(-8e-6 / (47e-6 * LOAD_OHM)))
    assert waves.lowest("rail") == pytest.approx(divided(3.3, SOURCE_OHM) - droop, abs=1e-3)
    assert waves.at("rail", 4.9e-3) == pytest.approx(divided(5.0, source_ohm), abs=1e-3)
    assert min(waves["aux-current"]) > -1e-6
    # Nothing but resistance limits the charging current of a step up; the limitations say so.
    inrush = max(waves["main-current"])
    assert inrush == pytest.approx((5.0 - waves.lowest("rail")) / (source_ohm + ON_RESISTANCE), rel=0.05)


def test_every_turn_on_waits_for_the_whole_delay_even_after_a_glitch():
    """The inrush through 0.1 ohm pulls MAIN below the threshold for some 60 ns, again and again."""
    waves = priority(returning(0.1), aux(), duration_s=1.2e-3)
    assert waves.order().count("main") > 10
    *gaps, _unfinished = waves.unpowered()
    assert min(gaps) >= 0.999 * 8e-6


def test_missing_secondary_leaves_the_rail_unpowered():
    """TI SLVSGZ5A table 7-1: with MODE high, a low PR1 selects IN2 whether or not it is there."""
    waves = manual(pwl("SELECT", (0, 2.0), (EVENT, 2.0), (EVENT + 1e-6, 0.0)), main(), aux(0.0))
    assert waves.order() == ["main", ""]
    after = waves.at("rail", EVENT + 1e-3) / waves.at("rail", EVENT + 1e-6)
    assert after == pytest.approx(math.exp(-1e-3 / (47e-6 * LOAD_OHM)), rel=0.01)
    assert waves["rail"][-1] < 2e-3


def test_weak_secondary_sags_by_its_resistance():
    waves = priority(main(**plugged((0, EVENT))), aux(ohms=5.0))
    assert waves.order()[-1] == "aux"
    assert waves.at("rail", 4.9e-3) == pytest.approx(divided(3.3, 5.0), abs=2e-3)


def test_secondary_too_weak_for_the_load_cannot_hold_the_rail():
    """Every takeover pulls the input below its lockout, which opens the path again."""
    waves = priority(main(**plugged((0, EVENT))), aux(ohms=30.0), parts=[("C3", "10uF", "AUX", "GND")], duration_s=8e-3)
    assert waves.order().count("aux") > 3
    assert waves["rail"][-1] < 1.6


def test_nothing_happens_without_a_source():
    waves = priority(dc("MAIN", 0.0), aux(0.0))
    assert waves.order() == [""]
    assert max(map(abs, waves["rail"])) < 1e-9


@pytest.mark.parametrize(("inputs", "delay", "rise"), [
    ({"AUX": 1.8}, 1.4e-3, 0.9e-3), ({"AUX": 3.3}, 1.2e-3, 1.3e-3), ({"MAIN": 5.0}, 1.0e-3, 1.7e-3),
    ({"MAIN": 5.0, "AUX": 3.3}, 1.0e-3, 1.7e-3)])
def test_cold_start_follows_the_typical_delay_and_rise(inputs, delay, rise):
    """SLVSFG1A section 6.6, with its test load of 100 ohm and 10 uF."""
    sources = [pwl(net, (0, 0.0), (EVENT, 0.0), (EVENT + 1e-6, inputs.get(net, 0.0))) for net in ("MAIN", "AUX")]
    bench = {"duration_s": 6e-3, "step_s": 5e-5, "sources": sources, "loads": [resistive(100.0)]}
    waves = simulate(circuit(bench, [("C1", "10uF", "RAIL", "GND"), *PRIORITY], mode="MAIN"))
    final = waves["rail"][-1]
    tenth, ninety = (waves.crossing("rail", share * final) for share in (0.1, 0.9))
    assert tenth - EVENT == pytest.approx(delay, rel=0.05)
    assert ninety - tenth == pytest.approx(rise, rel=0.05)
    assert waves.order() == ["", "main" if "MAIN" in inputs else "aux"]
    assert max(waves["main-current"] + waves["aux-current"]) < 0.1


@pytest.mark.parametrize(("outage_s", "restart_s"), [(3e-4, 8e-6), (4e-3, 1.0e-3)])
def test_soft_start_returns_only_after_the_rail_has_dropped_below_1_v(outage_s, restart_s):
    """SLVSFG1A section 7.3.2. The rail decays with 0.47 ms, so 0.3 ms leave it at 2.6 V and 4 ms empty it."""
    off, on = EVENT, EVENT + outage_s
    gone = pwl("MAIN", (0, 5.0), (off, 5.0), (off + 1e-6, 0.0), (on, 0.0), (on + 1e-6, 5.0), ohms=0.01)
    waves = priority(gone, aux(0.0), duration_s=on + 4e-3)
    returned = waves.crossing("rail", 0.1 * 5.0 if outage_s > 1e-3 else 0.9 * 5.0, on)
    assert returned - on == pytest.approx(restart_s, rel=0.05, abs=1.5e-5)
    assert waves["rail"][-1] == pytest.approx(divided(5.0, 0.01), abs=1e-2)


@pytest.mark.parametrize(("ripple_v", "moves"), [(0.003, False), (0.010, True)])
def test_only_ripple_beyond_the_hysteresis_moves_the_load(ripple_v, moves):
    """PR1 rests 0.5 mV above its threshold; the model needs 4 mV below that to let go."""
    select = {"id": "select", "net": "SELECT", "kind": "sine", "value": 1.0005, "amplitude": ripple_v, "frequency_hz": 20e3}
    waves = manual(select, dc("MAIN", 3.3), dc("AUX", 3.3), duration_s=1e-3)
    cycles = 20
    assert waves.order() == ["main", "", *["aux", "", "main", ""] * cycles][:len(waves.order())]
    assert len(waves.order()) == (4 * cycles if moves else 1)


def test_ripple_faster_than_the_delay_starves_the_rail():
    """Each selection restarts the delay, so a path chosen for less than 6.2 us never conducts.

    A sine has no corners that the solver would stop at, so the bench step has to resolve it.
    """
    select = {"id": "select", "net": "SELECT", "kind": "sine", "value": 1.0005, "amplitude": 0.01, "frequency_hz": 1e5}
    waves = manual(select, dc("MAIN", 3.3), dc("AUX", 3.3), duration_s=5e-4, step_s=5e-7)
    assert waves.order() == ["main", ""]
    assert waves["rail"][-1] == pytest.approx(3.3 * math.exp(-5e-4 / (47e-6 * LOAD_OHM)), rel=0.02)


def test_overload_is_limited_by_resistance_alone():
    """4.4 A exceeds the 2.5 A rating. The part would heat up and shut down; the model says it does not."""
    waves = priority(main(), aux(), load=resistive(1.0))
    assert waves.order() == ["main"]
    assert waves["main-current"][-1] == pytest.approx(5.0 / (1.0 + SOURCE_OHM + ON_RESISTANCE), rel=1e-3)


def test_externally_raised_rail_is_disconnected_and_reconnected():
    """SLVSFG1A section 7.3.4: off at 42 mV above the input, on again at 17 mV."""
    rail = pwl("RAIL", (0, 3.25), (1e-3, 3.25), (2e-3, 3.40), (3e-3, 3.40), (4e-3, 3.25))
    waves = manual(dc("SELECT", 2.0), dc("MAIN", 3.3), dc("AUX", 0.0), rail, load=resistive(1e4), duration_s=5e-3)
    assert waves.order() == ["main", "", "main"]
    (_, _, opened), (_, _, closed), _ = waves.supplies()
    opening = opened - 0.5e-6
    assert waves.at("rail", opening) - waves.at("main", opening) == pytest.approx(0.042, abs=1e-3)
    released = closed - 6.2e-6
    assert waves.at("rail", released) - waves.at("main", released) == pytest.approx(0.017, abs=1e-3)
    assert min(waves["main-current"]) == pytest.approx(-0.042 / ON_RESISTANCE, rel=0.05)


HELD_ABOVE_V = 0.03  # Between the release level of 17 mV and the blocking level of 42 mV.


def test_conducting_path_feeds_its_input_from_a_rail_held_between_the_thresholds():
    rail = pwl("RAIL", (0, 3.25), (EVENT, 3.25), (EVENT + 1e-6, 3.3 + HELD_ABOVE_V))
    waves = manual(dc("SELECT", 2.0), dc("MAIN", 3.3), dc("AUX", 0.0), rail, load=resistive(1e4))
    assert waves.order(EVENT + 5e-6) == ["main"]
    assert waves["main-current"][-1] == pytest.approx(-HELD_ABOVE_V / (ON_RESISTANCE + 2e-3), rel=0.02)


def test_open_path_never_connects_to_a_rail_held_between_the_thresholds():
    """The rail is never 42 mV above the input, which is present all along and selected later."""
    select = pwl("SELECT", (0, 2.0), (EVENT, 2.0), (EVENT + 1e-6, 0.0))
    waves = manual(select, dc("MAIN", 0.0), dc("AUX", 3.3), dc("RAIL", 3.3 + HELD_ABOVE_V), load=resistive(1e4))
    assert waves.order() == [""]


@pytest.mark.parametrize(("rebound_v", "connects"), [(0.03, True), (0.04, True), (0.05, False)])
def test_once_released_only_the_blocking_level_stops_a_turn_on(rebound_v, connects):
    """The rail is held 30 mV above a selected input from time zero, dips to 10 mV for part of the delay and rebounds.

    Held just below the blocking level, it then feeds 1 A into that input for as long as it lasts.
    """
    dip = [(0, 0.03), (EVENT, 0.03), (EVENT + 1e-7, 0.01), (EVENT + 2e-6, 0.01), (EVENT + 2.1e-6, rebound_v)]
    rail = pwl("RAIL", *((time, 3.3 + above) for time, above in dip))
    waves = manual(dc("SELECT", 0.0), dc("MAIN", 0.0), dc("AUX", 3.3), rail, load=resistive(1e4))
    assert waves.order() == (["", "aux"] if connects else [""])
    if connects:
        assert waves.unpowered()[0] - EVENT == pytest.approx(6.2e-6, abs=0.2e-6)
        assert waves["aux-current"][-1] == pytest.approx(-rebound_v / (ON_RESISTANCE + 2e-3), rel=0.02)


def test_higher_input_wins_with_the_declared_margins():
    """MODE and PR1 low. IN2 takes over 200 mV above IN1 and gives way 100 mV below it."""
    sweep = pwl("AUX", (0, 3.0), (1e-3, 3.0), (3e-3, 4.0), (5e-3, 3.0))
    waves = manual(dc("SELECT", 0.0), dc("MAIN", 3.3), sweep, load=resistive(330.0), mode=0.0, duration_s=6e-3)
    assert waves.order() == ["main", "", "aux", "", "main"]
    first_break, second_break = (waves.supplies()[index][2] for index in (0, 2))
    assert waves.at("aux", first_break) - waves.at("main", first_break) == pytest.approx(0.2, abs=4e-3)
    assert waves.at("aux", second_break) - waves.at("main", second_break) == pytest.approx(-0.1, abs=4e-3)


def test_disabled_multiplexer_isolates_both_inputs():
    waves = manual(pwl("SELECT", (0, 0.0), (EVENT, 0.0), (EVENT + 1e-6, 3.0)), mode=0.0)
    assert waves.order() == ["main", ""]
    assert waves["rail"][-1] < 2e-3


def test_constant_current_load_survives_the_gap_with_enough_storage():
    """The same event passes or fails a 3.0 V limit depending on the storage, which an ideal mux would hide."""
    lows = {}
    for storage in ("4.7uF", "47uF"):
        select = pwl("SELECT", (0, 2.0), (EVENT, 2.0), (EVENT + 1e-6, 0.0))
        bench = {"duration_s": 3e-3, "step_s": 5e-5, "loads": [drawing(0.5)],
                 "sources": [select, dc("MODE", 3.0), dc("MAIN", 3.3), dc("AUX", 3.3)]}
        lows[storage] = simulate(circuit(bench, [("C1", storage, "RAIL", "GND")])).lowest("rail")
    assert lows["4.7uF"] < 3.0 < lows["47uF"]
