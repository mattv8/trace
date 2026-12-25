"""Threshold crossings and logic readings of sampled waveforms, against closed forms."""

import math

import pytest

from tracecad.sim.firmware.levels import (
    Visit,
    band_visits,
    crossings,
    eager,
    settled,
    spans,
)

TAU = 1e-3


def charging(step, stop=5e-3):
    times = [index * step for index in range(round(stop / step) + 1)]
    return times, [1 - math.exp(-time / TAU) for time in times]


@pytest.mark.parametrize("step", [1e-4, 5e-5, 1e-5])
def test_crossing_error_is_inside_its_bound_and_below_the_chord_error(step):
    times, values = charging(step)
    level = 0.63
    exact = -TAU * math.log(1 - level)
    (crossing,) = crossings(times, [value - level for value in values])
    assert crossing.rising
    assert crossing.before_s < exact < crossing.after_s
    assert abs(crossing.time_s - exact) <= crossing.error_s
    # A straight chord across an exponential is wrong by up to step² / (8 tau).
    assert crossing.error_s < 2 * step / TAU * step**2 / (8 * TAU)


def test_a_crossing_does_not_move_when_a_later_event_shortens_its_step():
    step = 1e-4
    times, values = charging(step)
    level = 0.63
    (coarse,) = crossings(times, [value - level for value in values])
    cut = coarse.time_s + 2e-6
    index = next(i for i, time in enumerate(times) if time > cut)
    times[index:index] = [cut]
    values[index:index] = [1 - math.exp(-cut / TAU)]
    (cut_short,) = crossings(times, [value - level for value in values])
    assert abs(cut_short.time_s - coarse.time_s) < 0.1 * step**2 / (8 * TAU)


def test_a_corner_beside_the_step_does_not_bend_the_crossing():
    times = [0.0, 1.0, 2.0, 3.0, 4.0]
    (crossing,) = crossings(times, [-5.0, -5.0, 3.0, 3.0, 3.0])
    assert crossing.time_s == pytest.approx(1.625)
    assert crossing.error_s > 0


def test_a_jump_can_be_anywhere_inside_its_step():
    """Between two flat sides, interpolation says nothing about the time of a jump."""
    times = [0.0, 1.0, 2.0, 2.5, 3.0]
    (crossing,) = crossings(times, [-1.0, -1.01, 3.0, 3.01, 3.02])
    assert (crossing.before_s, crossing.after_s) == (1.0, 2.0)
    assert crossing.error_s == max(crossing.time_s - 1.0, 2.0 - crossing.time_s)


def test_a_steep_ramp_that_begins_beside_the_step_is_not_a_jump():
    (crossing,) = crossings([0.0, 1.0, 2.0, 3.0], [-1.0, -1.0, 1.0, 3.0])
    assert crossing.error_s < 0.5


def test_bound_never_exceeds_the_solver_step_that_contains_the_crossing():
    times, values = [0.0, 1.0, 1.001, 2.0], [-1.0, -1.0, 1.0, 1.0]
    (crossing,) = crossings(times, values)
    assert (crossing.before_s, crossing.after_s) == (1.0, 1.001)
    assert crossing.error_s <= 0.001
    assert crossing.time_s == pytest.approx(1.0005)


def test_crossings_alternate_and_touching_the_level_is_not_a_crossing():
    times = [0.0, 1.0, 2.0, 3.0, 4.0]
    assert [c.rising for c in crossings(times, [-1.0, 1.0, -1.0, 0.0, -1.0])] == [True, False]
    assert crossings(times, [0.0] * 5) == []


def triangle(points):
    """Piecewise linear, so linear interpolation is exact."""
    times = [time for time, _ in points]
    return times, [value for _, value in points]


def read(machine, times, values, low, high):
    initial, changes = machine(times, [v - low for v in values], [v - high for v in values])
    return initial, [(round(change.crossing.time_s, 9), change.value) for change in changes]


def test_settled_reading_switches_on_leaving_the_band():
    times, values = triangle([(0, 0.0), (10, 10.0), (20, 0.0)])
    assert read(settled, times, values, 2, 8) == (0, [(8, 1), (18, 0)])


def test_eager_reading_switches_on_entering_the_band():
    times, values = triangle([(0, 0.0), (10, 10.0), (20, 0.0)])
    assert read(eager, times, values, 2, 8) == (0, [(2, 1), (12, 0)])


def test_a_runt_is_a_pulse_for_the_eager_reading_only():
    times, values = triangle([(0, 0.0), (5, 5.0), (10, 0.0)])
    assert read(settled, times, values, 2, 8) == (0, [])
    assert read(eager, times, values, 2, 8) == (0, [(2, 1), (8, 0)])
    times, values = triangle([(0, 10.0), (5, 5.0), (10, 10.0)])
    assert read(settled, times, values, 2, 8) == (1, [])
    assert read(eager, times, values, 2, 8) == (1, [(2, 0), (8, 1)])


def test_a_level_inside_the_band_at_the_start_is_read_both_ways():
    times, values = triangle([(0, 5.0), (10, 5.0), (20, 15.0)])
    assert read(settled, times, values, 2, 8) == (0, [(13, 1)])
    assert read(eager, times, values, 2, 8) == (1, [])


@pytest.mark.parametrize("reading, level, changes", [
    (settled, 0, [(13, 1, False)]), (settled, 1, [(6, 1, True)]),
    (eager, 0, [(0.4, 1, False), (6, 0, True), (13, 1, False)]), (eager, 1, [(0.4, 1, False)])])
def test_level_that_is_set_holds_until_the_net_leaves_the_band_the_other_way(reading, level, changes):
    times, values = triangle([(0, 0.0), (1, 5.0), (10, 5.0), (20, 15.0)])
    initial, found = reading(times, [v - 2 for v in values], [v - 8 for v in values], [(6.0, level)])
    assert initial == 0
    assert [(pytest.approx(change.crossing.time_s), change.value, change.was_set) for change in found] == changes


def test_level_that_is_set_at_the_beginning_is_the_first_one():
    times, values = triangle([(0, 5.0), (10, 5.0), (20, 15.0)])
    margins = [v - 2 for v in values], [v - 8 for v in values]
    assert [settled(times, *margins, [(0.0, level)])[0] for level in (0, 1)] == [0, 1]
    assert settled(times, *margins, [(0.0, 1)])[1] == []


def test_one_solver_step_across_the_whole_band_switches_once():
    times, values = triangle([(0, 0.0), (1, 10.0), (2, 0.0)])
    assert read(settled, times, values, 2, 8) == (0, [(0.8, 1), (1.8, 0)])
    assert read(eager, times, values, 2, 8) == (0, [(0.2, 1), (1.2, 0)])


def test_equal_levels_make_both_readings_a_plain_comparator():
    times, values = triangle([(0, 0.0), (10, 10.0), (20, 0.0)])
    assert read(settled, times, values, 5, 5) == read(eager, times, values, 5, 5) == (0, [(5, 1), (15, 0)])


def test_band_visits_say_which_way_the_input_can_switch():
    """Up, down, up again, a dip that returns, and one that the run ends in."""
    times, values = triangle([(0, 0.0), (10, 10.0), (20, 0.0), (30, 10.0), (35, 5.0), (40, 10.0), (46, 4.0)])
    visits = band_visits(times, [v - 2 for v in values], [v - 8 for v in values], 0.0)
    assert [(round(v.start_s, 9), round(v.end_s, 9), v.entered, v.left, v.turns) for v in visits] == [
        (2, 8, 0, 1, False), (12, 18, 1, 0, False), (22, 28, 0, 1, False), (32, 38, 1, 1, True), (42, 46, 1, None, False)]
    assert [v.directions for v in visits if not v.turns] == [("rising",), ("falling",), ("rising",), ("falling",)]


@pytest.mark.parametrize("points, turns", [
    ([(0, 0.0), (5, 5.0), (10, 0.0)], True),  # Half a pulse.
    ([(0, 0.0), (10, 6.8), (14, 3.8), (20, 10.0)], True),  # A ripple on the way up.
    ([(0, 10.0), (6, 4.97), (6.1, 5.0), (12, 0.0)], False),  # One of 30 mV.
    ([(0, 10.0), (6, 4.95), (6.1, 5.0), (12, 0.0)], True),  # One of 50 mV.
    ([(0, 0.0), (5, 2.03), (10, 0.0)], False),  # It only touches the range.
    ([(0, 0.0), (10, 5.0), (20, 4.0)], True)])  # The run ends on the way back.
def test_band_visit_turns_around_if_the_net_goes_both_ways_by_more_than_the_solver_error(points, turns):
    times, values = triangle(points)
    (visit,) = band_visits(times, [v - 2 for v in values], [v - 8 for v in values], 0.04)
    assert visit.turns is turns


@pytest.mark.parametrize("entered, left, directions", [
    (None, 1, ("rising",)), (None, 0, ("falling", "rising")), (None, None, ("falling", "rising")),
    (0, None, ("rising",)), (1, None, ("falling",)), (0, 0, ()), (1, 1, ())])
def test_input_that_starts_or_ends_between_the_levels_can_have_either_value(entered, left, directions):
    """Whether it reads high at first depends on where it rises."""
    assert Visit(0.0, 1.0, entered, left, turns=False).directions == directions


def test_band_visit_open_at_the_start():
    times, values = triangle([(0, 5.0), (10, 10.0)])
    (visit,) = band_visits(times, [v - 2 for v in values], [v - 8 for v in values], 0.0)
    assert visit == Visit(0, pytest.approx(6), None, 1, turns=False)


def test_spans_return_the_times_above():
    times, values = triangle([(0, 0.0), (10, 10.0), (20, 0.0), (30, 4.0)])
    found = spans(times, [v - 3 for v in values])
    assert [(s.start_s, pytest.approx(s.end_s)) for s in found] == [(3, 17), (27.5, 30)]
