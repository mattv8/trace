"""A closed result must hold for every chip the datasheet allows and every order the solver leaves open.

The circuits here are exact polylines, so only the boundary and the verification are under test.
"""

from dataclasses import replace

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

from tracecad.sim.firmware.corner import Setup
from tracecad.sim.firmware.couple import couple_corners
from tracecad.sim.firmware.esp32_lab import DETECTOR_MV, decode_run, lab_script
from tracecad.sim.firmware.history import (
    Doubt,
    GuestRun,
    InputEvent,
    Observation,
    PadChange,
    Reset,
)
from tracecad.sim.firmware.loop import GuestFailure, Limits, close

US = 1e-6
STEADY = [(0.0, 3.3), (1.0, 3.3)]
LOW = [(0.0, 0.0), (1.0, 0.0)]
BAND = {"low": {"supply_fraction": 0.25}, "high": {"supply_fraction": 0.75}, "rising": {"supply_fraction": 0.5},
        "falling": {"supply_fraction": 0.5}}
OUTPUT = {"gpio": 18, "pad": "30", "output": DRIVE}
ACCEPTED = {"longest_s": 1e-3, "reason": "test"}


def chip(first=LEVELS, second=LEVELS, **changes):
    """Two inputs, GPIO34 and GPIO35, and one output, GPIO18."""
    pins = [{"gpio": 34, "pad": "9", "input": first}, {"gpio": 35, "pad": "10", "input": second}, OUTPUT]
    return coupling(**{"pins": pins, **changes})


def edge(at_s, before=0.0, after=3.3, width_s=2e-10):
    """An edge that passes 0.6 of the supply at at_s if it rises, and 0.4 if it falls."""
    return [(0.0, before), (at_s - 0.6 * width_s, before), (at_s + 0.4 * width_s, after), (1.0, after)]


def ramp(start_s, end_s, before=0.0, after=3.3):
    return [(0.0, before), (start_s, before), (end_s, after), (1.0, after)]


def rises(inputs):
    return {event.channel: event.at_ns for event in inputs if event.value and event.channel.startswith("gpio")}


def texts(corner):
    return [reason["text"] for reason in corner["reasons"]]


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
    assert [reason["time_s"] for reason in corner["reasons"]] == ([pytest.approx(100 * US)] if cares else [])
    assert all("gpio34 and gpio35 changes first" in text for text in texts(corner))
    assert corner["orders_tried"] >= 1


def test_events_further_apart_than_the_solver_error_have_a_certain_order():
    def answer(inputs):
        seen = rises(inputs)
        return [PadChange(300_000, 18, "1", "N")] if seen.get("gpio34", 1e9) < seen.get("gpio35", 1e9) else []

    corner = exact_loop(chip(), answer, 500 * US, lambda _: {"supply": STEADY, 34: edge(100 * US), 35: edge(103 * US)})
    assert (corner["status"], corner["orders_tried"]) == ("closed", 0)


def test_events_in_one_nanosecond_are_tried_in_every_order():
    def answer(inputs):
        order = [event.channel for event in inputs if event.value and event.channel.startswith("gpio")]
        return [PadChange(300_000, 18, "1", "N")] if order == ["gpio35", "gpio34"] else []

    corner = exact_loop(chip(), answer, 500 * US, lambda _: {"supply": STEADY, 34: edge(100 * US), 35: edge(100 * US)})
    assert corner["status"] == "inconclusive"


def test_long_chain_of_close_events_is_refused_before_anything_is_tried():
    """Found by the random campaign: 2000 edges, each within the solver's error of the next, ended in a recursion error."""
    toggles = [(0.0, 0.0), *((moment, 3.3 * level) for index in range(1000)
                             for moment, level in ((100 * US + index * 0.3 * US, index % 2), (100.1 * US + index * 0.3 * US, 1 - index % 2))),
               (1.0, 0.0)]
    device, runs = chip(EXACT_LEVELS, EXACT_LEVELS), []
    corner = exact_loop(device, lambda inputs: runs.append(inputs) or [], 500 * US, lambda _: {"supply": STEADY, 34: toggles, 35: toggles})
    assert corner["status"] == "inconclusive"
    assert any("the orders of close events are not certain" in text for text in texts(corner))
    assert corner["orders_tried"] == 0
    assert len(runs) < 10


def test_input_that_changes_as_the_chip_starts_is_tried_on_both_sides_of_the_start():
    """The chip starts at 100 us with GPIO34 high for only half a microsecond. It could as well have found it low."""
    enable = {"pad": "8", "minimum_low_s": 0.0, "thresholds": LEVELS}
    lines = {"supply": STEADY, "enable": edge(100 * US), 34: edge(99.5 * US), 35: LOW}

    def answer(inputs):
        started = next((event.at_ns for event in inputs if event.channel == "enable" and event.value), None)
        return [PadChange(300_000, 18, "1", "N")] if started and rises(inputs).get("gpio34", 0) > started else []

    corner = exact_loop(chip(enable=enable), answer, 500 * US, lambda _: lines)
    assert corner["status"] == "inconclusive"
    assert "enable and gpio34 changes first" in texts(corner)[0]
    settled = exact_loop(chip(enable=enable), answer, 500 * US, lambda _: {**lines, 34: edge(50 * US)})
    assert (settled["status"], settled["orders_tried"]) == ("closed", 0)


def until_off(inputs, answer_ns, gpio="gpio34"):
    """GPIO18 goes high a fixed time after a rise of one input, if the chip is still on by then."""
    off = next((event.at_ns for event in inputs if event.channel == "enable" and not event.value and event.at_ns), 10**9)
    seen = rises(inputs).get(gpio, 10**9) + answer_ns
    return [PadChange(seen, 18, "1", "N"), PadChange(off, 18, "Z", "N")] if seen < off else []


@pytest.mark.parametrize("rises_at_us, answer_ns, status", [
    (100.5, 200, "inconclusive"),  # The chip is already off, but the input can as well have come first.
    (99.5, 1000, "inconclusive"),  # The chip is off before it answers, but it can have had 2 us more.
    (100.5, 10_000, "closed"), (99.5, 10_000, "closed"),  # Too slow to answer in either order.
    (97.0, 10_000, "closed"), (103.0, 200, "closed")])  # The order is certain.
def test_input_that_changes_as_the_chip_switches_off_is_tried_on_both_sides(rises_at_us, answer_ns, status):
    enable = {"pad": "8", "minimum_low_s": 0.0, "thresholds": LEVELS}
    lines = {"supply": STEADY, "enable": edge(100 * US, 3.3, 0.0), 34: edge(rises_at_us * US), 35: LOW}
    corner = exact_loop(chip(enable=enable), lambda inputs: until_off(inputs, answer_ns), 500 * US, lambda _: lines)
    assert corner["status"] == status, corner["reasons"]
    assert bool(corner["orders_tried"]) is (abs(rises_at_us - 100) < 2)
    if status == "inconclusive":
        assert "enable and gpio34 changes first" in texts(corner)[0]


LAST_MOMENT = {"enable": {"pad": "8", "minimum_low_s": 0.0, "thresholds": {name: {"volts": 1.0} for name in LEVELS}}}


@pytest.mark.parametrize("rises_at_us, doubtful_if_noticed", [(100.5, True), (99.5, False)])
@pytest.mark.parametrize("execution", [True, False])
def test_doubt_after_the_next_start_is_not_excused_by_the_switch_off_before_it(rises_at_us, doubtful_if_noticed, execution):
    """Found in review: one chip noticed the input just before it switched off, one did not. Either one is valid, and one
    of them gets into trouble in its next on-time."""
    lines = {"supply": STEADY, 34: edge(rises_at_us * US), 35: LOW,
             "enable": [(0.0, 3.3), (100 * US, 3.3), (100.0002 * US, 0.0), (200 * US, 0.0), (200.0002 * US, 3.3), (1.0, 3.3)]}

    def answer(inputs):
        off = next((event.at_ns for event in inputs if event.channel == "enable" and not event.value and event.at_ns), 10**9)
        noticed = any(event.channel == "gpio34" and event.value and event.at_ns < off for event in inputs)
        started_again = any(event.channel == "enable" and event.value and event.at_ns > off for event in inputs)
        doubts = (Doubt(3e-4, "the chip ran code from its flash", execution=execution),) if started_again and noticed == doubtful_if_noticed else ()
        return GuestRun(tuple(PadChange(0, gpio, "Z", "N") for gpio in (18, 34, 35)), doubts=doubts)

    corner = exact_loop(chip(**LAST_MOMENT), answer, 500 * US, lambda _: lines)
    assert corner["orders_tried"] == 1
    assert corner["status"] == "inconclusive"
    (text,) = texts(corner)
    assert "enable and gpio34 in another order raises a new doubt: the chip ran code from its flash" in text


@pytest.mark.parametrize("accepted, status", [(True, "closed"), (False, "inconclusive")])
def test_doubt_in_the_last_moment_is_excused_only_on_the_way_to_an_accepted_reset(accepted, status):
    """The chip may stay on 2 us longer than the circuit says. Below its range nobody expects anything of it then."""
    supply = {**SUPPLY, "below_range": ACCEPTED, **({} if accepted else {"operating_v": [2.0, 3.6]})}
    lines = {"supply": [(0.0, 3.3), (90 * US, 3.3), (130 * US, 2.4), (1.0, 2.4)], 34: edge(110.5 * US), 35: LOW,
             "enable": [(0.0, 3.3), (110 * US, 3.3), (110.0002 * US, 0.0), (1.0, 0.0)]}

    def answer(inputs):
        off = next((event.at_ns for event in inputs if event.channel == "enable" and not event.value and event.at_ns), 10**9)
        doubts = (Doubt(111.5 * US, "the chip ran code from its flash", execution=True),) if 111_500 < off < 10**9 else ()
        return GuestRun(tuple(PadChange(0, gpio, "Z", "N") for gpio in (18, 34, 35)), doubts=doubts)

    corner = exact_loop(chip(supply=supply, **LAST_MOMENT), answer, 500 * US, lambda _: lines)
    assert corner["status"] == status, corner["reasons"]


def test_regular_output_edge_near_the_end_of_an_on_time_does_not_depend_on_any_order():
    """The firmware toggles GPIO18 on its own just before and after the chip switches off. No input decides that."""
    enable = {"pad": "8", "minimum_low_s": 0.0, "thresholds": LEVELS}
    lines = {"supply": STEADY, "enable": edge(100 * US, 3.3, 0.0), 34: edge(99.5 * US), 35: LOW}

    def answer(inputs):
        off = next(event.at_ns for event in inputs if event.channel == "enable" and not event.value) if len(inputs) > 3 else 10**9
        toggles = [PadChange(at_ns, 18, str(index % 2), "N") for index, at_ns in enumerate(range(98_000, 104_000, 700))]
        return [*(change for change in toggles if change.at_ns < off), *([PadChange(off, 18, "Z", "N")] if off < 10**9 else [])]

    corner = exact_loop(chip(enable=enable), answer, 500 * US, lambda _: lines)
    assert (corner["status"], corner["orders_tried"]) == ("closed", 1), corner["reasons"]


def test_supply_that_passes_the_detector_before_it_switches_the_chip_off_does_so_in_that_order():
    """Both watch the same voltage, so their order is certain however steep it falls."""
    supply = {**SUPPLY, "detector_v": [2.4, 2.6], "below_range": ACCEPTED}
    lines = {"supply": [(0.0, 3.3), (100 * US, 3.3), (100.5 * US, 0.0), (1.0, 0.0)], 34: LOW, 35: LOW}

    def answer(inputs):
        off = next((event.at_ns for event in inputs if event.channel == "enable" and not event.value), None)
        trip = next((event.at_ns for event in inputs if event.channel == "detector" and event.value == 1), None)
        return [PadChange(trip + 10, 18, "1", "N"), PadChange(off, 18, "Z", "N")] if off and trip else []

    corner = exact_loop(chip(supply=supply), answer, 500 * US, lambda _: lines)
    assert corner["orders_tried"] == 0
    assert corner["status"] == "closed", corner["reasons"]


# Switching points and unknown pads vary on their own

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


def stays_low(drives):
    return [{"id": "low", "status": "fail" if "1" in dict(drives[18]).values() else "pass"}]


def edges_seen(inputs):
    return [event.value for event in inputs if event.channel == "gpio34"][1:]


@pytest.mark.parametrize("net, rises_seen, status", [
    # A chip that switches at 35 % notices only the higher of two half pulses. Both ends of the range notice both or none.
    ((0, 0.3, 0, 0.4, 0), 1, "inconclusive"),
    ((0, 0.4, 0, 0.3, 0), 1, "inconclusive"),
    ((0, 0.4, 0, 0.4, 0), 1, "closed"),
    # A ripple on a slow edge. A chip that switches at 32 % notices the way back, too.
    ((0, 0.35, 0.3, 1), 2, "inconclusive"),
    ((0, 0.35, 0.349, 1), 2, "closed"),  # Less than the solver's noise.
    # Three dips from a high level.
    ((0, 1, 0.7, 1, 0.65, 1, 0.6, 1), 3, "inconclusive"),
    ((0, 1, 0.2, 1, 0.2, 1), 2, "closed")])
def test_chips_between_the_extremes_can_notice_some_of_the_turns_of_a_net(net, rises_seen, status):
    """Found by the random campaign: firmware that counts edges told a chip in the middle from both extremes."""
    def answer(inputs):
        return [PadChange(450_000, 18, "1", "N")] if edges_seen(inputs).count(1) == rises_seen else []

    corner = exact_loop(chip(BAND), answer, 500 * US, lambda _: {"supply": STEADY, 34: shares(*net), 35: LOW}, checks=stays_low)
    assert corner["status"] == status, corner["variants"]


def test_nets_that_turn_around_all_the_time_are_refused_before_anything_is_tried():
    """Thirty peaks and thirty valleys on each of two inputs make almost a million chips."""
    def restless(start_us):
        turns = [height for step in range(30) for height in (0.52 + 0.007 * (step * 7 % 30), 0.27 + 0.007 * (step * 11 % 30))]
        corners = [(start_us * US + 6 * US * index, 3.3 * height) for index, height in enumerate([0.0, *turns, 0.0])]
        return [(0.0, 0.0), *corners, (1.0, 0.0)]

    runs = []
    corner = exact_loop(chip(BAND, BAND), lambda inputs: runs.append(inputs) or [], 600 * US,
                        lambda _: {"supply": STEADY, 34: restless(100), 35: restless(103)})
    assert "the switching points of gpio34 and gpio35 are not certain" in texts(corner)[0]
    assert [item["name"] for item in corner["variants"]] == ["refined"]


def test_chips_between_the_extremes_are_sampled():
    """Found by the random campaign: firmware that only accepts a gap of 30 to 60 us, which no combination of extremes has."""
    def answer(inputs):
        seen = rises(inputs)
        gap = seen["gpio35"] - seen["gpio34"] if len(seen) == 2 else 0
        return [PadChange(450_000, 18, "1", "N")] if 30_000 < gap < 60_000 else []

    slope = {"supply": STEADY, 34: ramp(100 * US, 300 * US), 35: ramp(100 * US, 300 * US)}
    without = exact_loop(chip(BAND, BAND, budget={"chips": 0}), answer, 500 * US, lambda _: slope)
    assert without["status"] == "closed"
    corner = exact_loop(chip(BAND, BAND), answer, 500 * US, lambda _: slope)
    assert corner["status"] == "inconclusive"
    assert "gpio34 rising at" in texts(corner)[0]
    assert len(corner["variants"]) == 1 + 4 + 8


def test_certain_switching_points_need_no_sample():
    corner = exact_loop(chip(), lambda _: [], 500 * US, lambda _: {"supply": STEADY, 34: edge(100 * US), 35: LOW})
    assert [item["name"] for item in corner["variants"]] == ["refined"]


def test_every_way_to_take_the_turns_of_a_net_is_tried_once():
    corner = exact_loop(chip(BAND, budget={"chips": 0}), lambda _: [], 500 * US,
                        lambda _: {"supply": STEADY, 34: shares(0, 0.3, 0, 0.4, 0, 0.6, 0), 35: LOW})
    names = [item["name"] for item in corner["variants"][1:]]
    assert names == ["gpio34 falling early, gpio34 rising early", "gpio34 falling early, gpio34 rising late",
                     "gpio34 falling late, gpio34 rising early", "gpio34 falling late, gpio34 rising late",
                     "gpio34 falling at 10 %, gpio34 rising at 20 %", "gpio34 falling at 25 %, gpio34 rising at 50 %"]


def test_switching_point_that_only_matters_in_another_variant_is_tried_too():
    """GPIO35 rises slowly before the chip starts. A chip that starts early finds it on its way."""
    enable = {"pad": "8", "minimum_low_s": 0.0, "thresholds": BAND}
    lines = {"supply": STEADY, "enable": ramp(100 * US, 300 * US), 34: LOW, 35: ramp(140 * US, 180 * US)}

    def answer(inputs):
        started = next((event.at_ns for event in inputs if event.channel == "enable" and event.value), None)
        return [PadChange(450_000, 18, "1", "N")] if started and rises(inputs).get("gpio35", 0) > started + 15_000 else []

    corner = exact_loop(chip(second=BAND, enable=enable), answer, 500 * US, lambda _: lines)
    assert corner["status"] == "inconclusive"
    assert any(item["name"] == "enable rising early, gpio35 rising late" and item["problem"] for item in corner["variants"])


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
        "gpio18 unknown as low, gpio19 unknown as high", "gpio18 unknown as high, gpio19 unknown as low"}
    assert [item["verified"] for item in corner["unknown_states"]] == [False, False]


def test_more_combinations_than_the_budget_leave_the_result_open():
    corner = exact_loop(chip(BAND, BAND, budget={"variants": 3}), lambda _: [], 500 * US,
                        lambda _: {"supply": STEADY, 34: ramp(100 * US, 200 * US), 35: ramp(150 * US, 250 * US)})
    assert corner["status"] == "inconclusive"
    assert "more than the budget of 3 variants" in texts(corner)[0]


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
    off = next((event.at_ns for event in inputs if event.channel == "enable" and not event.value and event.at_ns), 10**9)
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

def test_pulse_between_two_samples_is_not_certified():
    """Found in review: neither the first nor the finer solver sees it, so both agree that nothing happened."""
    pulse = [(0.0, 0.0), (101 * US, 0.0), (101.001 * US, 3.3), (102 * US, 3.3), (102.001 * US, 0.0), (1.0, 0.0)]
    options = {"samples": 50, "corners": False}
    lines = {"supply": STEADY, 34: pulse, 35: LOW}
    corner = exact_loop(chip(shortest_pulse_s=1e-6), lambda _: [], 500 * US, lambda _: lines, **options)
    assert corner["status"] == "inconclusive"
    assert texts(corner) == ["the solver's steps are too long to see every pulse of 1 µs"]
    # With 2.5 us steps nothing shorter than 5 us is claimed, and the report says so.
    corner = exact_loop(chip(shortest_pulse_s=5e-6), lambda _: [], 500 * US, lambda _: lines, **options)
    assert corner["status"] == "closed"
    assert corner["estimates"]["shortest_seen_s"] == pytest.approx(5e-6)


def test_event_lost_at_the_end_of_the_run_is_admitted():
    corner = exact_loop(chip(tolerance_s=1e-9), lambda _: [], 1 * US, lambda _: {"supply": STEADY, 34: edge(0.9999995 * US), 35: LOW})
    assert corner["status"] == "inconclusive"
    assert "last nanosecond of the run" in texts(corner)[0]


def test_shift_of_a_finer_loop_that_has_other_events_is_not_zero():
    """Found by the random campaign: an oscillation that drifts loses its last edge, and the report said it did not move."""
    device = chip()

    def circuit_for(variant):
        late_s = 0.4 * US if variant.refined else 0.0
        square = [(0.0, 0.0), *((moment * US + late_s * index, volts) for index, moment in enumerate((100, 200, 300, 400, 499.5), 1)
                                for moment, volts in ((moment, 3.3 * (1 - index % 2)), (moment + 2e-4, 3.3 * (index % 2)))), (1.0, 3.3)]
        return ExactCircuit(device, 500 * US, lambda _: {"supply": STEADY, 34: square, 35: LOW}, variant,
                            checks=lambda _: [{"id": "always", "status": "pass"}])

    (corner,) = couple_corners({"nominal": Setup(device, ScriptedGuest(device, lambda _: []), circuit_for)}, 500 * US)["corners"]
    refined = corner["variants"][0]
    assert (refined["name"], refined["same_events"], refined["same_checks"]) == ("refined", False, True)
    assert corner["estimates"]["loop_shift_s"] == pytest.approx(1.6 * US, abs=2e-9)
    assert corner["estimates"]["refined_shift_s"] is None


# The same rules for every run

def test_doubt_that_only_the_fresh_run_raises_counts():
    """Found in review: the verifying run was compared by its outputs alone."""
    runs = []

    def answer(inputs):
        runs.append(inputs)
        doubts = (Doubt(1e-4, "an access that no model covers"),) if len(runs) == 3 else ()
        return GuestRun((PadChange(0, 18, "Z", "N"), PadChange(0, 34, "Z", "N"), PadChange(0, 35, "Z", "N")), doubts=doubts)

    corner = exact_loop(chip(), answer, 500 * US, lambda _: {"supply": STEADY, 34: edge(100 * US), 35: LOW})
    assert corner["status"] == "inconclusive"
    assert "a fresh run of both sides raises a new doubt: an access that no model covers" in texts(corner)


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
                        checks=lambda _: [{"id": "always", "status": "pass"}])
    assert corner["status"] == "inconclusive"
    (text,) = texts(corner)
    assert text.startswith("the loop with gpio34 rising late") and words in text
    assert corner["checks"] == [{"id": "always", "status": "unknown"}]


@pytest.mark.parametrize("restart_us, status", [(99.9, "closed"), (99.0, "inconclusive")])
def test_restart_just_before_the_chip_switches_off_ends_with_that(restart_us, status):
    """The chip switches off at 98.5 to 101.5 us, depending on its enable level. Its restart is then lost or not."""
    enable = {"pad": "8", "minimum_low_s": 0.0, "thresholds": BAND}
    lines = {"supply": STEADY, "enable": ramp(97 * US, 103 * US, 3.3, 0.0), 34: LOW, 35: LOW}

    def answer(inputs):
        off = next((event.at_ns for event in inputs if event.channel == "enable" and not event.value), 500_000)
        resets = [Reset(round(restart_us * 1000), "software", "SW_SYS", "digital"), Reset(off, "enable", "POWERON", "chip")]
        return GuestRun(tuple(PadChange(0, gpio, "Z", "N") for gpio in (18, 34, 35)),
                        resets=tuple(reset for reset in resets if reset.at_ns <= off and reset.at_ns < 500_000))

    corner = exact_loop(chip(enable=enable), answer, 500 * US, lambda _: lines,
                        checks=lambda _: [{"id": "always", "status": "pass"}])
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
    found = [(round(reason["time_s"] / US), "ran code from its flash" in reason["text"]) for reason in corner["reasons"]]
    assert found == ([] if dips == "first" else [(302, True)])


def test_pads_below_the_operating_range_can_do_anything():
    """The firmware keeps its output low, but nobody vouches for that once the supply is below 3 V."""
    supply = [(0.0, 3.3), (100 * US, 3.3), (200 * US, 0.0), (1.0, 0.0)]
    corner = exact_loop(chip(supply={**SUPPLY, "below_range": ACCEPTED}), lambda _: [PadChange(1000, 18, "0", "N")], 500 * US,
                        lambda _: {"supply": supply, 34: LOW, 35: LOW},
                        checks=stays_low)
    assert corner["status"] == "inconclusive"
    assert "gpio18 unknown as high leads to another conclusion" in texts(corner)[0]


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
    closure = close(guest, Two(), Limits(horizon_ns=1000, tolerance_ns=1, rounds=10, events=10, emulated_ns=1000))
    assert (guest.runs, closure.guest_runs) == (1, 1)
    assert "emulated time budget" in closure.unfinished
