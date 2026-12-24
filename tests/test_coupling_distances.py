"""Whether every distance on which a closed loop rests is larger than its error."""

from itertools import accumulate, groupby, pairwise
from random import Random

import pytest
from coupling_fixtures import EXACT_LEVELS, ExactCircuit, ScriptedGuest, coupling

from tracecad.sim.firmware.chip import ChipBoundary, Waveforms
from tracecad.sim.firmware.corner import Setup
from tracecad.sim.firmware.couple import couple_corners
from tracecad.sim.firmware.distances import Errors, _within, shown_errors, too_small
from tracecad.sim.firmware.history import PadChange
from tracecad.sim.firmware.variants import Change

US, VDD = 1e-6, 3.3
HORIZON_S, PAST_S = 500 * US, 505 * US
WIDE = {"low": {"supply_fraction": 0.25}, "high": {"supply_fraction": 0.75}, "rising": {"supply_fraction": 0.5}, "falling": {"supply_fraction": 0.5}}
FIRST, SECOND, OTHER = Change("gpio34", 0), Change("gpio34", 1), Change("gpio35", 0)


def known(unseen_us=1.0, unknown_us=1.0, first=0.0, second=0.0, other=0.0):
    """The finer loop has the first two changes of GPIO34 and the first one of GPIO35, this much later."""
    return Errors(unseen_us * US, max(unseen_us, unknown_us) * US, {FIRST: first * US, SECOND: second * US, OTHER: other * US})


def chip(levels=EXACT_LEVELS, **changes):
    return coupling(**{"pins": [{"gpio": 34, "pad": "9", "input": levels}, {"gpio": 35, "pad": "10", "input": levels},
                                {"gpio": 18, "pad": "30", "output": {"high_ohm": 30.0, "low_ohm": 20.0}}], "shortest_pulse_s": 3 * US, **changes})


def line(*points, start=0.0):
    """A net through these points, in microseconds and shares of the supply, that rests at the last one."""
    corners = [(0.0, start), *points]
    return [(at_us * US, share * VDD) for at_us, share in [*corners, (600, corners[-1][1])]]


def steps(*at_us, start=0.0):
    """A net that goes from one rail to the other at each of these times."""
    points, level = [], start
    for at in at_us:
        points += [(at, level), (at + 1e-3, 1 - level)]
        level = 1 - level
    return line(*points, start=start)


def seen(first, second=None, *, error_v=0.0, declared=None):
    """What the boundary sees of these nets on GPIO34 and GPIO35, with a sample at every corner and every microsecond."""
    declared, nets = declared or chip(), {34: first, 35: second or line()}
    times = sorted({time for net in nets.values() for time, _ in net if time <= PAST_S} | {index * US for index in range(506)})

    def value(net, time):
        (before_s, before), (after_s, after) = next((a, b) for a, b in pairwise(net) if a[0] <= time <= b[0])
        return before + (after - before) * (time - before_s) / (after_s - before_s) if after_s > before_s else after

    boundary = ChipBoundary(declared, HORIZON_S)
    return boundary, boundary.observe(Waveforms(times, [VDD] * len(times), None, {
        gpio: [value(net, time) for time in times] for gpio, net in nets.items()}, error_v))


def texts(found, errors=None, acts_us=None):
    acts_s = None if acts_us is None else [at * US for at in acts_us]
    return [doubt.text for doubt in too_small(*found, errors or known(), 1 * US, acts_s)]


def test_true_time_of_a_change_is_where_the_finer_loop_points_to():
    errors = known(1.5, 260.5, first=200, second=-3)
    assert (errors.shown(FIRST), errors.around(FIRST)) == (pytest.approx(200 * US), 1.5 * US)
    missing = Change("gpio35", 7)
    assert (errors.shown(missing), errors.around(missing)) == (0.0, 260.5 * US)


def test_shown_errors_are_those_of_the_same_changes_in_all_three_loops():
    """Steps that are four times shorter keep a quarter of the error and show the rest. The loop itself runs 40 us later."""
    (_, nominal), (_, finer), (_, loop) = seen(steps(100, 200)), seen(steps(101.5, 200, 300)), seen(steps(140, 240, 340))
    assert shown_errors(loop, nominal, finer, 4) == {FIRST: pytest.approx(2 * US), SECOND: pytest.approx(0, abs=1e-12)}


@pytest.mark.parametrize("apart_us, errors, clear", [
    (2.7, {}, True), (2.7, {"unseen_us": 1.5}, False),
    (2.7, {"other": -1.2}, False), (2.7, {"first": 0.6, "other": -0.6}, False),  # Each less than the tolerance.
    (2.7, {"first": 3.5, "other": 3.5}, True), (2.7, {"first": -3.5}, True)])  # Together, and apart from each other.
def test_order_that_nobody_tried_must_be_clear(apart_us, errors, clear):
    found = texts(seen(steps(100), steps(100 + apart_us)), known(**errors))
    assert ["nobody tried the other order" in text for text in found] == [True] * (not clear), found


def test_order_that_was_tried_needs_no_distance():
    """Within twice the tolerance the search tries both, so the pair is among the open facts."""
    boundary, view = seen(steps(100), steps(101.5))
    assert len(view.uncertain) == 1
    assert texts((boundary, view), known(1.9, 1.9)) == []


@pytest.mark.parametrize("long_us, errors, clear", [
    (3, {}, True), (3, {"unseen_us": 1.6}, False), (3, {"second": -1.1}, False), (3, {"first": -1.1}, True), (3, {"first": 3.5, "second": 3.5}, True)])
def test_pulse_must_be_longer_than_the_error_of_its_length(long_us, errors, clear):
    found = texts(seen(steps(100, 100 + long_us)), known(**errors))
    assert ["changes and returns within 3 µs" in text for text in found] == [True] * (not clear), found


@pytest.mark.parametrize("errors, clear", [
    ({"unknown_us": 4.9}, True), ({"unknown_us": 5.1}, False), ({"unknown_us": 3.9, "first": -3.9}, True), ({"unknown_us": 4.1, "first": -4.1}, False)])
def test_loop_must_go_on_after_the_end_for_longer_than_any_error(errors, clear):
    """What truly comes before the end of the run has to be in the loop. A change can be off by what the finer loop shows, and by
    what nobody sees as well."""
    found = texts(seen(steps(300)), known(**errors))
    assert ["the run looks only 5 µs past its end" in text for text in found] == [True] * (not clear), found


@pytest.mark.parametrize("net, close", [
    (line((100, 1), (110, 0.7503), start=1), True),  # Rests 1 mV above the level from which on every chip reads high.
    (line((100, 1), (110, 0.753), start=1), False), (line((100, 0), (110, 0.2497)), True),
    (line((100, 1), (110, 0.2497), start=1), True),  # Hardly gets below the low level at all.
    (line((100, 0), (110, 0.2497), (120, 0)), True), (line((100, 0), (110, 0.24), (120, 0)), False),  # Turns back.
    (line((100, 0), (110, 1), (200, 1), (210, 0)), False)])  # Passes both levels each time.
def test_net_must_not_come_closer_to_a_level_than_the_solver_can_tell(net, close):
    """The solver can be 3.3 mV off, a thousandth of the supply."""
    found = texts(seen(net, error_v=3.3e-3, declared=chip(WIDE)))
    assert bool(found) is close, found
    assert all("mV. That is known to 3.3 mV" in text or "beyond it. That is known to" in text for text in found)


@pytest.mark.parametrize("net, acts_us, close", [
    (line((100, 0), (110, 0.24), (120, 0)), (100, 110), True),  # Still charging when it is stopped. In 2 us more it gets to 0.288.
    (line((100, 0), (110, 0.19), (120, 0)), (100, 110), False),
    (line((100, 0), (110, 0.24), (200, 0.24), (210, 0)), (100, 110, 200), True),  # Let go there, and discharged later.
    (line((100, 0), (110, 0.26), (120, 0)), (100, 110), True),  # Beyond the level by less than 2 us of charge.
    (line((100, 0), (110, 0.32), (120, 0)), (100, 110), False),
    (line((100, 0), (100.001, 0.2), (110, 0.2), (110.001, 0)), (100, 110), False),  # A step has nothing left to move.
    (line((100, 0), (100.001, 0.3), (110, 0.3), (110.001, 0)), (100, 110), False),
    (line((100, 0), (103, 0.3), (120, 0.3), (120.001, 0)), (101.5,), False),  # An act in the middle of an edge does not stop it.
    # Nor does it stop the next edge.
    (line((100, 0), (100.001, 0.3), (110, 0.3), (110.001, 0), (120, 0), (120.001, 0.3)), (100.5,), False),
    # One pad lifts the net 1 us after the other one has let go of it. Both together would reach the level.
    (line((100, 0), (100.001, 0.15), (110, 0.15), (110.001, 0), (111, 0), (111.001, 0.15), (120, 0.15), (120.001, 0)), (100, 110, 111, 120), True)])
def test_circuit_without_moved_solutions_needs_room_for_what_its_net_still_moves(net, acts_us, close):
    found = texts(seen(net, declared=chip(WIDE)), acts_us=acts_us)
    assert bool(found) is close, found


@pytest.mark.parametrize("net, lasts", [
    (line((100, 0), (100.1, 0.501), (140, 0.501), (140.1, 1)), "39.9"),  # Rests 3.3 mV beyond the level, and then goes on.
    (line((100, 0), (100.1, 0.499), (140, 0.499), (140.1, 1)), "39.9"),  # Or as much before it.
    (line((100, 0), (100.1, 0.51), (140, 0.51), (140.1, 1)), None),  # 33 mV beyond it is far enough.
    (line((100, 0), (300, 1)), None)])  # An even slope is as close to it for 2.4 us, but it never stops there.
def test_net_that_rests_on_its_way_through_a_level_may_pass_it_when_the_rest_begins_or_ends(net, lasts):
    """Found by the second campaign. The net goes through, so it does not turn back, and nothing else would tell."""
    found = [text for text in texts(seen(net, error_v=0.02)) if "on its way through it" in text]
    assert bool(found) is bool(lasts), found
    assert all(f"as nobody can tell for {lasts}" in text and "so it may pass it that much earlier" in text for text in found)


def test_stays_beside_a_level_are_those_of_a_dense_look_at_the_same_line():
    """Found in review: a line that began exactly on the edge seemed to leave with its first move inwards. Touching the edge, resting
    on it and turning on it all occur here, because the samples only have seven values."""
    draw = Random(5)
    for _ in range(5000):
        times = [*accumulate(draw.uniform(0.5, 3.0) for _ in range(draw.randint(2, 9)))]
        line_ = [draw.choice([-2.0, -1.0, -0.5, 0.0, 0.5, 1.0, 2.0]) for _ in times]
        dense = [(times[0], line_[0])]
        for (start_s, before), (end_s, after) in pairwise(zip(times, line_, strict=True)):
            dense += [(start_s + (end_s - start_s) * step / 16, before + (after - before) * step / 16) for step in range(1, 17)]
        seen_ = [(side, [time for time, _ in points]) for side, points in groupby(dense, key=lambda point: (point[1] > 1) - (point[1] < -1))]
        expected = [(moments, number > 0 and number + 1 < len(seen_) and seen_[number - 1][0] != seen_[number + 1][0])
                    for number, (side, moments) in enumerate(seen_) if side == 0 and len(moments) > 1]  # A single point only touches the edge.
        found = [(start_s, end_s, crosses) for start_s, end_s, crosses in _within(times, line_, 1.0) if end_s > start_s]
        assert len(found) == len(expected), (times, line_)
        for (start_s, end_s, crosses), (moments, on_other_side) in zip(found, expected, strict=True):
            assert (start_s, end_s) == (pytest.approx(moments[0], abs=3 / 16), pytest.approx(moments[-1], abs=3 / 16)), (times, line_)
            assert crosses == on_other_side, (times, line_)


@pytest.mark.parametrize("until_us, status", [(110, "inconclusive"), (502, "inconclusive"), (507, "closed")])
def test_moved_circuit_must_show_the_same_edges(until_us, status):
    """Found by the second campaign. GPIO18 is high for 10 us and charges the net of GPIO34 to 0.248 of the supply. With 2 us
    more it enters the range in which a chip may see an edge. What comes up to 5 us after the end may belong to the run."""
    def charged(drives):
        points, share, since, up = [], 0.0, 0.0, False
        for time, level in [*drives[18], (600 * US, None)]:
            reached = min(share + (time - since) / US * 0.0248, 1.0) if up else max(share - (time - since) / US * 0.0248, 0.0)
            points += [(time / US, reached)] if time else []
            share, since, up = reached, time, level == "1"
        return {"supply": [(0.0, VDD), (1.0, VDD)], 34: line(*points), 35: line()}

    declared = chip(WIDE)
    answer = [PadChange((until_us - 10) * 1000, 18, "1", "N"), PadChange(until_us * 1000, 18, "0", "N")]
    setup = Setup(declared, ScriptedGuest(declared, lambda _: answer), lambda variant: ExactCircuit(
        declared, HORIZON_S, charged, variant, checks=lambda _: [{"id": "always", "status": "pass"}]))
    (corner,) = couple_corners({"nominal": setup}, HORIZON_S)["corners"]
    assert corner["status"] == status, corner["reasons"]
    assert [reason["text"] for reason in corner["reasons"]] == [
        "gpio34 may see other edges, because times can be 1 µs off: they change if all pulses are longer"] * (status == "inconclusive")
