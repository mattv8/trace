"""Random circuits around the two-input supply switch against physics and the rules of docs/power-mux.md.

The oracle in mux_campaign.py knows the guide and the declared parameters, not the model. TRACE_MUX_CAMPAIGN multiplies
the number of random circuits, for example 20 for a run of some minutes.
"""

import os
import random
import shutil
from dataclasses import replace

import mux_campaign
import pytest
from mux_campaign import (
    DEFAULTS,
    EDGES,
    RULES,
    Circuit,
    change_trouble,
    confirmed_lift,
    nothing_moves,
    physics,
    published_delay,
    random_change,
    random_rest,
    random_storm,
    rest_trouble,
    rests,
    reverse_levels,
    round_start,
    rule_at_every_sample,
    rule_trouble,
    solve,
    start_at,
)

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")

TIMES = max(1, int(os.environ.get("TRACE_MUX_CAMPAIGN", "1")))
SETTINGS = [{"method": method, **({"reltol": reltol} if reltol else {})} for method in ("trap", "gear") for reltol in (1e-2, None, 1e-6)]
SELECTS_IN2 = ((0.0, 2.0), (1e-4, 2.0), (1.01e-4, 0.0))


# Starts at rest

@pytest.mark.parametrize("circuit", [
    Circuit((3.3, 3.3), (1e-3, 1e-3), 1e-5, load_ohm=50.0, duration_s=3.9e-3, step_s=2e-5),
    Circuit((3.66, 3.79), (2.0, 0.26), 1e-6, load_a=1.0, duration_s=3.9e-3, step_s=2e-5),
    Circuit((1.70, 1.63), (1.2, 0.05), 1e-6, load_ohm=10.0, duration_s=3.9e-3, step_s=2e-5),
], ids=["equal inputs", "no input can keep it", "one of two weak inputs can keep it"])
def test_a_start_at_rest_lasts_or_is_refused(circuit):
    assert not list(rest_trouble(circuit))


def test_the_oracle_knows_what_can_last():
    """By hand: 3.79 V less 0.26 V stands more than 0.1 V below the open IN1, and IN1 at 1.66 V stands far below the open IN2."""
    assert rests(Circuit((3.66, 3.79), (2.0, 0.26), 1e-6, load_a=1.0)) == ([], [])
    [only], _ = rests(Circuit((1.70, 1.63), (1.2, 0.05), 1e-6, load_ohm=10.0))
    assert (only.feeds, round(only.out, 4)) == (2, 1.6155)
    assert [state.feeds for state in rests(Circuit((3.3, 3.3), (1e-3, 1e-3), 1e-5, load_ohm=50.0))[0]] == [1, 2]
    assert [state.feeds for state in rests(Circuit((1.2, 1.1), (1e-3, 1e-3), 1e-5, load_ohm=50.0))[0]] == [0]


@pytest.mark.parametrize("volt, mode, pr1, feeds", [
    (3.3, 0.35, 2.0, 0), (3.3, 0.36, 2.0, 1), (3.3, 0.35, 0.996, 1), (3.3, 0.0, 1.0, 0),  # MODE low: the higher input, or off with PR1 high.
    (3.3, 3.3, 1.0, 1), (3.3, 3.3, 0.997, 1), (3.3, 3.3, 0.996, 2),  # MODE high: PR1 selects.
    (1.55, 3.3, 2.0, 0), (1.56, 3.3, 2.0, 1),  # The lockout.
])
def test_a_level_exactly_at_a_threshold_has_passed_it(volt, mode, pr1, feeds):
    """Between two thresholds a level counts as above the upper one."""
    wave = solve(Circuit((volt, 3.0), (1e-3, 1e-3), 1e-6, load_ohm=1e5, mode=mode, pr1=pr1, duration_s=1e-4, step_s=1e-5))
    assert all(out == pytest.approx([0.0, volt, 3.0][feeds], abs=1e-5) for out in wave.out)


@pytest.mark.parametrize("edge", EDGES)
def test_a_start_exactly_at_a_threshold_lasts(edge):
    """Or a billionth of it to either side."""
    moving = {(offset, seed): trouble for offset in (0.0, 1e-9, -1e-9) for seed in range(TIMES)
              if (trouble := list(nothing_moves(start_at(edge, offset, random.Random(f"{edge} {seed}")))))}
    assert not moving


def test_starts_with_round_numbers_last():
    assert not failing(round_start, nothing_moves, 15 * TIMES)


def test_random_circuits_at_rest_stay_there():
    assert not failing(random_rest, rest_trouble, 15 * TIMES)


# Physics of a change

@pytest.mark.parametrize("settings", SETTINGS, ids=str)
@pytest.mark.parametrize("ohm, farad", [(1e-3, 47e-6), (5e-2, 1e-5)])
def test_a_transfer_to_a_higher_input_feeds_hardly_anything_back(ohm, farad, settings):
    """No current at all would be right. An error of the solver may be left, but not the 0.36 A and 15 mV that the model once showed here."""
    circuit = Circuit((3.0, 3.3), (ohm, ohm), farad, load_ohm=100.0, mode=3.3, pr1=SELECTS_IN2, duration_s=5e-4, step_s=1e-5, solver=settings)
    wave = solve(circuit)
    assert -min(wave.currents[1]) < 0.05 and max(wave.out) < 3.3 + 2e-3
    assert not list(rule_at_every_sample(circuit, wave))


@pytest.mark.parametrize("settings", SETTINGS, ids=str)
def test_a_rail_that_starts_above_its_input_does_feed_back(settings):
    """The counter-check: 10 mV more than the input are less than both reverse levels, so the current has to flow."""
    circuit = Circuit((3.3, 0.0), (1e-3, 1.0), 47e-6, load_ohm=100.0, mode=3.3, pr1=3.3, duration_s=5e-4, step_s=1e-5, solver=settings, initial_v={"OUT": 3.31})
    wave = solve(circuit)
    assert -0.25 < min(wave.currents[0]) < -0.15 and not list(physics(circuit, wave))


@pytest.mark.parametrize("settings", SETTINGS, ids=str)
def test_a_real_lift_stays_with_finer_steps(settings):
    """Something else holds the output 10 mV above the only input. The oracle is not told, so it has to object."""
    circuit = Circuit((3.3, 0.0), (1e-3, 1.0), 1e-6, load_ohm=100.0, mode=3.3, pr1=3.3, held=(3.31, 1e-3), duration_s=1e-4, step_s=1e-5, solver=settings)
    assert len(list(confirmed_lift(circuit, solve(circuit)))) == 1


@pytest.mark.parametrize("make", [random_change, random_storm])
def test_random_changes_obey_physics_and_the_declared_rule(make):
    assert not failing(make, change_trouble, 15 * TIMES)


# The declared rule

@pytest.mark.parametrize("rule", RULES, ids=lambda rule: rule.__name__)
def test_declared_levels_and_times_hold_at_random_values(rule):
    found = {seed: trouble for seed in range(2 * TIMES) if (trouble := list(rule_trouble(rule, seed)))}
    assert not found


@pytest.mark.parametrize("name, factor, rule", [
    ("priority_reference", 1.002, "pr1_levels"), ("uvlo", 0.998, "lockout_levels"), ("uvlo", 1.002, "return_level"), ("mode_low", 1.002, "mode_levels"),
    ("input1_margin", 0.998, "margin_levels"), ("input2_margin", 1.002, "margin_levels"), ("reverse_blocking", 1.002, "reverse_levels"),
    ("input2_margin", 2.0, "remembered_choice"), ("restart_voltage", 0.998, "restart_levels"), ("switchover_delay", 1.02, "transfer_times"), ("switchover_delay", 1.02, "interrupted_times"),
    ("reverse_response", 1.02, "reverse_times"), ("startup_rise", 1.1, "cold_start_times"), ("on_resistance", 0.99, "held_starts"),
])
def test_the_oracle_notices_a_part_that_differs_from_its_declaration(monkeypatch, name, factor, rule):
    falsify(monkeypatch, name, factor)
    assert list(rule_trouble(next(known for known in RULES if known.__name__ == rule), 0))


@pytest.mark.parametrize("factor", [0.97, 1.03])
def test_the_oracle_notices_a_wrong_delay_in_any_run(monkeypatch, factor):
    falsify(monkeypatch, "switchover_delay", factor)
    assert failing(random_storm, change_trouble, 10)


@pytest.mark.parametrize("blocking", [0.042, 0.5, 5.0])
def test_a_tiny_release_level_holds_beside_a_large_blocking_level(blocking):
    [measured] = [item for item in reverse_levels(random.Random("fixed"), {"reverse_blocking": blocking, "reverse_release": 1e-4}) if "release" in item.name]
    assert measured.trouble is None


@pytest.mark.parametrize("volt", [1.8, 3.3, 5.0])
def test_the_real_part_keeps_its_published_delays(volt):
    assert [published_delay(volt, {"method": method}).trouble for method in ("trap", "gear")] == [None, None]


def test_the_table_of_the_guide_is_the_one_of_the_model():
    from tracecad.sim import models

    assert models.inspect("power_mux")["parameters"] == pytest.approx(DEFAULTS, rel=1e-9, abs=0)


def falsify(monkeypatch, name, factor):
    """From now on the part has another value than the oracle believes."""
    monkeypatch.setattr(mux_campaign, "solve", lambda circuit: solve(replace(circuit, declared=circuit.declared | {name: circuit.parameters[name] * factor})))


def failing(make, trouble, number):
    """The first circuits that contradict the oracle, with what is wrong."""
    found = {}
    for seed in range(number):
        circuit = make(random.Random(f"{make.__name__} {seed}"))
        if texts := list(trouble(circuit)):
            found[seed] = (circuit, texts)
            if len(found) == 3:
                break
    return found
