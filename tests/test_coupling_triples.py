from collections import Counter
from dataclasses import replace
from types import SimpleNamespace

from coupling_fixtures import (
    EXACT_LEVELS,
    SUPPLY,
    ExactCircuit,
    ScriptedGuest,
    coupling,
    exact_loop,
)

from tests.test_coupling_chip import ENABLE
from tracecad.sim.firmware.distances import Errors, timing_doubts
from tracecad.sim.firmware.esp32 import Esp32Guest
from tracecad.sim.firmware.esp32_lab import lab_script
from tracecad.sim.firmware.history import DETECTOR, PadChange
from tracecad.sim.firmware.history import ENABLE as ENABLE_CHANNEL
from tracecad.sim.firmware.variants import NOMINAL, Variant

HORIZON_S = 0.001


def triple_fixture(*, budget=256, detector_v=(3.1, 3.2), emulated_s=3600.0):
    chip = coupling(
        supply={**SUPPLY, "operating_v": [2.9, 3.6], "detector_v": list(detector_v)},
        enable={"pad": "8", "thresholds": ENABLE, "minimum_low_s": 0.0},
        tolerance_s=1e-6,
        budget={"variants": budget, "chips": 0, "emulated_s": emulated_s},
    )
    return chip, lambda _: {
        "supply": [(0, 3.3), (0.0004989, 3.3), (0.0005001, 3.0), (HORIZON_S + 2e-6, 3.0)],
        "enable": [(0, 3.3), (0.00049999, 3.3), (0.00050001, 0.0), (HORIZON_S + 2e-6, 0.0)],
        34: [(0, 0.0), (HORIZON_S, 0.0)],
    }


def run_triple(answer, checks, **options):
    chip, lines = triple_fixture(**options)
    return exact_loop(chip, answer, HORIZON_S, lines, checks=checks)


def test_two_detector_falls_and_a_reset_can_settle():
    deliveries = set()
    tied = set()

    def answer(inputs):
        reset = next((event for event in inputs if event.channel == ENABLE_CHANNEL and not event.value), None)
        falls = [event for event in inputs if event.channel == DETECTOR and event.at_ns]
        if reset is not None:
            deliveries.add(tuple(event.value for event in falls))
            tied.add(tuple(event.value for event in falls if event.at_ns == reset.at_ns))
        return []

    report = run_triple(answer, lambda _: [{"id": "unaffected", "status": "pass"}])
    assert report["status"] == "closed", report["reasons"]
    assert deliveries == {(), (1,), (1, 0)}
    # At the same guest tick as reset, both detector values keep their waveform order.
    assert {(1,), (1, 0)} <= tied


def timer_after_first_fall(inputs, delay_ns):
    """A detector fall arms a timer; a later fall or reset cancels it if it has not fired."""
    deadline = None
    driven = False
    pads = []
    for event in inputs:
        if deadline is not None and deadline < event.at_ns:
            pads.append(PadChange(deadline, 18, "1", "N"))
            driven, deadline = True, None
        if event.channel == ENABLE_CHANNEL and not event.value:
            deadline = None
            if driven:
                pads.append(PadChange(event.at_ns, 18, "Z", "N"))
                driven = False
        if event.channel == DETECTOR and event.at_ns:
            deadline = event.at_ns + delay_ns if event.value == 1 else None
    if deadline is not None:
        pads.append(PadChange(deadline, 18, "1", "N"))
    return pads


def never_high(drives):
    return [{"id": "never-high", "status": "fail" if any(level == "1" for _, level in drives[18]) else "pass"}]


def test_reset_between_the_detector_falls_can_change_the_verdict():
    report = run_triple(lambda inputs: timer_after_first_fall(inputs, 900), never_high)
    assert report["status"] == "inconclusive"
    assert any(item["problem"] == "leads to another conclusion" for item in report["variants"]), report["reasons"]


def test_wider_gap_between_two_delivered_falls_can_change_the_verdict():
    chip = coupling(supply={**SUPPLY, "operating_v": [2.9, 3.6], "detector_v": [3.1, 3.2]}, budget={"chips": 0},
                    pins=[{"gpio": 18, "pad": "30", "output": {"high_ohm": 30.0, "low_ohm": 20.0}},
                          {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}])
    report = exact_loop(chip, lambda inputs: timer_after_first_fall(inputs, 1500), HORIZON_S, lambda _: {
        "supply": [(0, 3.3), (0.0004989, 3.3), (0.0005001, 3.0), (HORIZON_S + 2e-6, 3.0)],
        34: [(0, 0.0), (0.00049949, 0.0), (0.00049951, 3.3), (HORIZON_S + 2e-6, 3.3)],
    }, checks=never_high)
    assert report["status"] == "inconclusive"
    assert any(item["problem"] == "leads to another conclusion" for item in report["variants"]), report["reasons"]


def test_triple_search_respects_the_variant_budget():
    report = run_triple(lambda _: [], lambda _: [{"id": "unaffected", "status": "pass"}], budget=1)
    assert report["status"] == "inconclusive"
    assert any("variants in the budget" in reason["text"] for reason in report["reasons"])


def test_four_crossings_remain_inconclusive():
    report = run_triple(lambda _: [], lambda _: [{"id": "unaffected", "status": "pass"}], detector_v=(3.1, 3.15, 3.2))
    assert report["status"] == "inconclusive"
    assert any("more orders than anybody tries" in reason["text"] for reason in report["reasons"])


def test_triple_replay_cannot_skip_the_emulated_time_budget():
    report = run_triple(lambda _: [], lambda _: [{"id": "unaffected", "status": "pass"}], emulated_s=0.0015)
    assert report["status"] == "inconclusive"
    assert any("budget is exhausted before replaying" in (variant["problem"] or "") for variant in report["variants"])


def test_a_cached_guest_answer_is_not_a_fresh_triple_witness():
    times = Counter()

    def answer(inputs):
        falls = [event for event in inputs if event.channel == DETECTOR and event.at_ns]
        if not falls or falls[0].at_ns >= 498_000:
            return []
        times[inputs] += 1
        return timer_after_first_fall(inputs, 100) if times[inputs] > 1 else []

    report = run_triple(answer, never_high)
    assert report["status"] == "inconclusive"
    assert any("exact three-change replay changes" in (variant["problem"] or "") for variant in report["variants"])


def test_esp32_does_not_credit_a_crossing_tied_on_the_before_reset_side():
    chip, lines = triple_fixture()
    idle = ScriptedGuest(chip, lambda _: []).idle
    guest = Esp32Guest(SimpleNamespace(target=chip["target"], image_sha256=None), chip, HORIZON_S)
    nominal = ExactCircuit(chip, HORIZON_S, lines, NOMINAL).solve(idle, ())
    (fact,) = nominal.view.uncertain

    def observe(after):
        order = next(order for order in fact.outcomes if order.ticks == (0, 0, 0) and order.after_reset == after)
        return ExactCircuit(chip, HORIZON_S, lines, Variant("tie", {fact: order})).solve(idle, ())

    before = observe(())
    reset = next(event for event in before.events if event.channel == ENABLE_CHANNEL and not event.value)
    tied = [line for line in lab_script(before.events).splitlines() if int(line.split()[1]) == reset.at_ns]
    assert [line[0] for line in tied] == ["E", "V", "V"]
    assert any("switches off first" in doubt.text for doubt in guest.doubts(before.events, before))
    after = observe((0, 1))
    assert not guest.doubts(after.events, after)


def test_a_tick_order_without_a_gap_extreme_does_not_cover_timing_doubts():
    chip, lines = triple_fixture()
    idle = ScriptedGuest(chip, lambda _: []).idle
    view = ExactCircuit(chip, HORIZON_S, lines).solve(idle, ()).view
    (triple,) = view.uncertain
    errors = Errors(1e-6, 1e-6)
    assert not list(timing_doubts(view, errors))

    without_longest = tuple(order for order in triple.outcomes if order.timing != "longest gap 1–2")
    incomplete = replace(triple, outcomes=without_longest)
    evidence = {order: view._triple_plans[triple][order] for order in without_longest}
    weakened = replace(view, uncertain=frozenset({incomplete}), _triple_plans={incomplete: evidence})
    assert any("nobody tried the other order" in doubt.text for doubt in timing_doubts(weakened, errors))
