"""A closed result must hold for every chip the datasheet allows and every order the solver leaves open.

The circuits here are exact polylines, so only the boundary and the verification are under test.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import pairwise, permutations
from random import Random
from threading import Event
from types import SimpleNamespace
from weakref import ref

import pytest
from coupling_fixtures import (
    DRIVE,
    EXACT_LEVELS,
    LEVELS,
    SUPPLY,
    ExactCircuit,
    ScriptedGuest,
    coupling,
    exact_loop,
    initial_block,
)

from tracecad.sim.firmware import margins
from tracecad.sim.firmware.chip import ChipBoundary
from tracecad.sim.firmware.command import in_one_line
from tracecad.sim.firmware.corner import CountedGuest, Loops, Setup, limits
from tracecad.sim.firmware.couple import couple_corners
from tracecad.sim.firmware.esp32_lab import DETECTOR_MV, decode_run, lab_script
from tracecad.sim.firmware.history import (
    Doubt,
    GuestRun,
    InputEvent,
    Observation,
    PadChange,
    Reset,
    first_difference,
)
from tracecad.sim.firmware.loop import GuestFailure, Inconsistent, Limits, close
from tracecad.sim.firmware.margins import Margins
from tracecad.sim.firmware.outcomes import Outcomes
from tracecad.sim.firmware.variants import NOMINAL, Switching
from tracecad.sim.firmware.verify import Verification

US = 1e-6
STEADY = [(0.0, 3.3), (1.0, 3.3)]
LOW = [(0.0, 0.0), (1.0, 0.0)]
BAND = {"low": {"supply_fraction": 0.25}, "high": {"supply_fraction": 0.75}, "rising": {"supply_fraction": 0.5},
        "falling": {"supply_fraction": 0.5}}
OUTPUT = {"gpio": 18, "pad": "30", "output": DRIVE}
ACCEPTED = {"longest_s": 1e-3, "reason": "test"}
AT_ONCE = {"pad": "8", "minimum_low_s": 0.0, "thresholds": LEVELS}


def chip(first=LEVELS, second=LEVELS, **changes):
    """Two inputs, GPIO34 and GPIO35, and one output, GPIO18."""
    pins = [{"gpio": 34, "pad": "9", "input": first}, {"gpio": 35, "pad": "10", "input": second}, OUTPUT]
    return coupling(**{"pins": pins, **changes})


def edge(at_s, before=0.0, after=3.3, width_s=2e-10):
    """An edge that passes 0.6 of the supply at at_s if it rises, and 0.4 if it falls."""
    return [(0.0, before), (at_s - 0.6 * width_s, before), (at_s + 0.4 * width_s, after), (1.0, after)]


def ramp(start_s, end_s, before=0.0, after=3.3):
    return [(0.0, before), (start_s, before), (end_s, after), (1.0, after)]


def pulses(*spans_us):
    """A net that is high from the first to the second of each pair of times."""
    corners = [(at * US + part, 3.3 * level) for start, end in spans_us
               for at, part, level in ((start, 0.0, 0), (start, 1e-10, 1), (end, 0.0, 1), (end, 1e-10, 0))]
    return [(0.0, 0.0), *corners, (1.0, 0.0)]


def rises(inputs):
    return {event.channel: event.at_ns for event in inputs if event.value and event.channel.startswith("gpio")}


def switched_off(inputs):
    return next((event.at_ns for event in inputs if event.channel == "enable" and not event.value and event.at_ns), 10**9)


def silent(*doubts):
    """A run that drives nothing."""
    return GuestRun(tuple(PadChange(0, gpio, "Z", "N") for gpio in (18, 34, 35)), doubts=doubts)


def texts(corner):
    return [reason["text"] for reason in corner["reasons"]]


def names(corner):
    return [item["name"] for item in corner["variants"]]


def stays_low(drives):
    return [{"id": "low", "status": "fail" if "1" in [level for _, level in drives[18]] else "pass"}]


def always(_):
    return [{"id": "always", "status": "pass"}]


def two_outputs(*inputs, **changes):
    """GPIO18 and GPIO19 out, and inputs without undefined levels unless they are given."""
    pins = [OUTPUT, {"gpio": 19, "pad": "31", "output": DRIVE}]
    pins += [{"gpio": gpio, "pad": pad, "input": levels} for gpio, pad, levels in
             inputs or ((34, "9", EXACT_LEVELS), (35, "10", EXACT_LEVELS))]
    return coupling(**{"pins": pins, "shortest_pulse_s": 3 * US, **changes})


def driven(drives, gpio):
    """When a pad goes high, in microseconds."""
    return [time / US for time, level in drives[gpio] if level == "1"]


def by(deadline_us, gpio=19):
    """A check that a pad goes high before this time."""
    return lambda drives: [{"id": "deadline", "status": "pass" if any(time < deadline_us for time in driven(drives, gpio)) else "fail"}]


# What is judged is what is shown

def answer_after(delay_us, gpio=19, channel="gpio34", helper=None):
    """The firmware raises a pad this long after an input rose. A helper pad goes high soon after the start."""
    def answer(inputs):
        rise_ns = rises(inputs).get(channel)
        return [*([PadChange(30_000, helper, "1", "N")] if helper else []),
                *([PadChange(rise_ns + round(delay_us * 1000), gpio, "1", "N")] if rise_ns else [])]
    return answer


def later_once_helped(late_us):
    """GPIO34 rises at 100 us, and this much later once GPIO18 is high. That is less than the tolerance."""
    return lambda drives: {"supply": STEADY, 34: edge((100 + late_us * bool(driven(drives, 18))) * US), 35: LOW}


def test_report_shows_the_answer_to_the_exact_times():
    """Found in review: the last run of the guest was thrown away, because it differed by less than the tolerance."""
    corner = exact_loop(two_outputs(), answer_after(100, helper=18), 500 * US, later_once_helped(0.6), checks=by(210))
    assert corner["status"] == "closed", corner["reasons"]
    assert [row["at_ns"] for row in corner["inputs"] if row["channel"] == "gpio34" and row["value"]] == [100_600]
    assert [row["at_ns"] for row in corner["outputs"] if row["gpio"] == 19 and row["drive"] == "1"] == [200_600]
    assert corner["estimates"]["residual_s"] < 1e-9


def test_loop_whose_last_run_the_budget_does_not_cover_is_unfinished():
    """Found in review: it was closed, for times that the guest had never been told."""
    corner = exact_loop(two_outputs(budget={"rounds": 2}), answer_after(100, helper=18), 500 * US, later_once_helped(0.6), checks=by(210))
    assert corner["status"] == "unfinished"
    assert corner["agreed_until_s"] == pytest.approx(100 * US, abs=1e-9)
    assert corner["checks"] == []


@pytest.mark.parametrize("wrong", ["drives", "end"])
def test_solution_of_other_drives_or_another_end_is_never_judged(wrong):
    """The code requires this itself, before it reads a check or a digest."""
    class Careless(ExactCircuit):
        def solve(self, run, inputs):
            found = replace(super().solve(run, inputs), solution=UntrustedSolution())
            return replace(found, pads=found.pads[:-1]) if wrong == "drives" else replace(found, end_s=501 * US)

    device = two_outputs()
    lines = later_once_helped(0.0)
    setup = Setup(device, ScriptedGuest(device, answer_after(100)), lambda variant: Careless(device, 500 * US, lines, variant, checks=by(210)))
    closure = close(setup.guest, setup.circuit_for(NOMINAL), limits(device, 500 * US))
    with pytest.raises(Inconsistent):
        closure.solution.checks()
    (corner,) = couple_corners({"nominal": setup}, 500 * US)["corners"]
    assert corner["status"] == "inconclusive"
    assert not corner["checks"]
    assert corner["reasons"] and "compiled_sha256" not in corner and "waveform_sha256" not in corner
    assert "refinement" not in corner and "coverage" not in corner


class UntrustedSolution:
    def checks(self):
        pytest.fail("judged an invalid solution")

    @property
    def compiled_sha256(self):
        pytest.fail("read a digest from an invalid solution")

    waveform_sha256 = compiled_sha256


@pytest.mark.parametrize("phase", ["nominal", "repeat", "fixed", "finer"])
@pytest.mark.parametrize("missing", ["solution", "checks", "not-callable", "compiled_sha256", "waveform_sha256"])
def test_a_missing_solution_cannot_hide_a_failure_or_lose_a_sibling(phase, missing):
    device = two_outputs(budget={"solvers": 1})
    nominal, refined = iter(("nominal", "repeat")), iter(("fixed", "finer"))

    def setup(broken):
        def circuit_for(variant):
            role = next(refined if variant.refined else nominal, None) if broken else None

            class Incomplete(ExactCircuit):
                def solve(self, run, inputs):
                    observed = super().solve(run, inputs)
                    if role != phase:
                        return observed
                    if missing == "solution":
                        return replace(observed, solution=None)
                    if missing == "not-callable":
                        observed.solution.checks = 0
                    else:
                        delattr(observed.solution, missing)
                    return observed

            return Incomplete(device, 500 * US, later_once_helped(0), variant, checks=by(150))

        return Setup(device, ScriptedGuest(device, answer_after(100)), circuit_for)

    report = couple_corners({"broken": setup(True), "healthy": setup(False)}, 500 * US)
    broken, healthy = report["corners"]
    assert report["status"] == broken["status"] == "inconclusive" and broken["reasons"]
    assert "refinement" not in broken and "coverage" not in broken
    assert [check["status"] for check in broken["checks"]] == ([] if phase == "nominal" else ["fail"])
    assert ("compiled_sha256" in broken) == ("waveform_sha256" in broken) == (phase != "nominal")
    assert healthy["status"] == "closed" and healthy["checks"][0]["status"] == "fail"


@pytest.mark.parametrize("wrong", ["fixed", "finer", "moved"])
def test_only_the_valid_nominal_checks_remain_if_a_later_solution_is_stale(wrong):
    phases = iter(("fixed", "finer"))

    def circuit_for(variant):
        phase = next(phases) if variant.refined else "moved" if variant.moves else "other"

        class Stale(ExactCircuit):
            def solve(self, run, inputs):
                observed = super().solve(run, inputs)
                if phase == wrong:
                    return replace(observed, end_s=499.9999 * US, solution=UntrustedSolution())
                return observed

        return Stale(device, 500 * US, later_once_helped(0), variant, checks=lambda drives: always(drives) + by(150)(drives))

    device = two_outputs()
    setup = Setup(device, ScriptedGuest(device, answer_after(100)), circuit_for)
    (corner,) = couple_corners({"nominal": setup}, 500 * US)["corners"]
    assert corner["status"] == "inconclusive" and corner["reasons"]
    assert [check["status"] for check in corner["checks"]] == ["unknown", "fail"]
    assert "refinement" not in corner and "coverage" not in corner
    assert "known_to_s" not in corner["estimates"]
    if wrong != "fixed":
        assert corner["estimates"]["refined_shift_s"] is not None


@pytest.mark.parametrize("field", ["resolution_s", "coarse_from_s", "passed_s", "error_v"])
@pytest.mark.parametrize("value", [float("nan"), -1.0])
def test_unusable_observation_error_metadata_cannot_confirm_a_corner(field, value):
    class Invalid(ExactCircuit):
        def solve(self, run, inputs):
            observed = super().solve(run, inputs)
            view = observed.view
            if field == "error_v":
                return replace(observed, view=replace(view, waves=replace(view.waves, error_v=value)))
            if field == "passed_s":
                return replace(observed, view=replace(view, passed_s=value))
            return replace(observed, **{field: value})

    device = two_outputs()
    setup = Setup(device, ScriptedGuest(device, answer_after(100)), lambda variant: Invalid(
        device, 500 * US, later_once_helped(0.0), variant, checks=by(210)))
    (corner,) = couple_corners({"nominal": setup}, 500 * US)["corners"]
    assert corner["status"] == "inconclusive"
    assert "refinement" not in corner and "coverage" not in corner
    assert all(check["status"] == "unknown" for check in corner["checks"])


# Times are known to the tolerance

@pytest.mark.parametrize("deadline_us, status", [(198.9, "closed"), (199.1, "inconclusive"), (200.9, "inconclusive"), (201.1, "closed")])
def test_check_has_to_hold_for_outputs_that_come_a_tolerance_earlier_or_later(deadline_us, status):
    corner = exact_loop(two_outputs(), answer_after(100), 500 * US, later_once_helped(0.0), checks=by(deadline_us))
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        way = "earlier" if deadline_us < 200 else "later"
        assert texts(corner) == [f"the check deadline has no margin for times that are 1 µs off: it changes if all outputs come {way}"]


@pytest.mark.parametrize("least_us, status", [(47.9, "closed"), (49, "inconclusive"), (51, "inconclusive"), (52.1, "closed")])
def test_check_of_a_pulse_has_to_hold_if_both_its_edges_move_apart_or_together(least_us, status):
    def pulse(inputs):
        rise_ns = rises(inputs).get("gpio34")
        return [PadChange(rise_ns + 100_000, 19, "1", "N"), PadChange(rise_ns + 150_000, 19, "0", "N")] if rise_ns else []

    def long_enough(drives):
        states = drives[19]
        return [{"id": "width", "status": "pass" if any(level == "1" and end - start >= least_us * US for (start, level), (end, _)
                                                        in pairwise(states)) else "fail"}]

    corner = exact_loop(two_outputs(), pulse, 500 * US, later_once_helped(0.0), checks=long_enough)
    assert corner["status"] == status, corner["reasons"]


@pytest.mark.parametrize("gap_us, status", [(1.5, "inconclusive"), (2.5, "closed")])
def test_check_of_two_outputs_has_to_hold_if_they_move_against_each_other(gap_us, status):
    """GPIO19 goes high after GPIO18 has gone low. If both move by the tolerance, 2 us are used up."""
    def handover(inputs):
        rise_ns = rises(inputs).get("gpio34")
        return [PadChange(20_000, 18, "1", "N"), *([PadChange(rise_ns + 100_000, 18, "0", "N"), PadChange(
            rise_ns + 100_000 + round(gap_us * 1000), 19, "1", "N")] if rise_ns else [])]

    def never_both(drives):
        falls = next((time for time, level in drives[18] if level == "0"), 1.0)
        return [{"id": "never-both", "status": "fail" if any(time * US < falls for time in driven(drives, 19)) else "pass"}]

    corner = exact_loop(two_outputs(), handover, 500 * US, lambda _: {"supply": STEADY, 34: edge(100 * US), 35: LOW}, checks=never_both)
    assert corner["status"] == status, corner["reasons"]


def test_unknown_pad_that_only_delays_an_input_counts_like_any_time_error():
    """Found in review: the firmware passes on a delay that is less than the tolerance, and then misses a deadline."""
    pads = two_outputs()["pins"]
    device = two_outputs()
    device["pins"] = [{**pads[0], "unknown": ACCEPTED}, *pads[1:]]
    unknown = [PadChange(30_000, 18, "X", "N"), PadChange(160_000, 18, "Z", "N")]
    for deadline_us, status in ((200.3, "inconclusive"), (202, "closed")):
        corner = exact_loop(device, lambda inputs: [*unknown, *answer_after(100)(inputs)], 500 * US, later_once_helped(0.6), checks=by(deadline_us))
        assert corner["status"] == status, corner["reasons"]


def test_loops_with_other_outcomes_need_the_same_margins():
    """Found by the second campaign: only the nominal loop had them. GPIO34 rises slowly, and the firmware answers after 100 us.
    A late chip answers at 230 us, 0.5 us before the deadline. The usual one has 10 us left."""
    device = two_outputs((34, "9", BAND))
    lines = {"supply": STEADY, 34: ramp(100 * US, 140 * US)}
    for deadline_us, status in ((230.5, "inconclusive"), (231.5, "closed")):
        corner = exact_loop(device, answer_after(100), 500 * US, lambda _: lines, checks=by(deadline_us))
        assert corner["status"] == status, corner["reasons"]
        if status == "inconclusive":
            assert texts(corner) == [("the check deadline has no margin for times that are 1 µs off: in the loop with "
                                      "gpio34 rising late it changes if all outputs come later")]


def test_answer_just_before_the_end_of_the_run_may_come_after_it():
    """Found by the second campaign: the late chip raises its pad 0.6 us before the end, where a check looks at it."""
    def high_at_the_end(drives):
        return [{"id": "end", "status": "pass" if drives[19][-1][1] == "1" else "fail"}]

    corner = exact_loop(two_outputs((34, "9", BAND)), answer_after(5), 500 * US, lambda _: {"supply": STEADY, 34: ramp(464.4 * US, 504.4 * US)},
                        checks=high_at_the_end)
    assert corner["status"] == "inconclusive"
    assert "in the loop with gpio34 rising late it changes if all outputs come later" in texts(corner)[0]


def test_small_moves_that_add_up_in_a_feedback_are_followed():
    """Found by the second campaign: every slow edge of the net moves the late chip by 0.9 us, less than the tolerance. After
    three edges the last answer comes 2.7 us later, at 461.1 us, and the edge that it causes 3.6 us later."""
    def lines(drives):
        net, volts, since, target = [(0.0, 0.0)], 0.0, 0.0, 0.0
        for time, level in [*drives[18], (1.0, None)]:
            arrives = since + abs(target - volts) / (1.65 / 1.8) * US
            volts = target if arrives <= time else volts + (time - since) / US * (1.65 / 1.8) * (1 if target > volts else -1)
            net += [(arrives, target)] * (since < arrives < time) + [(time, volts)] * (time > net[-1][0])
            since, target = time, target if level is None else 3.3 * (level == "1")
        return {"supply": STEADY, 34: net}

    def inverted(inputs):
        """Low 150 us after its input rose, high 150 us after it fell, and high 3 us after the start."""
        return [PadChange(3000, 18, "1", "N"), *(PadChange(event.at_ns + 150_000, 18, str(1 - event.value), "N") for event in inputs
                                                 if event.channel == "gpio34" and 3000 < event.at_ns < 350_000)]

    def last_change_by(limit_us):
        return lambda drives: [{"id": "last", "status": "pass" if drives[18][-1][0] < limit_us * US else "fail"}]

    device = coupling(pins=[OUTPUT, {"gpio": 34, "pad": "9", "input": BAND}], shortest_pulse_s=3 * US)
    corner = exact_loop(device, inverted, 500 * US, lines, checks=last_change_by(460))
    assert corner["status"] == "inconclusive", corner["checks"]
    late = next(item for item in corner["variants"] if item["name"] == "gpio34 falling late, gpio34 rising late")
    assert late["largest_shift_s"] == pytest.approx(3.6 * US, abs=0.02 * US)


def widths(drives, gpio):
    return [(end - start) / US for (start, level), (end, _) in pairwise([*drives[gpio], (500 * US, "")]) if level == "1"]


def limited(name, value, **limits):
    """A check as the bench reports it: with its value and the signed distance from the nearest limit."""
    margin = min(value - limits.get("minimum", -1e9), limits.get("maximum", 1e9) - value)
    return [{"id": name, "status": "pass" if margin >= 0 else "fail", "value": value, "margin": margin, **limits}]


def rhythm(*at_us, gpio=18):
    return [PadChange(round(time * 1000), gpio, "10"[index % 2], "N") for index, time in enumerate(at_us)]


@pytest.mark.parametrize("room_us, status", [(1.9, "inconclusive"), (2.1, "closed")])
def test_time_between_two_pulses_is_off_by_the_errors_of_both(room_us, status):
    """Found by the second campaign: moves of all pulses together never change a period. Each rise can be off by 1 us."""
    def period(drives):
        first, second = driven(drives, 18)
        return limited("period", second - first, maximum=100 + room_us)

    corner = exact_loop(chip(), lambda _: rhythm(100, 150, 200, 250), 500 * US, lambda _: {"supply": STEADY, 34: LOW, 35: LOW}, checks=period)
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        assert texts(corner) == [("the check period has no margin for times that are 1 µs off: it changes if every other pulse "
                                  "comes later and the rest earlier")]


@pytest.mark.parametrize("room_us, status", [(3.9, "inconclusive"), (4.1, "closed")])
def test_pulse_inside_another_is_off_by_four_errors(room_us, status):
    """Found by the second campaign: moving one output against the other helps on one side what it costs on the other."""
    def alone(drives):
        return limited("alone", widths(drives, 18)[0] - widths(drives, 19)[0], maximum=50 + room_us)

    corner = exact_loop(two_outputs(), lambda _: [*rhythm(100, 200), *rhythm(125, 175, gpio=19)], 500 * US, lambda _: {
        "supply": STEADY, 34: LOW, 35: LOW}, checks=alone)
    assert corner["status"] == status, corner["reasons"]


@pytest.mark.parametrize("shortest_us", [0.5, 5])
def test_pulse_that_an_error_can_remove_is_also_tried_at_its_shortest(shortest_us):
    """Found by the second campaign: the move removed the short pulse, and no pulse is no short one."""
    def long_enough(drives):
        return [{"id": "width", "status": "pass" if all(width >= shortest_us for width in widths(drives, 18)) else "fail"}]

    corner = exact_loop(chip(), lambda _: rhythm(100, 101.5), 500 * US, lambda _: {"supply": STEADY, 34: LOW, 35: LOW}, checks=long_enough)
    assert corner["status"] == "inconclusive"
    assert "it changes if all pulses are" in texts(corner)[0]


@pytest.mark.parametrize("room_us, status", [(1.9, "inconclusive"), (2.1, "closed")])
def test_unknown_period_begins_and_ends_with_errors_of_its_own(room_us, status):
    """Found by the second campaign: GPIO19 is unknown for 80 us, and only as high does it change at all. Both edges can be off."""
    def longest(drives):
        return limited("longest", max(widths(drives, 19), default=0.0), maximum=80 + room_us)

    device = two_outputs()
    device["pins"][1] |= {"unknown": ACCEPTED}
    unknown = [PadChange(200_000, 19, "X", "N"), PadChange(280_000, 19, "Z", "N")]
    corner = exact_loop(device, lambda _: unknown, 500 * US, lambda _: {"supply": STEADY, 34: LOW, 35: LOW}, checks=longest)
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        assert "in the loop with gpio19 unknown as high it changes if all pulses are longer" in texts(corner)[0]


@pytest.mark.parametrize("room_us, status", [(2.9, "inconclusive"), (3.1, "closed")])
def test_effect_that_only_one_direction_has_counts_too(room_us, status):
    """Found by the second campaign. GPIO19 falls when GPIO18 rises. Only an earlier rise or a later fall makes them overlap,
    and GPIO18 may end 1 us later, too."""
    def used(drives):
        rise, fall = driven(drives, 18)[0], next(time / US for time, level in drives[18] if level == "0" and time > 200 * US)
        other = next(time / US for time, level in drives[19] if level == "0" and time > 100 * US)
        return limited("used", fall - 300 + max(other - rise, 0.0), maximum=room_us)

    corner = exact_loop(two_outputs(), lambda _: [*rhythm(200, 300), *rhythm(100, 200, gpio=19)], 500 * US, lambda _: {
        "supply": STEADY, 34: LOW, 35: LOW}, checks=used)
    assert corner["status"] == status, corner["reasons"]


def falls(drives, gpio):
    return [time / US for time, level in drives[gpio] if level == "0" and time]


@pytest.mark.parametrize("gap_us, status", [(1.5, "inconclusive"), (2.5, "closed")])
@pytest.mark.parametrize("valued", [False, True])
def test_dead_time_between_two_outputs_of_opposite_effect_has_to_hold(gap_us, status, valued):
    """GPIO18 going high switches the upper transistor off, and GPIO19 going high the lower one on. Both changes rise, so no move
    of all outputs or pulses alike shortens the dead time, and neither change uses it up alone."""
    def never_both(drives):
        overlap_us = max(driven(drives, 18)[0] - driven(drives, 19)[0], 0.0)
        return limited("overlap", overlap_us, maximum=0.1) if valued else [{"id": "never-both", "status": "fail" if overlap_us else "pass"}]

    corner = exact_loop(two_outputs(), lambda _: [*rhythm(200), *rhythm(200 + gap_us, gpio=19)], 500 * US, lambda _: {
        "supply": STEADY, 34: LOW, 35: LOW}, checks=never_both)
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        assert "it changes if gpio18 comes later and all other outputs earlier" in texts(corner)[0]


@pytest.mark.parametrize("gap_us, status", [(1.5, "inconclusive"), (2.5, "closed")])
def test_time_on_a_net_of_two_outputs_can_jump(gap_us, status):
    """Either output holds the net high, first GPIO18 and then GPIO19. Without the gap it is high for twice as long."""
    def longest(drives):
        times = widths(drives, 18)[0], widths(drives, 19)[0]
        value = sum(times) if driven(drives, 19)[0] <= falls(drives, 18)[-1] else max(times)
        return [{"id": "longest", "metric": "longest_above", "minimum": None, "maximum": 150 * US, "value": value * US,
                 "margin": 150 * US - value * US, "status": "pass" if value <= 150 else "fail"}]

    corner = exact_loop(two_outputs(), lambda _: [*rhythm(100, 200), *rhythm(200 + gap_us, 300, gpio=19)], 500 * US, lambda _: {
        "supply": STEADY, 34: LOW, 35: LOW}, checks=longest)
    assert corner["status"] == status, corner["reasons"]


@pytest.mark.parametrize("least_us, most_us, status", [(2.5, 2.9, "inconclusive"), (4.1, 4.5, "closed")])
def test_effect_towards_the_further_of_two_limits_counts_in_full(least_us, most_us, status):
    """Both outputs switch at once, twice. Each of the four changes can make them differ by 1 us, in the same sense, and nothing
    leads towards the nearer limit."""
    def differ(drives):
        rises, ends = ([edge_us(drives, gpio)[0] for gpio in (18, 19)] for edge_us in (driven, falls))
        return limited("differ", max(rises[0] - rises[1], 0.0) + max(ends[1] - ends[0], 0.0), minimum=-least_us, maximum=most_us)

    corner = exact_loop(two_outputs(), lambda _: [*rhythm(200, 300), *rhythm(200, 300, gpio=19)], 500 * US, lambda _: {
        "supply": STEADY, 34: LOW, 35: LOW}, checks=differ)
    assert corner["status"] == status, corner["reasons"]


def test_loop_next_to_a_judged_one_has_margins_of_its_own():
    """Found in review: the late chip answers 50 ns after the usual one, and so it got none. It has 0.975 us left."""
    def answer(inputs):
        rise_ns = rises(inputs).get("gpio34")
        return [PadChange(200_050 if rise_ns > 55_000 else 200_000, 18, "1", "N")] if rise_ns else []

    corner = exact_loop(chip(BAND), answer, 500 * US, lambda _: {"supply": STEADY, 34: ramp(30 * US, 70 * US), 35: LOW}, checks=by(201.025, gpio=18))
    assert corner["status"] == "inconclusive"
    assert "in the loop with gpio34 rising late it changes if all outputs come later" in texts(corner)[0]


def test_known_history_is_judged_again_if_its_error_is_larger(monkeypatch):
    """The firmware always does the same, so all loops have one history. But that of the early chip is off by 1 us more."""
    monkeypatch.setattr(margins, "untold_s", lambda closure: 1 * US * (closure.inputs[-1].at_ns < 45_000))
    corner = exact_loop(chip(BAND), lambda _: rhythm(200), 500 * US, lambda _: {"supply": STEADY, 34: ramp(30 * US, 70 * US), 35: LOW},
                        checks=by(201.5, gpio=18))
    assert corner["status"] == "inconclusive"
    assert "no margin for times that are 2 µs off: in the loop with gpio34 rising early" in texts(corner)[0]


@pytest.mark.parametrize("deadline_us, status", [(201.4, "inconclusive"), (201.6, "closed")])
def test_finer_loop_measures_the_error_and_has_no_margins_of_its_own(deadline_us, status):
    """The answer comes at 200.0 us, and at 200.4 us in the finer loop, so it can be 0.53 us off, and 1 us more unseen."""
    chip_ = two_outputs()
    setup = Setup(chip_, ScriptedGuest(chip_, answer_after(100)), lambda variant: ExactCircuit(
        chip_, 500 * US, lambda _: {"supply": STEADY, 34: edge((100.4 if variant.refined else 100) * US), 35: LOW}, variant, checks=by(deadline_us)))
    (corner,) = couple_corners({"nominal": setup}, 500 * US)["corners"]
    assert corner["status"] == status, corner["reasons"]
    assert corner["estimates"]["known_to_s"] == pytest.approx((0.4 * 4 / 3 + 1) * US, rel=1e-3)


@pytest.mark.parametrize("deadline_us, status", [(202.0, "inconclusive"), (202.3, "closed")])
def test_moves_that_are_left_when_a_wavering_loop_closes_add_to_the_error(deadline_us, status):
    """Found in review: the solver always shows the edge 0.4 us away from where it was told. The answer comes at 200.2 us. The finer
    loop wavers as well, and there it counts in full, as 0.53 us."""
    def wavering(drives):
        answer = next(iter(driven(drives, 19)), 0.0)
        return {"supply": STEADY, 34: edge((100 if not answer else 100.6 if answer < 200.4 else 100.2) * US), 35: LOW}

    corner = exact_loop(two_outputs(), answer_after(100), 500 * US, wavering, checks=by(deadline_us))
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        assert "has no margin for times that are 1.93 µs off" in texts(corner)[0]


@pytest.mark.parametrize("deadline_us, status", [(202.1, "inconclusive"), (202.3, "closed")])
def test_input_that_passes_its_undefined_range_quickly_adds_to_the_error(deadline_us, status):
    """It takes 0.8 us from 25 to 75 %, so another chip sees it 0.4 us earlier or later than at 50 %, at 100.8 us."""
    device = two_outputs((34, "9", BAND))
    corner = exact_loop(device, answer_after(100), 500 * US, lambda _: {"supply": STEADY, 34: ramp(100 * US, 101.6 * US)}, checks=by(deadline_us))
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        assert "has no margin for times that are 1.4 µs off" in texts(corner)[0]


def test_two_partly_known_periods_are_released_and_high_apart():
    """Found in review: each time the pad is released or high, and both levels were tried as high."""
    def answer(_):
        return [PadChange(at_us * 1000, 18, drive, "N") for at_us, drive in ((100, "Z1"), (160, "Z"), (200, "Z1"), (260, "Z"))]

    def alike(drives):
        first, second = (next(level for time, level in reversed(drives[18]) if time <= at_us * US) == "1" for at_us in (130, 230))
        return [{"id": "alike", "status": "pass" if first == second else "fail"}]

    device = coupling(pins=[{**OUTPUT, "unknown": ACCEPTED}], shortest_pulse_s=4 * US)
    corner = exact_loop(device, answer, 500 * US, lambda _: {"supply": STEADY}, checks=alike)
    assert corner["status"] == "inconclusive"
    assert "gpio18 unknown as released, then as high leads to another conclusion" in texts(corner)[0]


def test_moves_that_only_take_a_value_away_from_its_limit_are_no_lack_of_margin():
    """The change is at the lowest point of a net, which lies 0.2 V above the limit. Every move makes that higher."""
    def trough(drives):
        return limited("trough", 1.2 + 0.3 * abs(driven(drives, 18)[0] - 200), minimum=1.0)

    corner = exact_loop(chip(), lambda _: rhythm(200), 500 * US, lambda _: {"supply": STEADY, 34: LOW, 35: LOW}, checks=trough)
    assert corner["status"] == "closed", corner["reasons"]


def with_finer_times(answers, finer, judged):
    """GPIO18 and GPIO19 do this, and that in the finer loop, whose input comes 0.1 us later."""
    device = two_outputs((34, "9", EXACT_LEVELS))

    def answer(inputs):
        return finer if any(event.channel == "gpio34" and event.at_ns == 50_100 for event in inputs) else answers

    setup = Setup(device, ScriptedGuest(device, answer), lambda variant: ExactCircuit(
        device, 500 * US, lambda _: {"supply": STEADY, 34: edge((50.1 if variant.refined else 50) * US)}, variant, checks=judged))
    (corner,) = couple_corners({"nominal": setup}, 500 * US)["corners"]
    return corner


@pytest.mark.parametrize("gap_us, apart, status", [(3.5, True, "inconclusive"), (3.7, True, "closed"), (2.1, False, "closed")])
def test_errors_of_two_changes_count_with_their_signs(gap_us, apart, status):
    """Found by the second campaign. GPIO18 lets go, and then GPIO19 switches on. The finer loop moves them towards each other by
    0.6 us each, so by 1.6 us in truth, and 2 us are needed around that. The overlap is zero in both loops. If both move
    the same way, nothing happens to the gap."""
    def outputs(first_us=0.0, second_us=0.0):
        return [*rhythm(100, 200 + first_us), *rhythm(200 + gap_us + second_us, 300 + second_us, gpio=19)]

    def never_both(drives):
        return limited("overlap", max(falls(drives, 18)[0] - driven(drives, 19)[0], 0.0), maximum=0.05)

    corner = with_finer_times(outputs(), outputs(0.6, -0.6) if apart else outputs(0.6, 0.6), never_both)
    assert corner["status"] == status, corner["reasons"]
    assert corner["checks"][0]["value"] == 0.0


@pytest.mark.parametrize("states", ["margin_s", "lengths"])
@pytest.mark.parametrize("least_us, status", [(93.9, "closed"), (94.1, "inconclusive")])
def test_shortest_of_several_lengths_is_taken_at_the_corrected_times(least_us, status, states):
    """Found by the second campaign: the finer loop shortens the pulse that seems longer from 101 to 98 us, so it truly lasts 97 us.
    The other one lasts 98 us everywhere. With 2 us that nobody sees, and 1 us for every edge, 95 us are left."""
    def outputs(shorter_us):
        return [*rhythm(100, 201 - shorter_us), *rhythm(300, 398, gpio=19)]

    def long_enough(drives):
        lengths = []
        for gpio in (18, 19):
            start, end = driven(drives, gpio)[0], falls(drives, gpio)[0]
            lengths.append(((end - start - least_us - 1) * US, (gpio, round(start * 1000)), (gpio, round(end * 1000))))
        stated = {"lengths": lengths} if states == "lengths" else {}
        margin_s = min(length for length, *_ in lengths)
        return [{"id": "width", "status": "pass" if margin_s >= 0 else "fail", "margin_s": abs(margin_s), **stated}]

    corner = with_finer_times(outputs(0), outputs(3), long_enough)
    assert corner["status"] == status, corner["reasons"]
    assert corner["effort"]["margin_runs"] <= 2


@pytest.mark.parametrize("at_us, finer_us, status", [(501.5, 501.5, "closed"), (500.5, 500.5, "inconclusive"), (501.5, 500.9, "inconclusive")])
def test_output_that_truly_comes_before_the_end_of_the_run_is_missing_in_a_stated_margin(at_us, finer_us, status):
    """Found by the second campaign: a check that is not solved again only gets the outputs up to the end."""
    corner = with_finer_times(rhythm(at_us), rhythm(finer_us), lambda _: [{"id": "none", "status": "pass", "margin_s": 20 * US}])
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        assert "gpio18 changes" in texts(corner)[0]
        assert "so the checks may or may not see it" in texts(corner)[0]


def boots_longer(by_us, looks):
    """The firmware answers at 300 us, and that much later in the finer loop, because its boot takes longer there."""
    device = coupling(pins=[OUTPUT, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}], shortest_pulse_s=3 * US)

    def answer(inputs):
        late = any(event.channel == "gpio34" and event.at_ns == 100_100 for event in inputs)
        return [PadChange(300_000 + round(by_us * 1000) * late, 18, "1", "N")]

    setup = Setup(device, ScriptedGuest(device, answer), lambda variant: ExactCircuit(
        device, 500 * US, lambda _: {"supply": STEADY, 34: edge((100.1 if variant.refined else 100) * US)}, variant, checks=looks))
    (corner,) = couple_corners({"nominal": setup}, 500 * US)["corners"]
    return corner


@pytest.mark.parametrize("later_us, at_us, status", [
    (-3, 296.5, "inconclusive"), (-3, 295.5, "inconclusive"), (-3, 294.5, "closed"),
    (3, 297.5, "closed"), (3, 304.5, "inconclusive"), (3, 305.5, "closed")])
def test_change_that_has_not_yet_reached_the_time_at_which_a_check_looks(later_us, at_us, status):
    """The change comes at 300 us, and 3 us earlier in the finer loop. So it truly comes at 296 us, and 1 us around that nobody
    sees. A check that looks at 296.5 us sees no difference in either loop, because neither change has got there."""
    def level_at(drives):
        return [{"id": "level", "metric": "at", "status": "pass" if (driven(drives, 18)[0] <= at_us) == (at_us > 300) else "fail"}]

    corner = boots_longer(later_us, level_at)
    assert corner["status"] == status, corner["reasons"]


@pytest.mark.parametrize("room_us, status", [(4.5, "inconclusive"), (5.5, "closed")])
def test_check_needs_room_for_what_the_finer_loop_changes_of_its_value(room_us, status):
    """4 us that the finer loop shows, and 1 us that nobody sees."""
    corner = boots_longer(3, lambda drives: limited("first", driven(drives, 18)[0], maximum=300 + room_us))
    assert corner["status"] == status, corner["reasons"]


def test_check_of_a_distance_needs_no_room_for_what_moves_everything():
    """The whole answer comes 3 us later in the finer loop. Its length does not change by that."""
    device = coupling(pins=[OUTPUT, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}], shortest_pulse_s=3 * US)

    def answer(inputs):
        late = 3 * any(event.channel == "gpio34" and event.at_ns == 100_100 for event in inputs)
        return rhythm(300 + late, 350 + late)

    def width(drives):
        value = widths(drives, 18)[0] * US
        return [{"id": "width", "metric": "longest_above", "value": value, "maximum": 52.5 * US, "margin": 52.5 * US - value,
                 "status": "pass" if value <= 52.5 * US else "fail"}]

    setup = Setup(device, ScriptedGuest(device, answer), lambda variant: ExactCircuit(
        device, 500 * US, lambda _: {"supply": STEADY, 34: edge((100.1 if variant.refined else 100) * US)}, variant, checks=width))
    (corner,) = couple_corners({"nominal": setup}, 500 * US)["corners"]
    assert corner["status"] == "closed", corner["reasons"]
    assert corner["estimates"]["known_to_s"] == pytest.approx(5 * US, rel=1e-3)


def test_circuit_of_an_unknown_pad_does_not_stand_for_a_loop_with_a_firmware_run_of_its_own():
    """Such a loop is judged by more, so it only counts as known if one of its kind got the same. The other way round it does."""
    judge = Margins.__new__(Margins)
    judge._histories = set()
    view = SimpleNamespace(uncertain=frozenset(), _placed_triples={})
    closure = SimpleNamespace(inputs=(), observation=SimpleNamespace(view=view))
    loop = SimpleNamespace(item=SimpleNamespace(closure=closure), schedule={18: [(0, "Z", "N")]}, kinds={}, corrected_ns={},
                           around_ns={}, pads=SimpleNamespace(unseen_s=US))
    assert [judge._is_known(loop, replayed) for replayed in (False, False, True, True, False)] == [False, True, False, True, True]


def test_loops_that_ask_for_the_same_history_at_the_same_time_wait_for_one_run():
    """Loops that do not depend on each other are closed side by side. The firmware is what costs the most time."""
    class Slow:
        idle, doubts = GuestRun(()), None

        def run(self, inputs):
            Event().wait(0.05)
            return GuestRun((PadChange(len(inputs), 18, "1", "N"),))

    guest = CountedGuest(Slow())
    guest.fresh = False
    histories = [(InputEvent(0, "enable", 1),) * count for count in (1, 2, 1, 2, 1)]
    with ThreadPoolExecutor(5) as pool:
        runs = [*pool.map(guest.run, histories)]
    assert [run.pads[0].at_ns for run in runs] == [1, 2, 1, 2, 1]
    assert guest.runs == 2


@pytest.mark.parametrize("wanted", ["levels", "moves"])
def test_samples_of_a_circuit_are_given_up_once_it_is_judged(wanted):
    """Found with the evidence batch: the samples of one garage solution take 40 MB, and a loss of supply needs 2,000 solutions.
    There are 81 combinations of levels for two pads with two unknown periods each, or dozens of moves of three pulses."""
    alive, most = [], []

    class Counting(ExactCircuit):
        def solve(self, run, inputs):
            found = super().solve(run, inputs)
            alive.append(ref(found.view.waves))
            most.append(sum(waves() is not None for waves in alive))
            return found

    pads = {"levels": [PadChange(at_ns, gpio, drive, "N") for at_ns, drive in ((50_000, "X"), (80_000, "0"), (200_000, "X"), (230_000, "0")) for gpio in (18, 19)],
            "moves": [change for number, gpio in enumerate((18, 19, 21)) for change in rhythm(100 + number, 200 + number, 300 + number, 400 + number, gpio=gpio)]}
    device = coupling(pins=[{"gpio": gpio, "pad": str(gpio), "output": DRIVE, "unknown": ACCEPTED} for gpio in (18, 19, 21)])
    checks = {"levels": lambda _: [{"id": "none", "status": "pass", "margin_s": 1.0}], "moves": always}
    setup = Setup(device, ScriptedGuest(device, lambda _: pads[wanted]), lambda variant: Counting(
        device, 500 * US, lambda _: {"supply": STEADY}, variant, checks=checks[wanted]))
    (corner,) = couple_corners({"nominal": setup}, 500 * US)["corners"]
    assert corner["status"] == "closed", corner["reasons"]
    assert (len(corner["variants"]) if wanted == "levels" else corner["effort"]["margin_runs"]) > 40
    assert max(most) <= 16 + 6  # Of the nominal loop, its repeat and new run, and the two with the finer solver the samples stay.


def test_loop_that_nobody_judged_is_named():
    """Whatever the search forgets to judge, the list of the loops on which the verdict rests shows it."""
    judge = Margins.judge
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Margins, "judge", lambda margins, items, base=None: judge(margins, [
            item for item in items if item.variant.name != "gpio34 rising late"], base))
        corner = exact_loop(chip(BAND), answer_after(5, gpio=18), 500 * US, lambda _: {"supply": STEADY, 34: ramp(30 * US, 70 * US), 35: LOW},
                            checks=always)
    assert corner["status"] == "inconclusive"
    assert texts(corner) == ["nobody judged the loop with gpio34 rising late"]


def test_loop_that_differs_only_in_the_chips_own_current_has_margins_of_its_own():
    """The chip notices the low enable at 300 or at 350 us. Its pads do the same, but its current stops at another time. That
    may come up to 200.5 us after the pulse has ended, and for the later one only 0.5 us are left."""
    class Loaded(ExactCircuit):
        def solve(self, run, inputs):
            solved = super().solve(run, inputs)
            ends_us = max(time for time, _ in self._drives(run)[18]) / US
            return replace(solved, solution=replace_checks(solved.solution, limited("lasts", switched_off(inputs) / 1000 - ends_us, maximum=200.5)))

    def replace_checks(solution, found):
        return SimpleNamespace(**{**vars(solution), "checks": lambda: found})

    def pulse(_):
        return [PadChange(100_000, 18, "1", "N"), PadChange(150_000, 18, "Z", "N")]

    device = chip(EXACT_LEVELS, EXACT_LEVELS, enable={"pad": "8", "minimum_low_s": 50 * US, "thresholds": EXACT_LEVELS}, budget={"chips": 0})
    lines = {"supply": STEADY, "enable": edge(300 * US, before=3.3, after=0.0), 34: LOW, 35: LOW}
    setup = Setup(device, ScriptedGuest(device, pulse), lambda variant: Loaded(device, 500 * US, lambda _: lines, variant))
    (corner,) = couple_corners({"nominal": setup}, 500 * US)["corners"]
    assert corner["status"] == "inconclusive"
    assert "in the loop with enable falling late it changes if all outputs come earlier" in texts(corner)[0]


# Nothing found gets lost

def order_that_only_the_declared_chip_leaves_open():
    """GPIO36 rises slowly. Only a chip that switches in its middle gets GPIO34 and GPIO35 at 300 and 300.5 us."""
    def in_the_middle(at_ns):
        return at_ns is not None and 90_000 < at_ns < 110_000

    def answer(inputs):
        seen = rises(inputs)
        return [*([PadChange(170_000, 18, "1", "N")] if in_the_middle(seen.get("gpio36")) else []),
                *([PadChange(420_000, 19, "1", "N")] if seen.get("gpio35", 10**9) < seen.get("gpio34", 10**9) else [])]

    def lines(drives):
        return {"supply": STEADY, 34: edge((300 if driven(drives, 18) else 280) * US), 35: edge(300.5 * US), 36: ramp(50 * US, 150 * US)}

    device = two_outputs((34, "9", EXACT_LEVELS), (35, "10", EXACT_LEVELS), (36, "11", BAND))
    return exact_loop(device, answer, 500 * US, lines, checks=lambda drives: stays_low({18: drives[19]}))


def test_order_is_settled_where_it_is_found():
    """Found in review: both extremes of GPIO36 keep the two events apart, and the order was only settled there."""
    corner = order_that_only_the_declared_chip_leaves_open()
    assert corner["status"] == "inconclusive"
    assert "gpio35 before gpio34 at 0.0003 s leads to another conclusion" in texts(corner)[0]


def test_unknown_pad_is_tried_where_it_is_found():
    """The pad is only unknown for a chip that switches in its middle, and then it reaches a check."""
    def answer(inputs):
        middle = 90_000 < rises(inputs).get("gpio36", 0) < 110_000
        return [PadChange(200_000, 18, "X", "N"), PadChange(300_000, 18, "0", "N")] if middle else []

    device = two_outputs((34, "9", EXACT_LEVELS), (36, "11", BAND))
    device["pins"] = [{**OUTPUT, "unknown": ACCEPTED}, *device["pins"][1:]]
    corner = exact_loop(device, answer, 500 * US, lambda _: {"supply": STEADY, 34: LOW, 36: ramp(50 * US, 150 * US)}, checks=stays_low)
    assert corner["status"] == "inconclusive"
    assert "gpio18 unknown as high leads to another conclusion" in texts(corner)[0]


def test_fact_that_no_loop_settles_is_named():
    """Whatever the search forgets, the books at its end show it."""
    settle = Outcomes._settle
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Outcomes, "_settle", lambda search, base, facts: settle(search, base, [fact for fact in facts if isinstance(fact, Switching)]))
        corner = order_that_only_the_declared_chip_leaves_open()
    assert corner["status"] == "inconclusive"
    assert "the order of gpio34 and gpio35 at 0.0003 s" in texts(corner)[0]
    assert "is not settled" in texts(corner)[0]


def test_pad_can_have_another_level_every_time_nobody_knows_it():
    """Found by the second campaign. GPIO19 is unknown from 20 to 60 and from 150 to 190 us, and GPIO18 high from 3 to 100 us.
    They differ for 97 us if GPIO19 has the same level both times, and for 137 us if it is first low and then high."""
    def answer(_):
        times = {18: ((3, "1"), (100, "0")), 19: ((3, "0"), (20, "X"), (60, "0"), (150, "X"), (190, "0"))}
        return [PadChange(at_us * 1000, gpio, level, "N") for gpio, changes in times.items() for at_us, level in changes]

    def alike(drives):
        edges = sorted({time for gpio in (18, 19) for time, _ in drives[gpio]} | {500 * US})
        high = [[next(level for time, level in reversed(drives[gpio]) if time <= start) == "1" for gpio in (18, 19)] for start in edges[:-1]]
        differ_s = sum(end - start for (one, other), (start, end) in zip(high, pairwise(edges), strict=True) if one != other)
        return [{"id": "alike", "status": "pass" if differ_s < 120 * US else "fail"}]

    device = two_outputs((34, "9", EXACT_LEVELS))
    device["pins"][1] |= {"unknown": ACCEPTED}
    corner = exact_loop(device, answer, 500 * US, lambda _: {"supply": STEADY, 34: LOW}, checks=alike)
    assert corner["status"] == "inconclusive"
    assert texts(corner) == ["the loop with gpio19 unknown as low, then as high leads to another conclusion (2 of 9 loops with other valid outcomes)"]
    assert [item["verified"] for item in corner["unknown_states"]] == [False, False]


# Levels at a start

def between_at_the_start(at_v, **changes):
    """The enable starts the chip at 100 us. GPIO34 then rests at this voltage, is high from 150 to 200 us, and rises slowly from
    300 to 400 us. GPIO18 answers the first rise that the chip sees 5 us later."""
    net = [(0.0, at_v), (150 * US, at_v), (150.1 * US, 3.3), (200 * US, 3.3), (200.1 * US, 0.0), (300 * US, 0.0), (400 * US, 3.3), (1.0, 3.3)]

    def answer(inputs):
        start_ns = next((event.at_ns for event in inputs if event.channel == "enable" and event.value), 10**9)
        # What comes with the start is found and is no rise.
        rise_ns = next((event.at_ns for event in inputs if event.channel == "gpio34" and event.value and event.at_ns > start_ns), None)
        return [PadChange(rise_ns + 5000, 18, "1", "N")] if rise_ns else []

    device = coupling(pins=[OUTPUT, {"gpio": 34, "pad": "9", "input": BAND}], enable=AT_ONCE, shortest_pulse_s=3 * US, **changes)
    return exact_loop(device, answer, 500 * US, lambda _: {"supply": STEADY, "enable": edge(100 * US), 34: net}, checks=by(350, gpio=18))


@pytest.mark.parametrize("at_v, status", [(0.4 * 3.3, "inconclusive"), (0.2 * 3.3, "closed")])
def test_chip_can_find_either_level_at_an_input_between_its_switching_points(at_v, status):
    """Found by the second campaign. A chip that falls at 25 % and rises at 75 % can find a high level. Then it misses the first
    rise, and the slow one comes to it at 375 us."""
    corner = between_at_the_start(at_v)
    assert corner["status"] == status, corner["reasons"]
    why = "the loop with gpio34 falling late, gpio34 rising late, gpio34 found high at start 1 leads to another conclusion"
    assert texts(corner) == [why] * (status == "inconclusive")


def test_every_start_finds_its_levels_anew():
    """GPIO34 was high before the enable fell, and rests at 40 % when the chip starts again. It may then find it low."""
    def low_at_a_start(inputs):
        found = [event for event in inputs if event.channel == "gpio34" and event.at_ns > 210_000]
        starts = [event.at_ns for event in inputs if event.channel == "enable" and event.value]
        low = len(starts) > 1 and any(not event.value and event.at_ns == starts[1] for event in found)
        return [PadChange(400_000, 18, "1", "N")] if low else []

    enable = [(0.0, 3.3), (200 * US, 3.3), (200.1 * US, 0.0), (300 * US, 0.0), (300.1 * US, 3.3), (1.0, 3.3)]
    net = [(0.0, 3.3), (250 * US, 3.3), (250.1 * US, 0.4 * 3.3), (1.0, 0.4 * 3.3)]
    device = coupling(pins=[OUTPUT, {"gpio": 34, "pad": "9", "input": BAND}], enable=AT_ONCE, shortest_pulse_s=3 * US)
    corner = exact_loop(device, low_at_a_start, 500 * US, lambda _: {"supply": STEADY, "enable": enable, 34: net}, checks=stays_low)
    assert corner["status"] == "inconclusive", corner["variants"]


def test_levels_at_a_start_beyond_the_budget_come_with_advice():
    corner = between_at_the_start(0.4 * 3.3, budget={"variants": 4})
    assert corner["status"] == "inconclusive"
    assert "the level of gpio34 at start 1 can be settled in 2 ways" in texts(corner)[0]
    assert "Hold the enable low until the inputs are settled" in texts(corner)[0]


# Order

def swapped_by_the_chip(drives):
    """The chip's own output turns the order of its two inputs around, 2 ns apart and far within the tolerance."""
    turned = any(level == "1" for _, level in drives[18])
    first, second = (35, 34) if turned else (34, 35)
    return {"supply": STEADY, first: edge(100 * US), second: edge(100.002 * US)}


@pytest.mark.parametrize("cares", [False, True])
def test_firmware_sees_events_in_the_order_of_the_circuit(cares):
    """Found in review: the times agreed within the tolerance, so the guest kept an order the circuit never had."""
    def answer(inputs):
        first = min(rises(inputs), key=rises(inputs).get, default=None)
        return [PadChange(50_000, 18, "1", "N"), *([PadChange(300_000, 18, "0", "N")] if cares and first == "gpio34" else [])]

    corner = exact_loop(chip(), answer, 500 * US, swapped_by_the_chip)
    assert [row["channel"] for row in corner["inputs"] if row["value"] and row["at_ns"]] == ["gpio35", "gpio34"]
    assert corner["status"] == ("inconclusive" if cares else "closed"), corner["reasons"]
    assert names(corner) == ["refined", "gpio34 before gpio35 at 0.0001 s", "gpio35 before gpio34 at 0.0001 s"]
    assert texts(corner) == ["the loop with gpio34 before gpio35 at 0.0001 s leads to another conclusion"] * cares


def test_events_further_apart_than_the_solver_error_have_a_certain_order():
    def answer(inputs):
        seen = rises(inputs)
        return [PadChange(300_000, 18, "1", "N")] if seen.get("gpio34", 1e9) < seen.get("gpio35", 1e9) else []

    corner = exact_loop(chip(), answer, 500 * US, lambda _: {"supply": STEADY, 34: edge(100 * US), 35: edge(103 * US)})
    assert (corner["status"], names(corner)) == ("closed", ["refined"])


def first_is_35(inputs):
    order = [event.channel for event in inputs if event.value and event.channel.startswith("gpio")]
    return [PadChange(300_000, 18, "1", "N")] if order[:2] == ["gpio35", "gpio34"] else []


def test_events_in_one_nanosecond_are_tried_in_both_orders():
    corner = exact_loop(chip(), first_is_35, 500 * US, lambda _: {"supply": STEADY, 34: edge(100 * US), 35: edge(100 * US)})
    assert corner["status"] == "inconclusive"


def output_that_moves_with_the_order():
    """The other order moves an output edge from 402.2 to 400 us, and a check looks at 401.1 us, just out of its reach."""
    def answer(inputs):
        seen = rises(inputs)
        early = seen.get("gpio35", 1e9) < seen.get("gpio34", 1e9)
        return [PadChange(400_000 if early else 402_200, 18, "1", "N")] if len(seen) == 2 else []

    def low_at_the_look(drives):
        level = [level for time, level in drives[18] if time <= 401.1 * US][-1]
        return [{"id": "low", "status": "fail" if level == "1" else "pass"}]

    return exact_loop(chip(), answer, 500 * US, lambda _: {"supply": STEADY, 34: edge(100 * US), 35: edge(100.5 * US)},
                      checks=low_at_the_look)


def test_other_order_is_judged_by_the_checks():
    """Found in review: the two runs were compared by their output edges, with a tolerance."""
    corner = output_that_moves_with_the_order()
    assert corner["status"] == "inconclusive"
    assert corner["checks"] == [{"id": "low", "status": "unknown"}]
    assert "gpio35 before gpio34 at 0.0001 s leads to another conclusion" in texts(corner)[0]


def two_close_pairs():
    """The firmware only reacts if both pairs come the other way round."""
    def answer(inputs):
        order = [event.channel for event in inputs if event.value and event.channel.startswith("gpio")]
        return [PadChange(400_000, 18, "1", "N")] if order == ["gpio35", "gpio34"] * 2 else []

    lines = {"supply": STEADY, 34: pulses((100, 200), (300, 350)), 35: pulses((100.5, 210), (300.5, 360))}
    return exact_loop(chip(EXACT_LEVELS, EXACT_LEVELS), answer, 500 * US, lambda _: lines, checks=stays_low)


def test_two_pairs_of_close_events_are_tried_together():
    """Found in review: each pair was tried alone."""
    corner = two_close_pairs()
    assert corner["status"] == "inconclusive"
    (problem,) = [item["name"] for item in corner["variants"] if item["problem"]]
    assert problem.count("gpio35 before gpio34") == 2
    assert len(corner["variants"]) == 1 + 4


CROWDED = " change at nearly the same time, and more than two changes can come in more orders than anybody tries"


@pytest.mark.parametrize("third_us, orders", [(101, 13), (200, 2)])
def test_independent_close_changes_are_ordered_together(third_us, orders):
    lines = {"supply": STEADY, 34: edge(100 * US), 35: edge(100.5 * US), 36: edge(third_us * US)}
    pins = [*chip()["pins"], {"gpio": 36, "pad": "11", "input": LEVELS}]
    histories = set()

    def answer(inputs):
        rises = {event.channel: event.at_ns for event in inputs if event.channel.startswith("gpio") and event.value}
        if len(rises) == 3:
            histories.add(tuple(tuple(channel for channel in sorted(rises) if rises[channel] == tick)
                                for tick in sorted(set(rises.values()))))
        return []

    corner = exact_loop(coupling(pins=pins), answer, 500 * US, lambda _: lines)
    assert corner["status"] == "closed", corner["reasons"]
    assert len(histories) == orders


def pulse_inside_a_range(starts_us=160, ends_us=180, matters=True):
    """GPIO34 rises between 100 and 200 us, typically at 150 us. The firmware reacts if it finds GPIO35 high then."""
    def answer(inputs):
        inside = {event.channel: event.value for event in inputs if event.at_ns <= rises(inputs).get("gpio34", 0)}
        return [PadChange(400_000, 18, "1", "N")] if matters and inside.get("gpio34") and inside["gpio35"] else []

    lines = {"supply": STEADY, 34: ramp(50 * US, 250 * US), 35: pulses((starts_us, ends_us))}
    return exact_loop(chip(BAND, budget={"chips": 0}), answer, 500 * US, lambda _: lines, checks=stays_low)


@pytest.mark.parametrize("starts_us, ends_us, status", [
    (160, 180, "inconclusive"),  # A chip in the middle rises between the two edges, and neither extreme does.
    (150, 220, "closed"), (80, 180, "closed")])  # Early and late show both orders of the edge inside.
def test_range_with_two_other_changes_has_orders_that_no_extreme_shows(starts_us, ends_us, status):
    corner = pulse_inside_a_range(starts_us, ends_us, matters=status != "closed")
    assert corner["status"] == status, corner["reasons"]
    assert texts(corner) == [f"gpio34 and gpio35{CROWDED}"] * (status != "closed")


@pytest.mark.parametrize("pulse_us, status", [((150, 180), "inconclusive"), ((60, 90), "closed")])
def test_two_changes_while_the_chip_may_start_are_too_many(pulse_us, status):
    """The chip starts between 100 and 200 us. One that starts in the middle finds GPIO35 high, and no extreme does."""
    enable = {"pad": "8", "minimum_low_s": 0.0, "thresholds": BAND}
    lines = {"supply": STEADY, "enable": ramp(50 * US, 250 * US), 34: LOW, 35: pulses(pulse_us)}
    corner = exact_loop(chip(enable=enable, budget={"chips": 0}), lambda _: [], 500 * US, lambda _: lines, checks=stays_low)
    assert corner["status"] == status, corner["reasons"]
    assert texts(corner) == [f"enable and gpio35{CROWDED}"] * (status != "closed")


def test_long_chain_of_close_events_is_refused_before_anything_is_tried():
    """Found by the random campaign: 2000 edges, each within the solver's error of the next, ended in a recursion error."""
    toggles = [(0.0, 0.0), *((moment, 3.3 * level) for index in range(1000)
                             for moment, level in ((100 * US + index * 0.3 * US, index % 2), (100.1 * US + index * 0.3 * US, 1 - index % 2))),
               (1.0, 0.0)]
    device, runs = chip(EXACT_LEVELS, EXACT_LEVELS), []
    corner = exact_loop(device, lambda inputs: runs.append(inputs) or [], 500 * US, lambda _: {"supply": STEADY, 34: toggles, 35: toggles})
    assert corner["status"] == "inconclusive"
    assert names(corner) == ["refined"]
    assert len(runs) < 10


# Around a start and a switch-off

def test_input_that_changes_as_the_chip_starts_is_tried_on_both_sides_of_the_start():
    """The chip starts at 100 us with GPIO34 high for only half a microsecond. It could as well have found it low."""
    lines = {"supply": STEADY, "enable": edge(100 * US), 34: edge(99.5 * US), 35: LOW}

    def answer(inputs):
        started = next((event.at_ns for event in inputs if event.channel == "enable" and event.value), None)
        return [PadChange(300_000, 18, "1", "N")] if started and rises(inputs).get("gpio34", 0) > started else []

    corner = exact_loop(chip(enable=AT_ONCE), answer, 500 * US, lambda _: lines)
    assert corner["status"] == "inconclusive"
    assert "enable before gpio34 at 9.95e-05 s leads to another conclusion" in texts(corner)[0]
    settled = exact_loop(chip(enable=AT_ONCE), answer, 500 * US, lambda _: {**lines, 34: edge(50 * US)})
    assert (settled["status"], names(settled)) == ("closed", ["refined"])


def pulse_until_the_start(ends_us=149.5):
    """The chip starts at 150 us, and the firmware reacts if it ever sees GPIO34 high."""
    lines = {"supply": STEADY, "enable": edge(150 * US), 34: pulses((50, ends_us)), 35: LOW}

    def answer(inputs):
        return [PadChange(300_000, 18, "1", "N")] if "gpio34" in rises(inputs) else []

    return exact_loop(chip(enable=AT_ONCE), answer, 500 * US, lambda _: lines, checks=stays_low)


@pytest.mark.parametrize("ends_us, status", [(149.5, "inconclusive"), (150.5, "inconclusive"), (147, "closed")])
def test_pulse_that_ends_as_the_chip_starts_can_still_be_there(ends_us, status):
    """Found in review: the chip finds the same level as before the pulse, so nothing seemed to be uncertain."""
    corner = pulse_until_the_start(ends_us)
    assert corner["status"] == status, corner["reasons"]


def until_off(inputs, answer_ns):
    """GPIO18 goes high a fixed time after a rise of GPIO34, if the chip is still on by then."""
    off, answers = switched_off(inputs), rises(inputs).get("gpio34", 10**9) + answer_ns
    return [PadChange(answers, 18, "1", "N"), PadChange(off, 18, "Z", "N")] if answers < off else []


@pytest.mark.parametrize("rises_at_us, answer_ns, status", [
    (100.5, 200, "inconclusive"),  # The chip is already off, but the input can as well have come first.
    (99.5, 1000, "inconclusive"),  # The chip is off before it answers, but it can have had 2 us for that.
    (100.5, 10_000, "closed"), (99.5, 10_000, "closed"),  # Too slow to answer in either order.
    (97.0, 10_000, "closed"), (103.0, 200, "closed")])  # The order is certain.
def test_input_that_changes_as_the_chip_switches_off_is_tried_on_both_sides(rises_at_us, answer_ns, status):
    lines = {"supply": STEADY, "enable": edge(100 * US, 3.3, 0.0), 34: edge(rises_at_us * US), 35: LOW}
    corner = exact_loop(chip(enable=AT_ONCE), lambda inputs: until_off(inputs, answer_ns), 500 * US, lambda _: lines, checks=stays_low)
    assert corner["status"] == status, corner["reasons"]
    assert (len(corner["variants"]) == 3) is (abs(rises_at_us - 100) < 2)
    if status == "inconclusive":
        assert "gpio34 before enable" in texts(corner)[0]


LAST_MOMENT = {"enable": {"pad": "8", "minimum_low_s": 0.0, "thresholds": {name: {"volts": 1.0} for name in LEVELS}}}


@pytest.mark.parametrize("rises_at_us, doubtful_if_noticed", [(100.5, True), (99.5, False)])
@pytest.mark.parametrize("execution", [True, False])
def test_chip_that_notices_a_last_event_is_judged_to_the_end_of_the_run(rises_at_us, doubtful_if_noticed, execution):
    """Found in review: one chip noticed the input just before it switched off, one did not. Either one is valid, and one
    of them gets into trouble in its next on-time."""
    lines = {"supply": STEADY, 34: edge(rises_at_us * US), 35: LOW,
             "enable": [(0.0, 3.3), (100 * US, 3.3), (100.0002 * US, 0.0), (200 * US, 0.0), (200.0002 * US, 3.3), (1.0, 3.3)]}

    def answer(inputs):
        off = switched_off(inputs)
        noticed = any(event.channel == "gpio34" and event.value and event.at_ns < off for event in inputs)
        started_again = any(event.channel == "enable" and event.value and event.at_ns > off for event in inputs)
        return silent(*[Doubt(3e-4, "the chip ran code from its flash", execution)] * (started_again and noticed == doubtful_if_noticed))

    corner = exact_loop(chip(**LAST_MOMENT), answer, 500 * US, lambda _: lines, checks=always)
    assert corner["status"] == "inconclusive"
    order = "gpio34 before enable" if doubtful_if_noticed else "enable before gpio34"
    (text,) = texts(corner)
    assert order in text and "raises a new doubt: the chip ran code from its flash" in text


@pytest.mark.parametrize("accepted, status", [(True, "closed"), (False, "inconclusive")])
def test_doubt_in_the_last_moment_is_excused_only_on_the_way_to_an_accepted_reset(accepted, status):
    """The input can have come before the switch-off. The answer to it is then doubtful, but the chip is below its range."""
    supply = {**SUPPLY, "below_range": ACCEPTED, **({} if accepted else {"operating_v": [2.0, 3.6]})}
    lines = {"supply": [(0.0, 3.3), (90 * US, 3.3), (130 * US, 2.4), (1.0, 2.4)], 34: edge(110.5 * US), 35: LOW,
             "enable": [(0.0, 3.3), (110 * US, 3.3), (110.0002 * US, 0.0), (1.0, 0.0)]}

    def answer(inputs):
        noticed = rises(inputs).get("gpio34", 10**9) < switched_off(inputs) < 10**9
        return silent(*[Doubt(109 * US, "the chip ran code from its flash", execution=True)] * noticed)

    corner = exact_loop(chip(supply=supply, **LAST_MOMENT), answer, 500 * US, lambda _: lines, checks=always)
    assert corner["status"] == status, corner["reasons"]
    assert [item["answers"] for item in corner["assumes"]] == [["the chip ran code from its flash"]] * accepted


def test_regular_output_edge_near_the_end_of_an_on_time_does_not_depend_on_any_order():
    """The firmware toggles GPIO18 on its own just before and after the chip switches off. No input decides that."""
    lines = {"supply": STEADY, "enable": edge(100 * US, 3.3, 0.0), 34: edge(99.5 * US), 35: LOW}

    def answer(inputs):
        off = switched_off(inputs)
        toggles = [PadChange(at_ns, 18, str(index % 2), "N") for index, at_ns in enumerate(range(98_000, 104_000, 700))]
        return [*(change for change in toggles if change.at_ns < off), *([PadChange(off, 18, "Z", "N")] if off < 10**9 else [])]

    corner = exact_loop(chip(enable=AT_ONCE), answer, 500 * US, lambda _: lines, checks=always)
    assert (corner["status"], len(corner["variants"])) == ("closed", 3), corner["reasons"]


def test_supply_that_passes_the_detector_before_it_switches_the_chip_off_does_so_in_that_order():
    """Both watch the same voltage, so their order is certain however steep it falls."""
    supply = {**SUPPLY, "detector_v": [2.4, 2.6], "below_range": ACCEPTED}
    lines = {"supply": [(0.0, 3.3), (100 * US, 3.3), (100.5 * US, 0.0), (1.0, 0.0)], 34: LOW, 35: LOW}

    def answer(inputs):
        trip = next((event.at_ns for event in inputs if event.channel == "detector" and event.value == 1), None)
        off = switched_off(inputs)
        return [PadChange(trip + 10, 18, "0", "N"), PadChange(off, 18, "Z", "N")] if off < 10**9 and trip else []

    corner = exact_loop(chip(supply=supply), answer, 500 * US, lambda _: lines, checks=always)
    assert corner["status"] == "closed", corner["reasons"]
    assert names(corner) == ["refined", "all outputs low below its range", "all outputs high below its range"]


# Switching points

def test_two_inputs_on_one_ramp_can_switch_far_apart():
    """Found in review: both early or both late, the inputs always agree. One early and one late, they do not."""
    def answer(inputs):
        seen = rises(inputs)
        apart = abs(seen["gpio34"] - seen["gpio35"]) if len(seen) == 2 else 0
        return [PadChange(400_000, 18, "1", "N")] if apart > 1000 else []

    slope = {"supply": STEADY, 34: ramp(100 * US, 200 * US), 35: ramp(100 * US, 200 * US)}
    corner = exact_loop(chip(BAND, BAND, budget={"chips": 0}), answer, 500 * US, lambda _: slope)
    assert corner["status"] == "inconclusive"
    failing = {item["name"] for item in corner["variants"] if item["problem"]}
    assert failing == {"gpio34 rising early, gpio35 rising late", "gpio34 rising late, gpio35 rising early"}


@pytest.mark.parametrize("shortest_us, status", [(45, "closed"), (55, "inconclusive"), (145, "inconclusive"), (155, "closed")])
def test_one_input_can_switch_early_one_way_and_late_the_other(shortest_us, status):
    """A pulse on slow edges lasts 50 to 150 us, depending on the chip. All early or all late it always lasts 100 us."""
    def answer(inputs):
        edges = [event.at_ns for event in inputs if event.channel == "gpio34"][1:]
        long_enough = len(edges) == 2 and edges[1] - edges[0] > shortest_us * 1000
        return [PadChange(450_000, 18, "1", "N")] if long_enough else []

    hill = [(0.0, 0.0), (50 * US, 0.0), (150 * US, 3.3), (150.001 * US, 3.3), (250 * US, 0.0), (1.0, 0.0)]
    corner = exact_loop(chip(BAND), answer, 500 * US, lambda _: {"supply": STEADY, 34: hill, 35: LOW})
    assert corner["status"] == status, corner["variants"]


def shares(*points):
    """A net that moves in straight lines between these shares of the supply, 20 us apart, from 100 us on."""
    corners = [(100 * US + 20 * US * index, 3.3 * share) for index, share in enumerate(points)]
    return [(0.0, corners[0][1]), *corners, (1.0, corners[-1][1])]


@pytest.mark.parametrize("net, turns", [
    ((0, 0.3, 0), True), ((0, 0.4, 0, 0.3, 0), True),  # Some chips notice both pulses, some one, some none.
    ((0, 0.35, 0.3, 1), True),  # A ripple on a slow edge. A chip that switches at 32 % notices the way back, too.
    ((0, 1, 0.7, 1), True),
    ((0, 0.35, 0.349, 1), True),  # 3.3 mV, and these circuits have no error.
    ((0, 1, 0.2, 1, 0.2, 1), False)])  # Every chip notices both dips.
def test_net_that_turns_around_between_the_levels_has_no_certain_edges(net, turns):
    """Found by the random campaign: a chip in the middle of the range can count other edges than one at either end."""
    corner = exact_loop(chip(BAND), lambda _: [], 500 * US, lambda _: {"supply": STEADY, 34: shares(*net), 35: LOW})
    assert corner["status"] == ("inconclusive" if turns else "closed"), corner["variants"]
    assert all("gpio34 turns around between its guaranteed levels" in text for text in texts(corner))


@pytest.mark.parametrize("error_v, status", [(3e-3, "inconclusive"), (4e-3, "closed")])
def test_turn_below_the_error_of_the_solver_is_none_and_the_report_says_how_small_that_is(error_v, status):
    """Found in review: turns of up to 1 % of the undefined range went unnoticed, and nobody was told. This one has 3.3 mV."""
    lines = {"supply": STEADY, 34: shares(0, 0.35, 0.349, 1), 35: LOW}
    corner = exact_loop(chip(BAND), lambda _: [], 500 * US, lambda _: lines, error_v=error_v)
    assert corner["status"] == status, corner["reasons"]
    assert corner["estimates"]["smallest_turn_v"] == error_v


def test_net_that_turns_around_while_the_chip_is_off_does_not_matter():
    lines = {"supply": STEADY, "enable": edge(300 * US), 34: shares(0, 0.4, 0), 35: LOW}
    assert exact_loop(chip(BAND, enable=AT_ONCE), lambda _: [], 500 * US, lambda _: lines)["status"] == "closed"


def more_ways_than_the_budget():
    lines = {"supply": STEADY, 34: ramp(100 * US, 200 * US), 35: ramp(150 * US, 250 * US)}
    return exact_loop(chip(BAND, BAND, budget={"variants": 3}), lambda _: [], 500 * US, lambda _: lines, checks=always)


@pytest.mark.parametrize("ends_us, turns", [(299.5, True), (297, False)])
def test_net_that_has_just_turned_around_when_the_chip_starts_still_matters(ends_us, turns):
    """The solver's error can bring the end of that into the on-time of the chip."""
    half = [(0.0, 0.0), ((ends_us - 60) * US, 0.0), ((ends_us - 20) * US, 3.3 * 0.4), (ends_us * US, 3.3 * 0.25), ((ends_us + 0.001) * US, 0.0), (1.0, 0.0)]
    corner = exact_loop(chip(BAND, enable=AT_ONCE), lambda _: [], 500 * US, lambda _: {"supply": STEADY, "enable": edge(300 * US), 34: half, 35: LOW})
    assert corner["status"] == ("inconclusive" if turns else "closed"), corner["reasons"]


def test_more_combinations_than_the_budget_leave_the_result_open():
    """Every loop counts. Found in review: with a budget of one, two histories ran."""
    corner = more_ways_than_the_budget()
    assert corner["status"] == "inconclusive"
    assert texts(corner) == [("the level at which gpio34 rises and the level at which gpio35 rises can be settled in 4 ways, but only 3 "
                              "of the 3 variants in the budget are left")]
    assert names(corner) == ["refined"]
    pair = {"supply": STEADY, 34: edge(100 * US), 35: edge(100.5 * US)}
    for variants, tried in ((1, 0), (2, 2)):
        corner = exact_loop(chip(budget={"variants": variants}), lambda _: [], 500 * US, lambda _: pair)
        assert len(corner["variants"]) == 1 + tried
        assert (corner["status"] == "closed") is bool(tried)


def test_too_many_open_orders_are_counted_before_anything_is_tried():
    """Found by the second campaign: forty pairs of close events have 10^12 orders, and the engine made a list of them."""
    pairs = [(10 * index, 10 * index + 5) for index in range(1, 21)]
    lines = {"supply": STEADY, 34: pulses(*pairs), 35: pulses(*((start + 0.5, end + 0.5) for start, end in pairs))}
    corner = exact_loop(chip(EXACT_LEVELS, EXACT_LEVELS), lambda _: [], 500 * US, lambda _: lines)
    assert corner["status"] == "inconclusive"
    assert "can be settled in more than 1000000 ways" in texts(corner)[0]


@pytest.mark.parametrize("deadline_us, status", [(300, "closed"), (228, "inconclusive")])
def test_any_number_of_solvers_gives_the_same_report(deadline_us, status):
    """Loops and solutions that do not depend on each other run side by side and end in any order. Nothing in the report may
    depend on that, neither a time nor a reason nor the count of what was done."""
    draw = Random(7)

    def answer(inputs):
        Event().wait(draw.uniform(0, 0.004))
        return [PadChange(20_000, 18, "X", "N"), PadChange(30_000, 18, "0", "N"), *answer_after(100, gpio=18)(inputs)]

    pins = [{**OUTPUT, "unknown": ACCEPTED}, {"gpio": 34, "pad": "9", "input": BAND}, {"gpio": 35, "pad": "10", "input": BAND}]
    lines = {"supply": STEADY, 34: ramp(100 * US, 140 * US), 35: ramp(300 * US, 350 * US)}
    reports = [exact_loop(coupling(pins=pins, shortest_pulse_s=3 * US, budget={"solvers": solvers}), answer, 500 * US, lambda _: lines,
                          checks=by(deadline_us, gpio=18)) for solvers in (1, 2, 5, 16)]
    assert reports[0]["status"] == status, reports[0]["reasons"]
    assert reports[0]["effort"]["margin_runs"] > (100 if status == "closed" else 5)
    assert reports[0] == reports[1] == reports[2] == reports[3]


def test_chips_between_the_extremes_are_sampled():
    """Found by the random campaign: firmware that only accepts a gap of 30 to 60 us, which no combination of extremes has."""
    def answer(inputs):
        seen = rises(inputs)
        gap = seen["gpio35"] - seen["gpio34"] if len(seen) == 2 else 0
        return [PadChange(450_000, 18, "1", "N")] if 30_000 < gap < 60_000 else []

    slope = {"supply": STEADY, 34: ramp(100 * US, 300 * US), 35: ramp(100 * US, 300 * US)}
    without = exact_loop(chip(BAND, BAND, budget={"chips": 0}), answer, 500 * US, lambda _: slope, checks=stays_low)
    assert without["status"] == "closed", without["reasons"]
    corner = exact_loop(chip(BAND, BAND), answer, 500 * US, lambda _: slope, checks=stays_low)
    assert corner["status"] == "inconclusive"
    assert "gpio34 rising at" in texts(corner)[0]


def test_certain_switching_points_need_no_sample():
    corner = exact_loop(chip(), lambda _: [], 500 * US, lambda _: {"supply": STEADY, 34: edge(100 * US), 35: LOW})
    assert names(corner) == ["refined"]


@pytest.mark.parametrize("range_us, status", [(1.6, "inconclusive"), (0.8, "closed")])
def test_extremes_are_tried_even_if_they_move_an_event_by_less_than_the_tolerance(range_us, status):
    """The firmware looks 0.6 us after a typical chip switches. A late one switches after that, or before."""
    line = ramp(100 * US, (100 + 2 * range_us) * US)
    looks_ns = round((100 + range_us + 0.6) * 1000)

    def answer(inputs):
        return [PadChange(450_000, 18, "1", "N")] if rises(inputs).get("gpio34", 10**9) > looks_ns else []

    corner = exact_loop(chip(BAND, budget={"chips": 0}), answer, 500 * US, lambda _: {"supply": STEADY, 34: line, 35: LOW}, checks=stays_low)
    assert corner["checks"][0]["status"] == ("unknown" if status == "inconclusive" else "pass")
    assert corner["status"] == status, corner["variants"]


def test_facts_of_an_alternative_are_settled_too():
    """GPIO35 rises slowly before the chip starts. A chip that starts early finds it on its way."""
    enable = {"pad": "8", "minimum_low_s": 0.0, "thresholds": BAND}
    lines = {"supply": STEADY, "enable": ramp(100 * US, 300 * US), 34: LOW, 35: ramp(140 * US, 180 * US)}

    def answer(inputs):
        started = next((event.at_ns for event in inputs if event.channel == "enable" and event.value), None)
        return [PadChange(450_000, 18, "1", "N")] if started and rises(inputs).get("gpio35", 0) > started + 15_000 else []

    corner = exact_loop(chip(second=BAND, enable=enable), answer, 500 * US, lambda _: lines)
    assert corner["status"] == "inconclusive"
    assert any("enable rising early" in item["name"] and "gpio35 rising late" in item["name"] and item["problem"] for item in corner["variants"])


def test_order_that_is_only_open_for_a_late_chip_is_tried_too():
    """GPIO34 switches at 100 to 200 us. Only at its latest does it meet the edge of GPIO35."""
    lines = {"supply": STEADY, 34: ramp(50 * US, 250 * US), 35: edge(200.5 * US)}
    corner = exact_loop(chip(BAND), first_is_35, 500 * US, lambda _: lines, checks=stays_low)
    assert corner["status"] == "inconclusive"
    assert "gpio34 rising late, gpio35 before gpio34 at 0.0002 s" in texts(corner)[0]


# Unknown pads

def test_unknown_pads_are_not_all_low_or_all_high():
    """Two outputs nobody can state for a while. The check only fails if they differ."""
    pins = [{"gpio": 34, "pad": "9", "input": LEVELS}, {**OUTPUT, "unknown": ACCEPTED},
            {"gpio": 19, "pad": "31", "output": DRIVE, "unknown": ACCEPTED}]

    def answer(_):
        return [PadChange(at_ns, gpio, drive, "N") for gpio in (18, 19) for at_ns, drive in ((100_000, "X"), (200_000, "0"))]

    def differ(drives):
        levels = [next((level for time, level in reversed(drives[gpio]) if time <= 150 * US), "Z") for gpio in (18, 19)]
        return [{"id": "equal", "status": "pass" if levels[0] == levels[1] else "fail"}]

    corner = exact_loop(coupling(pins=pins), answer, 500 * US, lambda _: {"supply": STEADY, 34: LOW}, checks=differ)
    assert corner["status"] == "inconclusive"
    assert {item["name"] for item in corner["variants"] if item["problem"]} == {
        f"gpio18 unknown as {one}, gpio19 unknown as {other}" for one, other in permutations(("low", "released", "high"), 2)}
    assert [item["verified"] for item in corner["unknown_states"]] == [False, False]


def divided_pad(share=0.4):
    """Nobody can state GPIO18 for 100 us, and GPIO34 watches it through a divider."""
    def lines(drives):
        corners = [(0.0, 0.0)]
        for time, level in drives[18][1:]:
            corners += [(time, corners[-1][1]), (time + 1e-9, 3.3 * share * (level == "1"))]
        return {"supply": STEADY, 34: [*corners, (1.0, corners[-1][1])], 35: LOW}

    pins = [{"gpio": 34, "pad": "9", "input": BAND}, {"gpio": 35, "pad": "10", "input": BAND}, {**OUTPUT, "unknown": ACCEPTED}]
    return exact_loop(coupling(pins=pins), lambda _: [PadChange(100_000, 18, "X", "N"), PadChange(200_000, 18, "0", "N")], 500 * US,
                      lines, checks=always)


@pytest.mark.parametrize("share, words", [
    (1.0, "gpio18 unknown as high changes what the chip sees at its inputs"),
    # Found in review: the typical threshold misses it, and a valid one of 30 % does not.
    (0.4, "gpio18 unknown as high raises a new doubt: gpio34 turns around between its guaranteed levels"),
    (0.1, None)])
def test_unknown_pad_must_not_reach_the_chip(share, words):
    """What the firmware makes of it could then depend on the time at which the pad changes."""
    corner = divided_pad(share)
    assert corner["status"] == ("inconclusive" if words else "closed"), corner["reasons"]
    if words:
        assert words in texts(corner)[0]


# Power and enable

def test_chip_does_not_start_when_power_and_enable_cross_at_the_same_instant():
    """Found in review: it was switched on and off in one nanosecond, and the script left it on."""
    levels = {name: {"volts": 1.0} for name in LEVELS}
    device = chip(enable={"pad": "8", "minimum_low_s": 0.0, "thresholds": levels},
                  supply={**SUPPLY, "on_v": 2.0, "off_v": 2.0, "operating_v": [2.0, 3.6]})
    lines = {"supply": [(0.0, 0.0), (150 * US, 2.0), (250 * US, 3.3), (1.0, 3.3)], 34: LOW, 35: LOW,
             "enable": [(0.0, 3.3), (149 * US, 2.0), (151 * US, 0.0), (1.0, 0.0)]}
    corner = exact_loop(device, lambda _: [], 500 * US, lambda _: lines)
    assert [(row["at_ns"], row["value"]) for row in corner["inputs"] if row["channel"] == "enable"] == [(0, 0)]
    assert corner["chip_on"] == []
    assert corner["status"] == "inconclusive"
    assert "less time than the solver can resolve" in texts(corner)[0]


def high_until_off(inputs):
    off = switched_off(inputs)
    return [PadChange(20_000, 18, "1", "N"), *([PadChange(off, 18, "Z", "N")] if off < 10**9 else [])]


@pytest.mark.parametrize("minimum_low_us, status", [(20, "inconclusive"), (0.5, "closed")])
def test_chip_may_take_the_whole_minimum_low_time_to_notice_its_enable(minimum_low_us, status):
    """The datasheet guarantees a reset only after that time, however fast the edge is."""
    enable = {"pad": "8", "minimum_low_s": minimum_low_us * US, "thresholds": LEVELS}
    lines = {"supply": STEADY, "enable": edge(100 * US, 3.3, 0.0), 34: LOW, 35: LOW}

    def released(drives):
        return [{"id": "released", "status": "pass" if drives[18][-1][0] < 110 * US else "fail"}]

    corner = exact_loop(chip(enable=enable), high_until_off, 500 * US, lambda _: lines, checks=released)
    assert corner["status"] == status, corner["variants"]
    assert [item["name"] for item in corner["variants"] if item["problem"]] == ["enable falling late"] * (status != "closed")


def test_enable_that_is_low_before_the_power_comes_holds_the_chip_from_the_start():
    """Only a chip that runs takes time to notice it."""
    enable = {"pad": "8", "minimum_low_s": 20 * US, "thresholds": LEVELS}
    lines = {"supply": ramp(100 * US, 110 * US), "enable": edge(50 * US, 3.3, 0.0), 34: LOW, 35: LOW}
    corner = exact_loop(chip(enable=enable), lambda _: [], 500 * US, lambda _: lines)
    assert corner["status"] == "closed", corner["reasons"]
    assert corner["chip_on"] == []


# What the solver could have missed

def pulse_between_two_samples(shortest_us=1.0):
    pulse = [(0.0, 0.0), (101 * US, 0.0), (101.001 * US, 3.3), (102 * US, 3.3), (102.001 * US, 0.0), (1.0, 0.0)]
    return exact_loop(chip(shortest_pulse_s=shortest_us * US), lambda _: [], 500 * US, lambda _: {"supply": STEADY, 34: pulse, 35: LOW},
                      samples=50, corners=False)


def test_pulse_between_two_samples_is_not_certified():
    """Found in review: neither the first nor the finer solver sees it, so both agree that nothing happened."""
    corner = pulse_between_two_samples()
    assert corner["status"] == "inconclusive"
    assert texts(corner) == ["the solver's steps are too long to see every pulse of 1 µs"]
    # With 2.5 us steps nothing shorter than 5 us is claimed, and the report says so.
    corner = pulse_between_two_samples(shortest_us=5.0)
    assert corner["status"] == "closed"
    assert corner["estimates"]["shortest_seen_s"] == pytest.approx(5e-6)


def edge_at_the_end(at_us=500.5, checks=stays_low):
    """The firmware answers an edge near the end of the run after 0.1 us."""
    return exact_loop(chip(), answer_after(0.1, gpio=18), 500 * US, lambda _: {"supply": STEADY, 34: edge(at_us * US), 35: LOW}, checks=checks)


@pytest.mark.parametrize("at_us, status", [(498.5, "closed"), (499.5, "inconclusive"), (500.5, "inconclusive"), (501.5, "closed")])
def test_event_at_the_end_of_the_run_counts_if_a_check_sees_its_answer(at_us, status):
    """Found in review: an event just after the end could as well have come just before it. So the firmware hears of it."""
    corner = edge_at_the_end(at_us)
    assert corner["status"] == status, corner["reasons"]
    assert corner["checks"][0]["status"] == {"closed": "fail" if at_us < 500 else "pass"}.get(status, "fail" if at_us < 500 else "unknown")
    assert [row["at_ns"] for row in corner["inputs"] if row["value"] and row["at_ns"]] == ([round(at_us * 1000)] if at_us < 500 else [])
    assert edge_at_the_end(at_us, checks=always)["status"] == "closed"


@pytest.mark.parametrize("band_us, status", [((502.2, 504.8), "inconclusive"), ((504.6, 504.8), "closed")])
def test_what_is_open_after_the_end_counts_as_far_as_it_can_truly_come_before_it(band_us, status):
    """The input rises after the end, and 2.7 us earlier in the finer loop, so it truly comes 3.6 us earlier. This chip then sees
    it at 501.2 us at last, but with a slow edge another one already at 498.6 us, and its answer fails the check."""
    device, (start_us, end_us) = chip(), band_us
    slope_us = 5 * (end_us - start_us)  # The undefined range is a fifth of the supply.

    def circuit_for(variant):
        begins_us = start_us - 2 * (end_us - start_us) - 2.7 * variant.refined
        return ExactCircuit(device, 500 * US, lambda _: {"supply": STEADY, 34: ramp(begins_us * US, (begins_us + slope_us) * US), 35: LOW}, variant,
                            checks=stays_low)

    (corner,) = couple_corners({"nominal": Setup(device, ScriptedGuest(device, answer_after(0.1, gpio=18)), circuit_for)}, 500 * US)["corners"]
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        assert "gpio34 rising" in texts(corner)[0]


def boots_sometimes(nominal_us, finer_us, looks):
    """GPIO18 rises at one of these times, or never. Which one depends on 0.4 us of the chip's start, as with a real boot."""
    device = coupling(pins=[OUTPUT], enable={"pad": "2", "thresholds": EXACT_LEVELS, "minimum_low_s": 0.0}, shortest_pulse_s=3 * US)

    def answer(inputs):
        started = next((event.at_ns for event in inputs if event.channel == "enable" and event.value), None)
        at_us = None if started is None else finer_us if started > 100_200 else nominal_us
        return rhythm(at_us) if at_us else []

    setup = Setup(device, ScriptedGuest(device, answer), lambda variant: ExactCircuit(
        device, 500 * US, lambda _: {"supply": STEADY, "enable": edge((100.4 if variant.refined else 100) * US)}, variant, checks=looks))
    (corner,) = couple_corners({"nominal": setup}, 500 * US)["corners"]
    return corner


@pytest.mark.parametrize("nominal_us, finer_us, who, status", [
    (None, 500.4, "finer", "inconclusive"), (None, 501.6, "finer", "closed"), (None, 300, "finer", "inconclusive"),
    (500.4, None, "nominal", "inconclusive"), (501.6, None, "nominal", "closed"), (300, None, "nominal", "inconclusive")])
def test_change_that_only_one_of_the_two_solvers_loops_has_must_not_belong_to_the_run(nominal_us, finer_us, who, status):
    """Found in review. The start of the chip is 0.53 us off, and nobody sees 1 us more. So nothing is off by more than 1.53 us."""
    corner = boots_sometimes(nominal_us, finer_us, always)
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        (text,) = texts(corner)
        assert text == (f"only the {who} loop changes gpio18 at {(nominal_us or finer_us) * US:.9g} s. That can be 1.53 µs off, and the run ends at "
                        "0.0005 s, so nobody can say whether the run has this change. The changes of a pin are matched one after the other, so the two "
                        "loops may already differ before")


def test_time_can_be_off_by_what_the_finer_loop_shows_and_by_what_nobody_sees():
    """Found in review: the report said 1 us, and the guide as well."""
    corner = boots_sometimes(300, 300.4, always)
    assert corner["status"] == "closed", corner["reasons"]
    assert corner["estimates"]["known_to_s"] == pytest.approx((0.4 * 4 / 3 + 1) * US, rel=1e-3)


def test_emulated_time_past_the_end_of_the_run_counts():
    """Found in review. The loop goes on for 10 us after the end of the run."""
    corner = exact_loop(chip(), lambda _: [], 500 * US, lambda _: {"supply": STEADY, 34: LOW, 35: LOW})
    assert corner["effort"]["emulated_s"] == pytest.approx(corner["effort"]["guest_runs"] * 510 * US)
    for emulated_us, status in ((505, "unfinished"), (515, "closed")):
        corner = exact_loop(chip(budget={"emulated_s": emulated_us * US}), lambda _: [], 500 * US, lambda _: {"supply": STEADY, 34: LOW, 35: LOW})
        assert corner["status"] == status, corner["reasons"]


@pytest.mark.parametrize("volts, later, status", [(3.151, 3.151, "inconclusive"), (3.149, 3.149, "inconclusive"), (3.151, 3.3, "inconclusive"),
                                                  (3.151, 3.0, "inconclusive"), (3.16, 3.16, "closed"), (3.14, 3.14, "closed")])
def test_supply_that_starts_beside_a_level_can_be_on_either_side_of_it(volts, later, status):
    """Found in review: at 3.151 V the detector's level of 3.150 V seemed to be passed, and at 3.149 V not. The solver is 3.3 mV off."""
    corner = exact_loop(coupling(pins=[OUTPUT], supply={**SUPPLY, "detector_v": [3.15]}, shortest_pulse_s=3 * US), lambda _: [], 500 * US,
                        lambda _: {"supply": [(0.0, volts), (200 * US, volts), (201 * US, later), (1.0, later)]}, error_v=0.0033, checks=always)
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        assert any(text.startswith("supply begins as close to its detector level as 1 mV and stays there for ") and
                   "That is known to 3.3 mV, so nobody can say on which side of it" in text for text in texts(corner)), texts(corner)


def test_supply_that_starts_exactly_as_far_from_a_level_as_the_solver_can_be_off():
    """Found in review. It moves closer from there, so it does not leave."""
    detector = {**SUPPLY, "detector_v": [3.125]}
    corner = exact_loop(coupling(pins=[OUTPUT], supply=detector, shortest_pulse_s=3 * US), lambda _: [], 500 * US,
                        lambda _: {"supply": [(0.0, 3.12109375), (1.0, 3.123046875)]}, error_v=0.00390625, checks=always)
    assert corner["status"] == "inconclusive"
    assert "supply begins as close to its detector level as 3.91 mV and stays there for 505 µs" in texts(corner)[0]


@pytest.mark.parametrize("volts, status", [(0.824, "inconclusive"), (0.826, "inconclusive"), (0.81, "closed")])
def test_input_that_lies_beside_a_guaranteed_level_when_the_chip_starts(volts, status):
    """Low is anything below 0.825 V. Closer to it than the solver's error, another valid chip may find the input high."""
    corner = exact_loop(chip(BAND, LEVELS), lambda _: [], 500 * US, lambda _: {"supply": STEADY, 34: [(0.0, volts), (1.0, volts)], 35: LOW},
                        error_v=0.0033, checks=always)
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        assert "gpio34 begins as close to its guaranteed low level as 1 mV" in texts(corner)[0]
        assert "list GPIO34 under ignored if the loop can do without it" in texts(corner)[0]


@pytest.mark.parametrize("lasts_us, status", [(0.9, "closed"), (1.1, "inconclusive")])
def test_time_beside_a_level_begins_with_the_chip_and_not_with_the_next_sample(lasts_us, status):
    """Found in review. The enable passes its level at 101.25 us, and the next sample is at 102.5 us. By then the input, which was
    0.5 mV above its guaranteed high level at 100 us, has left the 3.3 mV that the solver can be off."""
    device = coupling(pins=[OUTPUT, {"gpio": 34, "pad": "9", "input": BAND}], enable={"pad": "2", "thresholds": EXACT_LEVELS, "minimum_low_s": 0.0},
                      shortest_pulse_s=4 * US)
    before_v, slope = 0.75 * 3.3 + 0.0005, 0.0028 / (1.25 + lasts_us)
    lines = {"supply": STEADY, "enable": [(0.0, 0.0), (100 * US, 0.0), (102.5 * US, 3.3), (1.0, 3.3)],
             34: [(0.0, before_v - 100 * slope), (150 * US, before_v + 50 * slope), (160 * US, 3.3), (1.0, 3.3)]}
    corner = exact_loop(device, lambda _: [], 500 * US, lambda _: lines, error_v=0.0033, checks=always)
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        assert "gpio34 begins as close to its guaranteed high level as 1.99 mV and stays there for 1.1 µs" in texts(corner)[0]


@pytest.mark.parametrize("lone_us, deadline_us, status", [
    (None, 201.7, "inconclusive"), (None, 201.9, "closed"), (502.5, 300, "inconclusive"), (502.7, 300, "closed")])
def test_finer_loop_that_wavers_can_point_beside_the_true_time(lone_us, deadline_us, status):
    """Found in review and by the second campaign. The firmware of the finer loop was told 99.7 us, and its circuit then shows 100.6 us.
    The nominal loop has 100 us. So the input truly comes at 100.8 us, and up to 1 us later, and GPIO18 rises by 201.8 us. But the
    pads of the finer loop point to 199.6 us, and 0.9 us were left over there, which are 1.2 us in full."""
    device = coupling(pins=[OUTPUT, {**OUTPUT, "gpio": 19, "pad": "31"}, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}], shortest_pulse_s=4 * US)

    def answer(inputs):
        rise_ns = rises(inputs).get("gpio34")
        return [] if not rise_ns else [PadChange(rise_ns + 100_000, 18, "1", "N"), *(rhythm(lone_us, gpio=19) if lone_us and rise_ns < 99_900 else [])]

    def wavering(drives):
        answered = driven(drives, 18)
        return {"supply": STEADY, 34: edge((100 if not answered else 99.7 if answered[0] >= 200 else 100.6) * US)}

    setup = Setup(device, ScriptedGuest(device, answer), lambda variant: ExactCircuit(
        device, 500 * US, wavering if variant.refined else lambda _: {"supply": STEADY, 34: edge(100 * US)}, variant, checks=by(deadline_us, gpio=18)))
    (corner,) = couple_corners({"nominal": setup}, 500 * US)["corners"]
    assert corner["estimates"]["finer_left_s"] == pytest.approx(1.2 * US, rel=1e-3)
    assert corner["estimates"]["known_to_s"] == pytest.approx((0.4 + 1.2 + 1) * US, rel=1e-3)
    assert corner["status"] == status, corner["reasons"]


def test_shift_of_a_finer_loop_that_has_other_events_is_not_zero():
    """Found by the random campaign: an oscillation that drifts loses its last edge, and the report said it did not move."""
    device = chip()

    def circuit_for(variant):
        late_s = 2.5 * US if variant.refined else 0.0
        square = [(0.0, 0.0), *((moment * US + late_s * index, volts) for index, moment in enumerate((100, 200, 300, 400, 498), 1)
                                for moment, volts in ((moment, 3.3 * (1 - index % 2)), (moment + 2e-4, 3.3 * (index % 2)))), (1.0, 3.3)]
        return ExactCircuit(device, 500 * US, lambda _: {"supply": STEADY, 34: square, 35: LOW}, variant, checks=always)

    (corner,) = couple_corners({"nominal": Setup(device, ScriptedGuest(device, lambda _: []), circuit_for)}, 500 * US)["corners"]
    refined = corner["variants"][0]
    assert (refined["name"], refined["same_events"], refined["same_checks"]) == ("refined", False, True)
    assert corner["estimates"]["loop_shift_s"] == pytest.approx(10 * US, abs=2e-9)
    assert corner["estimates"]["refined_shift_s"] is None


# The same rules for every run

@pytest.mark.parametrize("only_in, words", [("repeat", "repeat 2"), ("fresh", "a fresh run of both sides")])
def test_doubt_that_only_a_verifying_run_raises_counts(only_in, words):
    """Found in review: the repeats and the fresh run were compared by their events alone."""
    runs = []
    lines = {"supply": STEADY, 34: LOW, 35: LOW}

    def answer(inputs):
        runs.append(inputs)
        # A loop whose input never changes needs one run, so the runs are those of the loop, its repeat, and the fresh one.
        return silent(*[Doubt(1e-4, "an access that no model covers")] * (len(runs) == {"repeat": 2, "fresh": 3}[only_in]))

    corner = exact_loop(chip(), answer, 500 * US, lambda _: lines)
    assert corner["status"] == "inconclusive"
    assert f"{words} raises a new doubt: an access that no model covers" in texts(corner)


def test_doubt_that_a_repeat_raises_earlier_counts_from_then_on():
    """Found in review: the repeat's doubt has the words of the first one, so its earlier time was lost."""
    runs = []

    def answer(inputs):
        runs.append(inputs)
        return silent(Doubt((100 if len(runs) == 2 else 300) * US, "an access that no model covers"))

    corner = exact_loop(chip(), answer, 500 * US, lambda _: {"supply": STEADY, 34: LOW, 35: LOW})
    assert corner["reasons"] == [{"time_s": pytest.approx(1e-4), "text": "an access that no model covers"}]


def test_reason_starts_at_the_earliest_time_at_which_it_matters():
    """Found in review: of two doubts in the same words the first one found was kept, not the earliest."""
    doubts = [Doubt(at_us * US, "an access that no model covers") for at_us in (400, 200, 300)]
    corner = exact_loop(chip(), lambda _: silent(*doubts), 500 * US, lambda _: {"supply": STEADY, 34: LOW, 35: LOW})
    assert corner["reasons"] == [{"time_s": pytest.approx(2e-4), "text": "an access that no model covers"}]
    assert corner["inconclusive_from_s"] == pytest.approx(2e-4)


@pytest.mark.parametrize("late, words", [
    (lambda run: replace(run, doubts=(Doubt(3e-4, "an access that no model covers"),)), "raises a new doubt: an access"),
    (lambda run: replace(run, resets=(Reset(300_000, "watchdog", "TG0WDT_SYS", "digital"),)), "resets the chip in another way"),
    (lambda run: replace(run, pads=(*run.pads, PadChange(300_000, 34, "1", "N"))), "raises a new doubt: GPIO34 drives")])
def test_every_loop_is_judged_by_the_same_rules(late, words):
    """A chip that switches late does something no check looks at."""
    def answer(inputs):
        run = GuestRun(tuple(PadChange(0, gpio, "Z", "N") for gpio in (18, 34, 35)))
        return late(run) if rises(inputs).get("gpio34", 0) > 160_000 else run

    corner = exact_loop(chip(BAND), answer, 500 * US, lambda _: {"supply": STEADY, 34: ramp(100 * US, 200 * US), 35: LOW},
                        checks=always)
    assert corner["status"] == "inconclusive"
    (text,) = texts(corner)
    assert text.startswith("the loop with gpio34 rising late") and words in text
    assert corner["checks"] == [{"id": "always", "status": "unknown"}]


@pytest.mark.parametrize("restart_us, minimum_low_us, status", [(99.9, 0, "closed"), (99.0, 0, "inconclusive"), (110, 40, "closed")])
def test_restart_just_before_the_chip_switches_off_ends_with_that(restart_us, minimum_low_us, status):
    """The chip switches off at 98.5 to 101.5 us, depending on its enable level. Its restart is then lost or not. If it may
    take 40 us to notice its enable, it may also restart in that time, as the pump example does in its brown-out."""
    enable = {"pad": "8", "minimum_low_s": minimum_low_us * US, "thresholds": BAND}
    lines = {"supply": STEADY, "enable": ramp(97 * US, 103 * US, 3.3, 0.0), 34: LOW, 35: LOW}

    def answer(inputs):
        off = next((event.at_ns for event in inputs if event.channel == "enable" and not event.value), 500_000)
        resets = [Reset(round(restart_us * 1000), "software", "SW_SYS", "digital"), Reset(off, "enable", "POWERON", "chip")]
        return GuestRun(tuple(PadChange(0, gpio, "Z", "N") for gpio in (18, 34, 35)),
                        resets=tuple(reset for reset in resets if reset.at_ns <= off and reset.at_ns < 500_000))

    corner = exact_loop(chip(enable=enable), answer, 500 * US, lambda _: lines,
                        checks=always)
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        assert "resets the chip in another way" in texts(corner)[0]


# Outside the operating range

@pytest.mark.parametrize("supply, status", [
    ([(0.0, 3.8), (1.0, 3.8)], "inconclusive"),  # Found in review: closed without a word.
    ([(0.0, 3.3), (100 * US, 3.3), (110 * US, 2.5), (200 * US, 2.5), (210 * US, 3.3), (1.0, 3.3)], "inconclusive"),
    ([(0.0, 3.3), (100 * US, 3.3), (200 * US, 0.0), (1.0, 0.0)], "closed"),
    ([(0.0, 3.3), (1.0, 3.3)], "closed")])
def test_execution_outside_the_operating_range_is_only_accepted_on_the_way_to_a_reset(supply, status):
    device = chip(supply={**SUPPLY, "below_range": ACCEPTED})
    corner = exact_loop(device, lambda _: [], 500 * US, lambda _: {"supply": supply, 34: LOW, 35: LOW})
    assert corner["status"] == status, corner["reasons"]
    assert bool(corner["outside_range"]) is (supply[-1][1] != 3.3 or len(supply) > 2)
    undeclared = exact_loop(chip(), lambda _: [], 500 * US, lambda _: {"supply": supply, 34: LOW, 35: LOW})
    assert undeclared["status"] == ("inconclusive" if corner["outside_range"] else "closed")


@pytest.mark.parametrize("at_us, execution, status", [(150, True, "closed"), (150, False, "inconclusive"), (50, True, "inconclusive")])
def test_doubt_about_execution_ends_with_the_reset_that_follows(at_us, execution, status):
    """Below 2.7 V the flash may answer anything. A reset ends that, but not a command that changed the flash."""
    supply = [(0.0, 3.3), (100 * US, 3.3), (200 * US, 0.0), (1.0, 0.0)]

    def answer(_):
        pads = tuple(PadChange(0, gpio, "Z", "N") for gpio in (18, 34, 35))
        return GuestRun(pads, doubts=(Doubt(at_us * US, "the supply is too low for the flash", execution=execution),))

    corner = exact_loop(chip(supply={**SUPPLY, "off_v": 0.5, "on_v": 0.5, "below_range": ACCEPTED}), answer, 500 * US,
                        lambda _: {"supply": supply, 34: LOW, 35: LOW})
    assert corner["status"] == status, corner["reasons"]


@pytest.mark.parametrize("leaves_us, assumed", [(99.5, True), (101, True), (103, False)])
def test_chip_may_run_below_its_range_for_as_long_as_the_solver_cannot_tell(leaves_us, assumed):
    """Found by the random campaign: the supply failed just after the enable switched the chip off, or just before."""
    lines = {"supply": ramp(leaves_us * US, (leaves_us + 0.001) * US, 3.3, 0.0), "enable": [
        (0.0, 3.3), (100 * US, 3.3), (100.0002 * US, 0.0), (1.0, 0.0)], 34: LOW, 35: LOW}
    declared = exact_loop(chip(supply={**SUPPLY, "below_range": ACCEPTED}, enable=AT_ONCE), lambda _: [], 500 * US, lambda _: lines, checks=always)
    assert (declared["status"], bool(declared["assumes"])) == ("closed", assumed), declared["reasons"]
    silent_about_it = exact_loop(chip(enable=AT_ONCE), lambda _: [], 500 * US, lambda _: lines, checks=always)
    assert silent_about_it["status"] == ("inconclusive" if assumed else "closed")


@pytest.mark.parametrize("back_us, status", [(99.5, "inconclusive"), (100.5, "closed"), (101.5, "closed"), (103, "closed")])
def test_supply_that_recovers_because_the_chip_switches_off_ends_the_dip_with_it(back_us, status):
    """Found with the pump example: its supply is valid again as soon as the reset stops the pump. The assumption does not
    cover a supply that recovers first, because then the chip has survived the dip."""
    supply = [(0.0, 3.3), (90 * US, 3.3), (90.001 * US, 2.8), (back_us * US, 2.8), ((back_us + 0.001) * US, 3.3), (1.0, 3.3)]
    lines = {"supply": supply, "enable": [(0.0, 3.3), (100 * US, 3.3), (100.0002 * US, 0.0), (1.0, 0.0)], 34: LOW, 35: LOW}
    corner = exact_loop(chip(supply={**SUPPLY, "below_range": ACCEPTED}, enable=AT_ONCE), lambda _: [], 500 * US, lambda _: lines, checks=always)
    assert corner["status"] == status, corner["reasons"]
    (dip,) = corner["outside_range"]
    assert (dip["ends_off"], bool(corner["assumes"])) == (status == "closed",) * 2


def test_chip_may_start_before_its_supply_is_valid_if_the_solver_cannot_tell():
    """The supply is valid 0.5 us before the enable starts the chip, and the declaration asks for no settling time."""
    lines = {"supply": ramp(99.499 * US, 99.5 * US), "enable": edge(100 * US), 34: LOW, 35: LOW}
    corner = exact_loop(chip(enable=AT_ONCE), lambda _: [], 500 * US, lambda _: lines, checks=always)
    assert corner["status"] == "inconclusive"
    assert any("outside its operating range" in text for text in texts(corner))


def test_verdict_that_rests_on_an_assumption_says_so():
    """Found in review: closed, although the chip ran from a flash without enough voltage before its reset."""
    supply = {**SUPPLY, "off_v": 0.5, "on_v": 0.5, "below_range": {"longest_s": 1e-3, "reason": "The supervisor resets it soon."}}
    corner = exact_loop(chip(supply=supply), lambda _: silent(Doubt(130 * US, "the chip ran code from its flash", execution=True)),
                        500 * US, lambda _: {"supply": ramp(100 * US, 200 * US, 3.3, 0.0), 34: LOW, 35: LOW}, checks=always)
    assert corner["status"] == "closed", corner["reasons"]
    (assumed,) = corner["assumes"]
    assert assumed == {
        "text": "the chip keeps working below 3 V until it is switched off", "reason": "The supervisor resets it soon.",
        "from_s": pytest.approx((100 + 100 * 0.3 / 3.3) * US), "longest_s": pytest.approx(100 * 2.5 / 3.3 * US),
        "lowest_v": pytest.approx(0.5), "answers": ["the chip ran code from its flash"]}
    line = in_one_line({"corner": "nominal", **corner})
    assert line.startswith("nominal: closed, assuming that the chip keeps working below 3 V until it is switched off")
    for words in ("from 0.000109091 s", "at most 75.76 µs", "down to 0.5 V", "the chip ran code from its flash", "The supervisor resets it soon."):
        assert words in line
    plain = exact_loop(chip(), lambda _: [], 500 * US, lambda _: {"supply": STEADY, 34: LOW, 35: LOW})
    assert plain["assumes"] == []
    assert in_one_line({"corner": "nominal", **plain}) == "nominal: closed"


def emulated(inputs):
    """What the emulator records of a chip that always runs from its flash, decoded like the real thing."""
    script = lab_script(inputs)
    tap, on, above = ["trace-tap 1", *initial_block({}, {}).splitlines(), "R 0 f 1 1"], True, True
    off_ns = [event.at_ns for event in inputs if event.channel == "enable" and not event.value]
    for event in inputs:
        if event.channel == "enable":
            on = bool(event.value)
            tap += [] if on or not event.at_ns else [f"R {event.at_ns} f 1 1"]
        elif event.channel == "detector":
            above, was_above = event.value >= 6, above  # The sixth level is the 2.7 V of the flash.
            use_ns = event.at_ns + 1000
            if on and was_above and not above and not any(event.at_ns <= moment <= use_ns for moment in off_ns):
                tap.append(f"U {use_ns} flash_supply 0 2550")
    return decode_run("\n".join(tap) + "\n", "trace-lab 1\n" + script, inputs, frozenset({18, 34, 35}), 500_000)


@pytest.mark.parametrize("dips, status", [("first", "closed"), ("second", "inconclusive"), ("both", "inconclusive")])
def test_excused_dip_does_not_hide_a_later_one(dips, status):
    """Found in review. The first dip ends in an accepted reset. In the second one the chip runs on from a flash without
    enough voltage, inside its own declared range."""
    first = [(100 * US, 3.3), (100.5 * US, 2.35), (118 * US, 2.35), (121 * US, 0.0), (150 * US, 0.0), (151 * US, 3.3)]
    second = [(300 * US, 3.3), (301 * US, 2.5), (320 * US, 2.5), (321 * US, 3.3)]
    supply = [(0.0, 3.3), *(first if dips != "second" else []), *(second if dips != "first" else []), (1.0, 3.3)]
    enable = [(0.0, 3.3), *([(119 * US, 3.3), (119.1 * US, 0.0), (180 * US, 0.0), (180.1 * US, 3.3)] if dips != "second" else []), (1.0, 3.3)]
    device = chip(enable={"pad": "8", "minimum_low_s": 0.0, "thresholds": {name: {"volts": 1.0} for name in LEVELS}},
                  supply={"pad": "3", "on_v": 2.0, "off_v": 2.0, "operating_v": [2.4, 3.6], "settle_s": 0.0, "below_range": ACCEPTED,
                          "detector_v": [mv / 1000 for mv in DETECTOR_MV]})
    corner = exact_loop(device, emulated, 500 * US, lambda _: {"supply": supply, "enable": enable, 34: LOW, 35: LOW})
    assert corner["status"] == status, corner["reasons"]
    found = [(round(reason["time_s"] / US), "code or data from its flash" in reason["text"]) for reason in corner["reasons"]]
    assert found == ([] if dips == "first" else [(302, True)])


@pytest.mark.parametrize("dies_us, status", [(150, "inconclusive"), (140, "closed")])
def test_outputs_below_the_operating_range_are_a_sensitivity_test(dies_us, status):
    """The firmware keeps its output low, but nobody vouches for that once the supply is below 3 V. If the output is high,
    the supply fails sooner. That moves the reset by far more than the tolerance, and only the checks decide whether it matters."""
    def lines(drives):
        loaded = any(level == "1" for _, level in drives[18])
        return {"supply": [(0.0, 3.3), (100 * US, 3.3), (120 * US, 2.9), ((dies_us if loaded else 200) * US, 1.0), (1.0, 1.0)], 34: LOW, 35: LOW}

    def released_late(drives):
        return [{"id": "released", "status": "pass" if drives[18][-1][0] > 135 * US else "fail"}]

    def answer(inputs):
        return [PadChange(1000, 18, "0", "N"), *([PadChange(switched_off(inputs), 18, "Z", "N")] if switched_off(inputs) < 10**9 else [])]

    corner = exact_loop(chip(supply={**SUPPLY, "below_range": ACCEPTED}), answer, 500 * US, lines,
                        checks=released_late if status == "closed" else stays_low)
    assert corner["status"] == status, corner["reasons"]
    assert names(corner) == ["refined", "all outputs low below its range", "all outputs high below its range"]
    if status == "closed":
        assert corner["variants"][-1]["largest_shift_s"] > 20 * US
    else:
        assert "all outputs high below its range leads to another conclusion" in texts(corner)[0]


# Budget

def test_failed_guess_does_not_buy_a_run_beyond_the_budget():
    """Found in review: the retry after a guess that the guest could not run was never counted before it ran."""
    class Two:
        def solve(self, run, _inputs):
            answered = any(pad.drive == "1" for pad in run.pads)
            return Observation((InputEvent(100, "gpio34", 1), *([] if answered else [InputEvent(200, "gpio35", 1)])))

    class Fussy:
        idle = GuestRun((PadChange(0, 18, "Z", "N"),))
        runs = 0

        def run(self, inputs):
            self.runs += 1
            if len(inputs) > 1:
                raise GuestFailure("cannot run this guess")
            return GuestRun((*self.idle.pads, PadChange(150, 18, "1", "N")))

    guest = Fussy()
    closure = close(guest, Two(), Limits(horizon_ns=1000, until_ns=1000, ends_ns=1000, tolerance_ns=1, rounds=10, events=10, emulated_ns=1000))
    assert (guest.runs, closure.guest_runs) == (1, 1)
    assert "emulated time budget" in closure.unfinished


# Controls: a safeguard against a gap that a review found is what makes the difference

def judged_by_outputs(monkeypatch):
    contradicts = Loops._contradicts

    def lenient(loops, variant, closure):
        old, new = loops.nominal.closure.run.pads, closure.run.pads
        same = variant.settled and first_difference(old, new, 3 * loops.limits.tolerance_ns) is None
        return None if same else contradicts(loops, variant, closure)

    monkeypatch.setattr(Loops, "_contradicts", lenient)


def one_fact_at_a_time(monkeypatch):
    settle = Outcomes._settle
    monkeypatch.setattr(Outcomes, "_settle", lambda outcomes, base, facts: [
        settle(outcomes, base, [fact]) for fact in facts] and [])
    monkeypatch.setattr(Outcomes, "_balance", lambda *_: None)  # The books show it at once.


def blind_to_what_a_pad_opens(monkeypatch):
    monkeypatch.setattr(Loops, "new_doubts", lambda *_: [])


def blind_while_the_chip_is_off(monkeypatch):
    seen = ChipBoundary._seen
    monkeypatch.setattr(ChipBoundary, "_seen", lambda boundary, tracks, *end: [
        item for item in seen(boundary, tracks, *end) if item[0].channel == "enable" or tracks["enable"].at(item[1].time_s)])


def blind_at_the_end(monkeypatch):
    """The firmware does not hear what happens after the end of the run."""
    gated = ChipBoundary._gated
    monkeypatch.setattr(ChipBoundary, "_gated", lambda *arguments: [item for item in gated(*arguments) if item.event.at_ns < 500_000])


def blind_to_crowds(monkeypatch):
    monkeypatch.setattr(ChipBoundary, "_crowded", lambda *_: [])


def blind_to_long_steps(monkeypatch):
    monkeypatch.setattr(Verification, "_check_steps", lambda *_: None)


def without_a_budget(monkeypatch):
    monkeypatch.setattr(Outcomes, "_affordable", lambda *_, **__: True)


@pytest.mark.parametrize("scenario, sabotage", [
    (output_that_moves_with_the_order, judged_by_outputs), (two_close_pairs, one_fact_at_a_time),
    (divided_pad, blind_to_what_a_pad_opens), (pulse_until_the_start, blind_while_the_chip_is_off),
    (edge_at_the_end, blind_at_the_end), (more_ways_than_the_budget, without_a_budget),
    (pulse_inside_a_range, blind_to_crowds), (pulse_between_two_samples, blind_to_long_steps)], ids=lambda item: item.__name__)
def test_without_the_safeguard_the_same_loop_closes(scenario, sabotage, monkeypatch):
    assert scenario()["status"] == "inconclusive"
    sabotage(monkeypatch)
    assert scenario()["status"] == "closed"
