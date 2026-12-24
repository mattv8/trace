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

from tracecad.sim.firmware.chip import ChipBoundary
from tracecad.sim.firmware.command import in_one_line
from tracecad.sim.firmware.corner import Loops, Setup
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
from tracecad.sim.firmware.loop import GuestFailure, Limits, close
from tracecad.sim.firmware.outcomes import Outcomes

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
    """The other order moves an output edge from 401 to 400 us, less than the tolerance, and a check looks at 400.5 us."""
    def answer(inputs):
        seen = rises(inputs)
        early = seen.get("gpio35", 1e9) < seen.get("gpio34", 1e9)
        return [PadChange(400_000 if early else 401_000, 18, "1", "N")] if len(seen) == 2 else []

    def low_at_the_look(drives):
        level = [level for time, level in drives[18] if time <= 400.5 * US][-1]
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


@pytest.mark.parametrize("third_us, status", [(101, "inconclusive"), (200, "closed")])
def test_more_than_two_close_events_have_no_order_that_anybody_tries(third_us, status):
    lines = {"supply": STEADY, 34: edge(100 * US), 35: edge(100.5 * US), 36: edge(third_us * US)}
    pins = [*chip()["pins"], {"gpio": 36, "pad": "11", "input": LEVELS}]
    corner = exact_loop(coupling(pins=pins), lambda _: [], 500 * US, lambda _: lines)
    assert corner["status"] == status, corner["reasons"]
    assert texts(corner) == [f"gpio34, gpio35 and gpio36{CROWDED}"] * (status != "closed")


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
    ((0, 0.35, 0.349, 1), False),  # Less than the solver's noise.
    ((0, 1, 0.2, 1, 0.2, 1), False)])  # Every chip notices both dips.
def test_net_that_turns_around_between_the_levels_has_no_certain_edges(net, turns):
    """Found by the random campaign: a chip in the middle of the range can count other edges than one at either end."""
    corner = exact_loop(chip(BAND), lambda _: [], 500 * US, lambda _: {"supply": STEADY, 34: shares(*net), 35: LOW})
    assert corner["status"] == ("inconclusive" if turns else "closed"), corner["variants"]
    assert all("gpio34 turns around between its guaranteed levels" in text for text in texts(corner))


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
    assert any(item["name"] == "enable rising early, gpio35 rising late" and item["problem"] for item in corner["variants"])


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
        "gpio18 unknown as low, gpio19 unknown as high", "gpio18 unknown as high, gpio19 unknown as low"}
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


def edge_at_the_end(at_us=500.5):
    return exact_loop(chip(), lambda _: [], 500 * US, lambda _: {"supply": STEADY, 34: edge(at_us * US), 35: LOW}, checks=always)


@pytest.mark.parametrize("at_us, status", [(498.5, "closed"), (499.5, "inconclusive"), (500.5, "inconclusive"), (501.5, "closed")])
def test_event_at_the_end_of_the_run_may_or_may_not_be_seen(at_us, status):
    """Found in review: an event just after the end could as well have come just before it."""
    corner = edge_at_the_end(at_us)
    assert corner["status"] == status, corner["reasons"]
    assert all("gpio34 changes so close to the end of the run" in text for text in texts(corner))


def test_shift_of_a_finer_loop_that_has_other_events_is_not_zero():
    """Found by the random campaign: an oscillation that drifts loses its last edge, and the report said it did not move."""
    device = chip()

    def circuit_for(variant):
        late_s = 0.8 * US if variant.refined else 0.0
        square = [(0.0, 0.0), *((moment * US + late_s * index, volts) for index, moment in enumerate((100, 200, 300, 400, 498), 1)
                                for moment, volts in ((moment, 3.3 * (1 - index % 2)), (moment + 2e-4, 3.3 * (index % 2)))), (1.0, 3.3)]
        return ExactCircuit(device, 500 * US, lambda _: {"supply": STEADY, 34: square, 35: LOW}, variant, checks=always)

    (corner,) = couple_corners({"nominal": Setup(device, ScriptedGuest(device, lambda _: []), circuit_for)}, 500 * US)["corners"]
    refined = corner["variants"][0]
    assert (refined["name"], refined["same_events"], refined["same_checks"]) == ("refined", False, True)
    assert corner["estimates"]["loop_shift_s"] == pytest.approx(3.2 * US, abs=2e-9)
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
    closure = close(guest, Two(), Limits(horizon_ns=1000, tolerance_ns=1, rounds=10, events=10, emulated_ns=1000))
    assert (guest.runs, closure.guest_runs) == (1, 1)
    assert "emulated time budget" in closure.unfinished


# Controls: a safeguard against a gap that a review found is what makes the difference

def judged_by_outputs(monkeypatch):
    contradicts = Loops._contradicts

    def lenient(loops, variant, closure):
        old, new = loops.nominal.closure.run.pads, closure.run.pads
        same = variant.settled and first_difference(old, new, 2 * loops.limits.tolerance_ns) is None
        return None if same else contradicts(loops, variant, closure)

    monkeypatch.setattr(Loops, "_contradicts", lenient)


def one_fact_at_a_time(monkeypatch):
    settle = Outcomes._settle
    monkeypatch.setattr(Outcomes, "_settle", lambda outcomes, base, facts: [
        settle(outcomes, base, [fact]) for fact in facts] and [])


def blind_to_what_a_pad_opens(monkeypatch):
    monkeypatch.setattr(Loops, "new_doubts", lambda *_: [])


def blind_while_the_chip_is_off(monkeypatch):
    seen = ChipBoundary._seen
    monkeypatch.setattr(ChipBoundary, "_seen", lambda boundary, tracks: [
        item for item in seen(boundary, tracks) if item[0].channel == "enable" or tracks["enable"].at(item[1].time_s)])


def blind_at_the_end(monkeypatch):
    monkeypatch.setattr(ChipBoundary, "_too_late", lambda *_: [])


def blind_to_crowds(monkeypatch):
    monkeypatch.setattr(ChipBoundary, "_crowded", lambda *_: [])


def without_a_budget(monkeypatch):
    monkeypatch.setattr(Outcomes, "_affordable", lambda *_: True)


@pytest.mark.parametrize("scenario, sabotage", [
    (output_that_moves_with_the_order, judged_by_outputs), (two_close_pairs, one_fact_at_a_time),
    (divided_pad, blind_to_what_a_pad_opens), (pulse_until_the_start, blind_while_the_chip_is_off),
    (edge_at_the_end, blind_at_the_end), (more_ways_than_the_budget, without_a_budget),
    (pulse_inside_a_range, blind_to_crowds)], ids=lambda item: item.__name__)
def test_without_the_safeguard_the_same_loop_closes(scenario, sabotage, monkeypatch):
    assert scenario()["status"] == "inconclusive"
    sabotage(monkeypatch)
    assert scenario()["status"] == "closed"
