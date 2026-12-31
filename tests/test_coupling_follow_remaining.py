"""The finer loop must follow a shrinking remainder without relaxing its checks."""

import pytest
from coupling_fixtures import DRIVE, EXACT_LEVELS, ExactCircuit, ScriptedGuest, coupling
from test_coupling_loop import LIMITS, Exact, Inverter, level
from test_coupling_soundness import (
    LAST_MOMENT,
    OUTPUT,
    STEADY,
    US,
    always,
    answer_after,
    by,
    edge,
)

from tracecad.sim.firmware.corner import Setup
from tracecad.sim.firmware.couple import couple_corners
from tracecad.sim.firmware.history import Observation, PadChange
from tracecad.sim.firmware.loop import close, follow_remaining


def follow_case(*, second_us=100.13, rounds=50, hidden=False, deadline=None, close_pair=False):
    pins = [OUTPUT, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}]
    if close_pair:
        pins.append({"gpio": 35, "pad": "10", "input": EXACT_LEVELS})
    settings = coupling(pins=pins,
                        shortest_pulse_s=10 * US, step_ratio=2, budget={"solvers": 1, "rounds": rounds},
                        **(LAST_MOMENT if hidden else {}))
    horizon = 500 * US

    def circuit_for(variant):
        def lines(drives):
            answered = next((time for time, level in drives[18] if level == "1"), None)
            if not variant.refined or answered is None:
                crossing = 100.0
            elif answered < 110.05 * US:
                crossing = 100.09
            else:
                crossing = second_us
            line = edge(crossing * US)
            if hidden and variant.refined and answered is not None and answered >= 110.05 * US:
                line = [*line[:-1], (300 * US, 3.3), (300.0002 * US, 0),
                        (330 * US, 0), (330.0002 * US, 3.3), (1.0, 3.3)]
            found = {"supply": STEADY, 34: line}
            if close_pair:
                found[35] = edge(102.35 * US)
            if hidden:
                found["enable"] = edge(200 * US, 3.3, 0)
            return found

        return ExactCircuit(settings, horizon, lines, variant, samples=1000,
                            checks=by(deadline, gpio=18) if deadline else None)

    setup = Setup(settings, ScriptedGuest(settings, answer_after(10, gpio=18)), circuit_for)
    return couple_corners({"nominal": setup}, horizon)["corners"][0]


def test_finer_loop_follows_two_halving_rounds():
    corner = follow_case()
    assert corner["estimates"]["finer_left_s"] == 0


def test_following_the_remainder_can_resolve_order_doubt():
    corner = follow_case(close_pair=True)
    assert corner["status"] == "closed"
    assert corner["estimates"]["finer_left_s"] == 0


def test_remainder_that_does_not_halve_keeps_the_old_closure():
    corner = follow_case(second_us=100.17)
    assert corner["estimates"]["finer_left_s"] == pytest.approx(180e-9, rel=1e-6, abs=0)


def test_budget_exhaustion_keeps_the_old_closure():
    corner = follow_case(rounds=3)
    assert corner["estimates"]["finer_left_s"] == pytest.approx(80e-9, rel=1e-6, abs=0)
    assert not any("did not finish" in reason["text"] for reason in corner["reasons"])


def test_hidden_raw_pulse_keeps_the_old_allowance():
    corner = follow_case(hidden=True)
    assert corner["estimates"]["finer_left_s"] == pytest.approx(180e-9, rel=1e-6, abs=0)
    assert not any("following the remaining" in reason["text"] for reason in corner["reasons"])


def test_later_round_with_different_conclusion_is_inconclusive():
    corner = follow_case(deadline=110.12)
    assert corner["status"] == "inconclusive"
    assert any("another conclusion" in reason["text"] for reason in corner["reasons"])


def test_small_waver_is_not_followed_after_the_waver_stop():
    class Waver(Exact):
        def solve(self, run, inputs):
            at = next((event.at_ns for event in inputs if event.value), None)
            return Observation((level(0, 0), level({None: 100, 100: 95, 95: 97}[at], 1)))

    guest, circuit = Inverter(), Waver()
    closure = close(guest, circuit, LIMITS)
    assert closure.left_ns == 2
    assert follow_remaining(guest, circuit, LIMITS, closure, lambda circuit, trial: trial) is None


@pytest.mark.parametrize(("initial_us", "trial_us", "crossing_us"), [
    (499, 503, 100.09),
    (503, 499, 100.09),
    (503, 499, 100.17),
])
def test_finer_only_output_near_horizon_remains_inconclusive(initial_us, trial_us, crossing_us):
    pins = [OUTPUT, {"gpio": 19, "pad": "31", "output": DRIVE},
            {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}]
    settings = coupling(pins=pins, shortest_pulse_s=10 * US, step_ratio=2, budget={"solvers": 1})
    horizon = 500 * US

    def answer(inputs):
        rise = next((event.at_ns for event in inputs if event.channel == "gpio34" and event.value), None)
        if rise is None:
            return []
        pads = [PadChange(rise + 10_000, 18, "1", "N")]
        if rise >= 100_000:
            pads.append(PadChange(1000 * (initial_us if rise < 100_050 else trial_us), 19, "1", "N"))
        return pads

    def circuit_for(variant):
        def lines(drives):
            answered = next((time for time, level in drives[18] if level == "1"), None)
            if not variant.refined:
                crossing = 99.9
            elif answered is None:
                crossing = 100.0
            elif answered < 110.05 * US:
                crossing = 100.09
            else:
                crossing = crossing_us
            return {"supply": STEADY, 34: edge(crossing * US)}

        return ExactCircuit(settings, horizon, lines, variant, samples=1000, checks=always)

    corner = couple_corners({"nominal": Setup(settings, ScriptedGuest(settings, answer), circuit_for)}, horizon)["corners"][0]
    assert corner["status"] == "inconclusive"
    assert any("only the finer loop changes gpio19" in reason["text"] for reason in corner["reasons"])
    assert corner["estimates"]["finer_left_s"] == pytest.approx(180e-9, rel=1e-6, abs=0)
