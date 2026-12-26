"""Event matches must be supported by the compared loops."""

from dataclasses import replace

import pytest
from coupling_fixtures import DRIVE, SUPPLY, ExactCircuit, ScriptedGuest, coupling
from test_coupling_follow_remaining import follow_case

from tracecad.sim.firmware.corner import Setup
from tracecad.sim.firmware.couple import couple_corners
from tracecad.sim.firmware.history import PadChange
from tracecad.sim.firmware.variants import Pair

US, HORIZON_S = 1e-6, 0.03
LEVELS = {name: {"volts": 1} for name in ("low", "high", "rising", "falling")}
PINS = [
    {"gpio": 18, "pad": "30", "output": DRIVE},
    {"gpio": 34, "pad": "9", "input": LEVELS},
    {"gpio": 35, "pad": "8", "input": LEVELS},
]


def _steps(initial, *jumps):
    points = [(0.0, initial)]
    for time_us, voltage in jumps:
        points.extend(((time_us * US - 1e-10, points[-1][1]), (time_us * US + 1e-10, voltage)))
    return [*points, (1.0, points[-1][1])]


def _solve(device, answer, build):
    setup = Setup(device, ScriptedGuest(device, answer), build)
    return couple_corners({"nominal": setup}, HORIZON_S)["corners"][0]


def new_reasons(report, legacy_texts):
    return [reason for reason in report["reasons"] if reason["text"] not in legacy_texts]


def assert_loses_verdict(report, legacy_texts):
    """A case that passed must gain a reason; one that was already inconclusive keeps exactly its reasons."""
    assert report["status"] == "inconclusive", report["reasons"]
    if legacy_texts:
        assert [reason["text"] for reason in report["reasons"]] == legacy_texts
    else:
        assert new_reasons(report, legacy_texts), report["reasons"]


PAD_INPUT = {name: {"volts": volts} for name, volts in (
    ("low", 1), ("high", 2.5), ("rising", 2), ("falling", 1.5),
)}
PAD_DEVICE = coupling(step_ratio=2, pins=[*PINS[:2], {**PINS[2], "input": PAD_INPUT}])
SPELL_DEVICE = coupling(
    step_ratio=2, enable={"pad": "8", "thresholds": LEVELS, "minimum_low_s": 0.0},
    pins=PINS[:1], supply={**SUPPLY, "below_range": {"longest_s": 1.0, "reason": "fixture"}},
)


@pytest.mark.parametrize("bump, limit", [
    pytest.param(True, 399.7, id="replacement"),
    pytest.param(False, 399.7, id="no-extra-pulse"),
    pytest.param(True, 400.2, id="adverse-limit"),
])
def test_an_extra_pad_pulse_cannot_borrow_another_correction(bump, limit):
    legacy = {
        (True, 399.7): [],
        (False, 399.7): [("the check timed has no margin for times that are 1 µs off: in the loop with gpio35 "
                          "rising early it is 0.3 µs from a limit, and that is known to 1 µs")],
        (True, 400.2): ["the loop with gpio35 rising early leads to another conclusion"],
    }[(bump, limit)]

    def answer(events):
        times = {event.channel: event.at_ns for event in events if event.value and event.at_ns}
        if "gpio35" not in times:
            return []
        early = times["gpio35"] < 378_000
        delayed = times.get("gpio34", 0) >= 600_100
        prefix = [(390_000, "1"), (392_000, "Z")] if early and bump else []
        states = [*prefix, (400_000 if early else 415_000, "1"), (500_000, "Z"),
                  (703_000 if delayed else 700_000, "1"), (800_000, "Z")]
        return [PadChange(at, 18, state, "N") for at, state in states]

    def checks(drives):
        at = next((time for time, state in drives[18] if 395 * US < time < 600 * US and state == "1"), None)
        margin = (at / US - limit) * US if at is not None else 50 * US
        end = (18, round(at * 1e9)) if at is not None else None
        return [{"id": "timed", "status": "pass" if margin >= 0 else "fail", "margin_s": margin,
                 "lengths": [(margin, None, end)]}]

    def build(variant):
        edge = (600.15 if variant.refined else 600) * US
        waves = {"supply": [(0., 3.3), (1., 3.3)],
                 34: [(0., 0.), (edge - 1e-9, 0.), (edge + 1e-9, 3.3), (1., 3.3)],
                 35: [(0., 0.), (370 * US, 0.), (390 * US, 3.3), (1., 3.3)]}
        return ExactCircuit(PAD_DEVICE, HORIZON_S, lambda _: waves, variant, checks=checks)

    report = _solve(PAD_DEVICE, answer, build)
    assert_loses_verdict(report, legacy)


@pytest.mark.parametrize("alias, room", [
    pytest.param(False, 0.3, id="same-boot"),
    pytest.param(True, 0.3, id="different-boot"),
    pytest.param(True, -0.2, id="adverse-limit"),
])
def test_a_low_voltage_period_cannot_borrow_another_boots_correction(alias, room):
    def checks(drives):
        first = next((at for at, level in drives[18] if level != "Z"), None)
        margin = 50 * US if first is None else first - (190 - room) * US
        end = (18, round(first * 1e9)) if first is not None else None
        return [{"id": "time", "status": "pass" if margin >= 0 else "fail", "margin_s": margin,
                 "lengths": [(margin, None, end)]}]

    def build(variant):
        move = 300 if alias and variant.refined else 0
        waves = {"supply": _steps(3.3, (190 + move, 2.95), (250 + move, 3.3)),
                 "enable": _steps(0.0, (100, 3.3), (200, 0.0), (400, 3.3), (500, 0.0))}
        return ExactCircuit(SPELL_DEVICE, HORIZON_S, lambda _: waves, variant, checks=checks)

    report = _solve(SPELL_DEVICE, lambda _: [], build)
    assert report["status"] == "inconclusive", report["reasons"]
    if alias:
        legacy = [] if room > 0 else [
            "the loop with all outputs low below its range leads to another conclusion (2 of 2 loops with other valid outcomes)"
        ]
        if legacy:
            assert [reason["text"] for reason in report["reasons"]] == legacy
        else:
            assert new_reasons(report, legacy), report["reasons"]
    else:
        assert report["reasons"] == [{
            "time_s": 0.0,
            "text": "the check time has no margin for times that are 1 µs off: in the loop with all outputs low "
                    "below its range it is 0.3 µs from a limit, and that is known to 1 µs",
        }]


@pytest.mark.parametrize("substitute", [False, True], ids=["missing-pulse", "replacement-pulse"])
def test_a_replacement_pulse_cannot_hide_a_missing_crossing(substitute):
    device = coupling(step_ratio=2, pins=PINS)

    def answer(events):
        signal = next((event.at_ns for event in events if event.channel == "gpio35" and event.value), None)
        return [] if signal is None else [PadChange(150_000 if signal < 100_100 else 200_000, 18, "1", "N")]

    def build(variant):
        def waves(drives):
            late = variant.refined and any(time > 175 * US and level == "1" for time, level in drives[18])
            pulse = ((610, 3.3), (660, 0.0)) if late and substitute else () if late else ((600, 3.3), (650, 0.0))
            return {"supply": _steps(3.3), 34: _steps(0.0, *pulse),
                    35: _steps(0.0, (100.15 if variant.refined else 100, 3.3))}

        return ExactCircuit(device, HORIZON_S, waves, variant, checks=lambda _: [{"id": "always", "status": "pass"}])

    corner = _solve(device, answer, build)
    assert corner["status"] == "inconclusive", corner["reasons"]
    if substitute:
        assert new_reasons(corner, [])
    else:
        assert corner["reasons"] == [{
            "time_s": 0.0006,
            "text": "only the nominal loop changes gpio34 at 0.0006 s. That can be 101 µs off, and the run ends at "
                    "0.03 s, so nobody can say whether the run has this change. The changes of a pin are matched one "
                    "after the other, so the two loops may already differ before",
        }]


@pytest.mark.parametrize("alias", [False, True], ids=["actual-reverse", "untried-reverse"])
def test_an_unenacted_reverse_order_does_not_count_as_tried(alias):
    device = coupling(step_ratio=2, pins=PINS, supply={
        **SUPPLY, "on_v": 2.9, "off_v": 2.0, "operating_v": [2.9, 3.6],
    })

    def answer(inputs):
        at = {event.channel: event.at_ns for event in inputs if event.value}
        return [PadChange(600_000, 18, "1", "N")] if "gpio35" in at and at["gpio35"] < at.get("gpio34", 10**9) else []

    def checks(drives):
        return [{"id": "order", "status": "fail" if any(level == "1" for _, level in drives[18]) else "pass"}]

    def build(variant):
        reverse = any(isinstance(fact, Pair) and first.channel == "gpio35" for fact, first in variant.settled.items())
        substituted = reverse and alias
        early = ((300, 3.3), (330, 0.0)) if substituted else ()
        waves = {"supply": _steps(0.0, (360, 3.3)), 34: _steps(0.0, (400, 3.3)),
                 35: _steps(0.0, *early, (410 if substituted else 401.9, 3.3))}
        return ExactCircuit(device, HORIZON_S, lambda _: waves, variant, checks=checks)

    corner = _solve(device, answer, build)
    assert corner["status"] == "inconclusive", corner["reasons"]
    if alias:
        assert new_reasons(corner, [])
    else:
        assert corner["reasons"] == [{
            "time_s": 0.000399999,
            "text": "the loop with gpio35 before gpio34 at 0.0004 s leads to another conclusion",
        }]


def _pulse_case(kind, replacement=True):
    finer_pad = 150_500 if kind == "B" else 200_000
    threshold = 150.25 if kind == "B" else 175
    extra = [{"gpio": 19, "pad": "31", "output": DRIVE}] if kind == "fresh-1" else []
    device = coupling(step_ratio=2, pins=[*PINS, *extra])

    def answer(events):
        signal = next((event.at_ns for event in events if event.channel == "gpio35" and event.value), None)
        pads = [PadChange(150_000 if signal < 100_100 else finer_pad, 18, "1", "N")] if signal is not None else []
        if kind == "A":
            pads.append(PadChange(300_000, 18, "Z", "N"))
        if kind == "fresh-1" and signal is not None:
            pads.append(PadChange(310_000 if signal >= 100_100 else 300_000, 19, "1", "N"))
        return pads

    def build(variant):
        def waves(drives):
            start = next((time for time, level in drives[18] if level == "1"), None)
            late = start is not None and start > threshold * US and (kind == "B" or variant.refined)
            if kind == "two-jumps":
                shift = 20 if start is not None and start > 225 * US else 10 if late else 0
                pulse = ((600 + shift, 3.3), (650 + shift, 0.0))
            elif kind == "sliding":
                shift = 0.2 * (start / US - 150) if start is not None else 0
                pulse = ((600 + shift, 3.3), (650 + shift, 0.0))
            elif late:
                pulse = (((650, 3.3), (700, 0.0)) if kind == "fresh-2" else
                         ((610, 3.3), (660, 0.0))) if replacement else ()
            else:
                pulse = ((600, 3.3), (650, 0.0))
            return {"supply": _steps(3.3), 34: _steps(0.0, *pulse),
                    35: _steps(0.0, (100.15 if variant.refined else 100, 3.3))}

        return ExactCircuit(device, HORIZON_S, waves, variant, checks=lambda _: [{"id": "always", "status": "pass"}])

    return _solve(device, answer, build)


@pytest.mark.parametrize("kind, replacement, legacy", [
    pytest.param("A", True, [], id="later-pad-replacement"),
    pytest.param("A", False, [("only the nominal loop changes gpio34 at 0.0006 s. That can be 101 µs off, and the run "
                             "ends at 0.03 s, so nobody can say whether the run has this change. The changes of a pin "
                             "are matched one after the other, so the two loops may already differ before")],
                 id="later-pad-no-replacement"),
    pytest.param("B", True, [], id="small-pad-movement"),
    pytest.param("fresh-1", True, [], id="unconnected-pad"),
    pytest.param("fresh-2", True, [], id="later-replacement"),
])
def test_a_pulse_needs_a_confirmed_counterpart(kind, replacement, legacy):
    report = _pulse_case(kind, replacement)
    assert_loses_verdict(report, legacy)


def test_a_missing_pulse_is_already_inconclusive():
    report = _pulse_case("B", False)
    assert report["status"] == "inconclusive"
    assert report["reasons"] == [{
        "time_s": 0.0006,
        "text": "only the nominal loop changes gpio34 at 0.0006 s. That can be 2 µs off, and the run ends at 0.03 s, "
                "so nobody can say whether the run has this change. The changes of a pin are matched one after the "
                "other, so the two loops may already differ before",
    }]


def test_a_continuously_sliding_pulse_stays_closed():
    report = _pulse_case("sliding")
    assert report["status"] == "closed"
    assert report["reasons"] == []


def test_two_collinear_jumps_are_a_known_limit():
    """This known limit is documented in docs/firmware-coupling.md."""
    report = _pulse_case("two-jumps")
    assert report["status"] == "closed", report["reasons"]
    assert report["reasons"] == []


def test_feedback_with_a_followed_remainder_stays_closed():
    report = follow_case(close_pair=True)
    assert report["status"] == "closed"
    assert report["reasons"] == []


@pytest.mark.parametrize("bump, limit, fresh, legacy", [
    pytest.param(True, 399.7, False, [], id="extra-reaction-pulse"),
    pytest.param(False, 399.7, False,
                 [("the check timed has no margin for times that are 1 µs off: in the loop with gpio35 rising early "
                   "it is 0.3 µs from a limit, and that is known to 1 µs")], id="no-extra-pulse"),
    pytest.param(True, 400.2, False, ["the loop with gpio35 rising early leads to another conclusion"], id="adverse-limit"),
    pytest.param(True, 399.7, True, [], id="extra-reaction-prefix"),
])
def test_pad_reactions_must_match_before_corrections_are_transferred(bump, limit, fresh, legacy):
    device = {**PAD_DEVICE, "pins": [pin for pin in PAD_DEVICE["pins"] if pin["gpio"] != 34]}

    def answer(events):
        at = next((event.at_ns for event in events if event.channel == "gpio35" and event.value), None)
        if at is None:
            return []
        if fresh:
            states = [(703_000 if at >= 382_200 else 700_000, "1"), (800_000, "Z")]
            if at < 378_000:
                states = [(400_000, "1"), (500_000, "Z"), *states]
        elif at < 378_000 and bump:
            states = [(390_000, "1"), (392_000, "Z"), (400_000, "1"), (500_000, "Z")]
        else:
            states = [(400_000 if at < 378_000 else 415_000, "1"), (500_000, "Z"),
                      (703_000 if at >= 382_200 else 700_000, "1"), (800_000, "Z")]
        return [PadChange(time, 18, state, "N") for time, state in states]

    def checks(drives):
        at = next((time for time, state in drives[18] if 395 * US < time < 600 * US and state == "1"), None)
        margin = (at / US - limit) * US if at is not None else 50 * US
        end = (18, round(at * 1e9)) if at is not None else None
        return [{"id": "timed", "status": "pass" if margin >= 0 else "fail", "margin_s": margin,
                 "lengths": [(margin, None, end)]}]

    def build(variant):
        delta = 0.15 if variant.refined else 0
        waves = {"supply": [(0., 3.3), (1., 3.3)],
                 35: [(0., 0.), ((370 + delta) * US, 0.), ((390 + delta) * US, 3.3), (1., 3.3)]}
        return ExactCircuit(device, HORIZON_S, lambda _: waves, variant, checks=checks)

    report = _solve(device, answer, build)
    assert_loses_verdict(report, legacy)


@pytest.mark.parametrize("alias, fresh", [
    pytest.param(True, False, id="too-early-reverse"),
    pytest.param(True, True, id="inexact-placement"),
    pytest.param(False, False, id="real-reverse"),
])
def test_a_reverse_order_must_be_placed_at_the_requested_time(alias, fresh):
    device = coupling(step_ratio=2, pins=PINS, supply={
        **SUPPLY, "on_v": 2.9, "off_v": 2.0, "operating_v": [2.9, 3.6],
    })

    def answer(inputs):
        at = {event.channel: event.at_ns for event in inputs if event.value}
        delay = at.get("gpio34", 10**9) - at.get("gpio35", 0)
        return [PadChange(600_000, 18, "1", "N")] if 0 < delay < (100 if fresh else 5000) else []

    def build(variant):
        reverse = any(isinstance(fact, Pair) and first.channel == "gpio35" for fact, first in variant.settled.items())
        waves = {"supply": _steps(0.0, (360, 3.3)), 34: _steps(0.0, (400, 3.3)),
                 35: _steps(0.0, ((399.6 if fresh else 380) if reverse and alias else (400.5 if fresh else 401.9), 3.3))}
        checks = lambda drives: [{"id": "order", "status": "fail" if any(
            level == "1" for _, level in drives[18]) else "pass"}]
        return ExactCircuit(device, HORIZON_S, lambda _: waves, variant, checks=checks)

    report = _solve(device, answer, build)
    assert report["status"] == "inconclusive", report["reasons"]
    if alias:
        assert new_reasons(report, [])
    else:
        assert report["reasons"] == [{"time_s": 0.000399999,
                                      "text": "the loop with gpio35 before gpio34 at 0.0004 s leads to another conclusion"}]


@pytest.mark.parametrize("mode", ["replacement", "no-pulse", "same"])
def test_pad_replacements_are_not_matched_by_position_alone(mode):
    device = coupling(step_ratio=2, pins=[PINS[0], PINS[2]])
    usual = [(415_000, "1"), (500_000, "Z"), (520_000, "1"), (600_000, "Z")]
    finer = {"replacement": [(400_000, "1"), (410_000, "Z"), *usual[:2]], "no-pulse": usual[:2], "same": usual}

    def answer(events):
        at = next((event.at_ns for event in events if event.channel == "gpio35" and event.value), None)
        if at is None:
            return []
        return [PadChange(time, 18, state, "N") for time, state in (usual if at < 100_100 else finer[mode])]

    def build(variant):
        waves = {"supply": _steps(3.3), 35: _steps(0.0, (100.15 if variant.refined else 100, 3.3))}
        return ExactCircuit(device, HORIZON_S, lambda _: waves, variant,
                            checks=lambda _: [{"id": "always", "status": "pass"}])

    report = _solve(device, answer, build)
    if mode == "same":
        assert report["status"] == "closed"
        assert report["reasons"] == []
    else:
        legacy = [] if mode == "replacement" else [
            ("only the nominal loop changes gpio18 at 0.00052 s. That can be 1.3 µs off, and the run ends at 0.03 s, "
            "so nobody can say whether the run has this change. The changes of a pin are matched one after the other, "
            "so the two loops may already differ before")
        ]
        assert report["status"] == "inconclusive", report["reasons"]
        if legacy:
            assert [reason["text"] for reason in report["reasons"]] == legacy
        else:
            assert new_reasons(report, legacy), report["reasons"]


@pytest.mark.parametrize("case", ["looser", "one-boot"])
def test_a_displaced_spell_start_needs_a_confirmed_match(case):
    def checks(drives):
        first = next((at for at, level in drives[18] if level != "Z"), None)
        if case == "looser":
            margin = 50 * US if first is None else 250 * US - first
            start = (18, round(first * 1e9)) if first is not None else None
            lengths = [(margin, start, None)]
        else:
            margin = 50 * US if first is None else first - 189.7 * US
            end = (18, round(first * 1e9)) if first is not None else None
            lengths = [(margin, None, end)]
        return [{"id": "time", "status": "pass" if margin >= 0 else "fail", "margin_s": margin, "lengths": lengths}]

    def build(variant):
        move = 300 if variant.refined else 0
        supply = ((190 + move, 2.95), (250 + move, 3.3)) if case == "looser" else ((190 + move, 2.95), (650, 3.3))
        enable = ((100, 3.3), (200, 0.0), (400, 3.3), (500, 0.0)) if case == "looser" else ((100, 3.3), (600, 0.0))
        waves = {"supply": _steps(3.3, *supply), "enable": _steps(0.0, *enable)}
        return ExactCircuit(SPELL_DEVICE, HORIZON_S, lambda _: waves, variant, checks=checks)

    legacy = [
        ("the check time has no margin for times that are 1 µs off: in the loop with all outputs low below its range "
         "it changes if every output comes when the finer loop shows it"),
        ("the check time has no margin for times that are 1 µs off: in the loop with all outputs low below its range "
         "it is 540 µs from a limit, and that is known to 1 µs"),
    ] if case == "looser" else []
    report = _solve(SPELL_DEVICE, lambda _: [], build)
    assert report["status"] == "inconclusive", report["reasons"]
    if legacy:
        assert [reason["text"] for reason in report["reasons"]] == legacy
    else:
        assert new_reasons(report, legacy), report["reasons"]


def test_status_only_checks_cannot_use_an_unconfirmed_pad_correction():
    def answer(events):
        times = {event.channel: event.at_ns for event in events if event.value and event.at_ns}
        if "gpio35" not in times:
            return []
        early = times["gpio35"] < 378_000
        delayed = times.get("gpio34", 0) >= 600_100
        prefix = [(390_000, "1"), (392_000, "Z")] if early else []
        states = [*prefix, (400_000 if early else 415_000, "1"), (500_000, "Z"),
                  (703_000 if delayed else 700_000, "1"), (800_000, "Z")]
        return [PadChange(at, 18, state, "N") for at, state in states]

    def checks(drives):
        valid = any(397.5 * US < time < 600 * US and state == "1" for time, state in drives[18])
        return [{"id": "timed", "status": "pass" if valid else "fail"}]

    def build(variant):
        edge = (600.15 if variant.refined else 600) * US
        waves = {"supply": [(0., 3.3), (1., 3.3)],
                 34: [(0., 0.), (edge - 1e-9, 0.), (edge + 1e-9, 3.3), (1., 3.3)],
                 35: [(0., 0.), (370 * US, 0.), (390 * US, 3.3), (1., 3.3)]}
        return ExactCircuit(PAD_DEVICE, HORIZON_S, lambda _: waves, variant, checks=checks)

    report = _solve(PAD_DEVICE, answer, build)
    assert report["status"] == "inconclusive", report["reasons"]
    assert new_reasons(report, [])


@pytest.mark.parametrize("deadline, status", [
    pytest.param(705, "closed", id="replacement-accepted"),
    pytest.param(700.5, "inconclusive", id="tight-deadline"),
])
def test_moved_pad_replacement_is_a_known_limit(deadline, status):
    """This known limit is documented in docs/firmware-coupling.md."""
    device = coupling(step_ratio=2, pins=[
        PINS[0], {"gpio": 19, "pad": "31", "output": DRIVE}, PINS[1],
    ])

    def answer(events):
        rising = next((event.at_ns for event in events if event.channel == "gpio34" and event.value), None)
        return [PadChange(150_000, 18, "1", "N"), *(
            [PadChange(rising + 100_000, 19, "1", "N")] if rising is not None else []
        )]

    def checks(drives):
        return [{"id": "answered", "status": "pass" if any(
            state == "1" and at <= deadline * US for at, state in drives[19]) else "fail"}]

    def build(variant):
        def waves(drives):
            at = next((time for time, state in drives[18] if state == "1"), None)
            start = 610 if at is not None and at > 150.25 * US else 600
            return {"supply": _steps(3.3), 34: _steps(0.0, (start, 3.3), (start + 50, 0.0))}

        return ExactCircuit(device, HORIZON_S, waves, variant, checks=checks)

    report = _solve(device, answer, build)
    assert report["status"] == status, report["reasons"]
    expected = [] if deadline == 705 else [{
        "time_s": 0.0,
        "text": "the check answered has no margin for times that are 1 µs off: it changes if all outputs come later",
    }]
    assert report["reasons"] == expected


def test_an_unknown_pad_with_a_late_input_does_not_crash():
    device = coupling(step_ratio=2, pins=[{**PINS[0], "unknown": {"longest_s": 1, "reason": "fixture"}}, PINS[1]])

    def answer(_):
        return [PadChange(100_000, 18, "X", "N"), PadChange(200_000, 18, "1", "N")]

    def build(variant):
        def waves(drives):
            low = any(level == "0" for _, level in drives[18])
            return {"supply": _steps(3.3), 34: _steps(0.0, *((30_400, 3.3),) if not low else ())}

        return ExactCircuit(device, HORIZON_S, waves, variant)

    report = _solve(device, answer, build)
    assert report["status"] == "closed", report["reasons"]
    assert report["reasons"] == []


@pytest.mark.parametrize("scenario", [
    pytest.param("same-nanosecond", id="two-inputs-split-across-nanoseconds"),
    pytest.param("reverse-order", id="last-input-changes-in-reverse-order"),
    pytest.param("off-time", id="input-rise-moves-before-enable"),
])
def test_equivalent_input_histories_keep_their_verdict(scenario):
    enable = {"pad": "7", "thresholds": PAD_INPUT, "minimum_low_s": 0.0}
    device = coupling(step_ratio=2, pins=PINS, **({"enable": enable} if scenario == "off-time" else {}))

    def answer(events):
        relevant = [event for event in events if event.channel in ("gpio34", "gpio35") and event.at_ns and event.value]
        if scenario == "off-time":
            relevant = [event for event in events if event.channel == "gpio34" and event.at_ns and not event.value]
        return [PadChange(max(event.at_ns for event in relevant) + 50_000, 18, "1", "N")] if relevant else []

    def build(variant):
        if scenario == "same-nanosecond":
            shift = 0.0005 if variant.refined else 0
            waves = {34: _steps(0, (400 + shift, 3.3)), 35: _steps(0, (400.0004 + shift, 3.3))}
        elif scenario == "reverse-order":
            waves = {34: _steps(0, (400, 3.3)), 35: _steps(0, (401.9, 3.3))}
        else:
            waves = {34: _steps(0, (160, 3.3), (400, 0)), 35: _steps(0)}
            waves["enable"] = [(0, 0), (100 * US, 0), (200 * US, 3.3), (1, 3.3)]
        return ExactCircuit(device, HORIZON_S, lambda _: {"supply": _steps(3.3), **waves}, variant,
                            checks=lambda _: [{"id": "stable", "status": "pass"}])

    report = _solve(device, answer, build)
    assert report["status"] == "closed", report["reasons"]
    assert report["reasons"] == []


def test_a_zero_shift_replacement_pulse_does_not_borrow_a_small_allowance():
    device = {**PAD_DEVICE, "pins": [pin for pin in PAD_DEVICE["pins"] if pin["gpio"] != 34]}

    def answer(events):
        at = next((event.at_ns for event in events if event.channel == "gpio35" and event.value), None)
        if at is None:
            return []
        early = at < 378_000
        states = ([(390_000, "1"), (392_000, "Z"), (400_000, "1"), (500_000, "Z")] if early else
                  [(415_000, "1"), (500_000, "Z"), (703_000 if at >= 382_200 else 700_000, "1"), (800_000, "Z")])
        return [PadChange(time, 18, state, "N") for time, state in states]

    def checks(drives):
        at = next((time for time, state in drives[18] if 385 * US < time < 395 * US and state == "1"), None)
        margin = 50 * US if at is None else at - 387 * US
        end = (18, round(at * 1e9)) if at is not None else None
        return [{"id": "pulse", "status": "pass", "margin_s": margin, "lengths": [(margin, None, end)]}]

    def build(variant):
        delta = 0.15 if variant.refined else 0
        waves = {"supply": _steps(3.3), 35: [(0., 0.), ((370 + delta) * US, 0.),
                                               ((390 + delta) * US, 3.3), (1., 3.3)]}
        return ExactCircuit(device, HORIZON_S, lambda _: waves, variant, checks=checks)

    report = _solve(device, answer, build)
    assert report["status"] == "inconclusive", report["reasons"]
    assert report["reasons"]


def test_a_shared_nanosecond_does_not_make_a_forced_reverse_natural():
    device = coupling(step_ratio=2, pins=PINS)

    def answer(inputs):
        at = {event.channel: event.at_ns for event in inputs if event.value and event.at_ns}
        lead = at.get("gpio34", 0) - at.get("gpio35", 0)
        return [PadChange(600_000, 18, "1", "N")] if 0 < lead < 100 else []

    def build(variant):
        reverse = any(isinstance(fact, Pair) and first.channel == "gpio35" for fact, first in variant.settled.items())
        waves = {"supply": _steps(3.3), 34: _steps(0, (400, 3.3)),
                 35: _steps(0, (399.6 if reverse else 399.9995, 3.3))}
        return ExactCircuit(device, HORIZON_S, lambda _: waves, variant,
                            checks=lambda drives: [{"id": "order", "status": "fail" if any(
                                level == "1" for _, level in drives[18]) else "pass"}])

    report = _solve(device, answer, build)
    assert report["status"] == "inconclusive", report["reasons"]
    assert report["reasons"]


def test_a_forced_reverse_shifted_as_a_block_was_not_tried():
    device = coupling(step_ratio=2, pins=PINS)

    def build(variant):
        reverse = any(isinstance(fact, Pair) and first.channel == "gpio35" for fact, first in variant.settled.items())
        shift = 0.5 if reverse else 0
        waves = {"supply": _steps(3.3), 34: _steps(0, (400 + shift, 3.3)),
                 35: _steps(0, (401.9 + shift, 3.3))}
        return ExactCircuit(device, HORIZON_S, lambda _: waves, variant,
                            checks=lambda _: [{"id": "stable", "status": "pass"}])

    report = _solve(device, lambda _: [], build)
    assert report["status"] == "inconclusive", report["reasons"]
    assert any("nobody tried" in reason["text"] for reason in report["reasons"])


def test_a_natural_order_needs_no_placement_record():
    device = coupling(step_ratio=2, pins=PINS)
    removed = []

    class WithoutNaturalPlacement(ExactCircuit):
        def solve(self, run, inputs):
            observation = super().solve(run, inputs)
            view = observation.view
            kept = {}
            for pair, placement in view._placed_pairs.items():
                if placement.moved_from_s == placement.moved_to_s:
                    removed.append(pair)
                else:
                    kept[pair] = placement
            return replace(observation, view=replace(view, _placed_pairs=kept))

    def build(variant):
        waves = {"supply": _steps(3.3), 34: _steps(0, (400, 3.3)), 35: _steps(0, (401.9, 3.3))}
        return WithoutNaturalPlacement(device, HORIZON_S, lambda _: waves, variant,
                                       checks=lambda _: [{"id": "stable", "status": "pass"}])

    report = _solve(device, lambda _: [], build)
    assert removed
    assert report["status"] == "closed", report["reasons"]
    assert report["reasons"] == []


def test_a_reused_judgment_with_an_unmapped_reaction_is_a_known_limit(monkeypatch):
    """On a variant loop only positive evidence withdraws a pad correction; this known limit is in docs/firmware-coupling.md."""
    from tracecad.sim.firmware.margins import Margins

    reused = []
    commit = Margins._commit_all

    def record_reuse(margins, staged, run):
        reused.extend(item.item.variant for item in staged if item.known and item.item.variant.settled)
        return commit(margins, staged, run)

    monkeypatch.setattr(Margins, "_commit_all", record_reuse)

    def answer(events):
        first = next((event.at_ns for event in events if event.channel == "gpio34" and event.value), None)
        return [PadChange(400_000 if first is None or first < 100_100 else 403_000, 18, "1", "N")]

    def build(variant):
        delta = 0.15 if variant.refined else 0
        waves = {"supply": _steps(3.3), 34: _steps(0, (100 + delta, 3.3)),
                 35: [(0, 0), (380 * US, 0), (420 * US, 3.3), (1, 3.3)]}
        return ExactCircuit(PAD_DEVICE, HORIZON_S, lambda _: waves, variant,
                            checks=lambda _: [{"id": "stable", "status": "pass"}])

    report = _solve(PAD_DEVICE, answer, build)
    assert reused
    assert report["status"] == "closed", report["reasons"]
    assert report["reasons"] == []


def _switch_off_answer(inputs):
    off = next((event.at_ns for event in inputs if event.channel == "enable" and not event.value and event.at_ns), 10**9)
    rise = next((event.at_ns for event in inputs if event.channel == "gpio34" and event.value), 10**9)
    return [PadChange(rise + 200, 18, "1", "N"), PadChange(off, 18, "Z", "N")] if rise + 200 < off else []


@pytest.mark.parametrize("moves_ns", [
    pytest.param(0, id="switch-off-stays"),
    pytest.param(5, id="switch-off-5-ns-later"),
    pytest.param(200, id="switch-off-200-ns-later"),
    pytest.param(600, id="switch-off-past-the-gated-input"),
    pytest.param(900, id="switch-off-far-past-the-gated-input"),
])
def test_an_answer_that_moves_the_switch_off_still_takes_the_forced_order(moves_ns):
    """The firmware answers an input that it is told just before the switch-off, and that answer delays the switch-off."""
    device = coupling(step_ratio=2, pins=PINS, enable={"pad": "7", "thresholds": LEVELS, "minimum_low_s": 0.0})

    def build(variant):
        def waves(drives):
            answered = any(level == "1" and time < 100 * US for time, level in drives[18])
            return {"supply": _steps(3.3), "enable": _steps(3.3, (100 + (moves_ns / 1000 if answered else 0), 0.0)),
                    34: _steps(0.0, (100.5, 3.3)), 35: _steps(0.0)}

        return ExactCircuit(device, HORIZON_S, waves, variant, checks=lambda _: [{"id": "stable", "status": "pass"}])

    report = _solve(device, _switch_off_answer, build)
    assert report["status"] == "closed", report["reasons"]
    assert report["reasons"] == []


@pytest.mark.parametrize("finer_us, status", [
    pytest.param(100.2, "closed", id="stays-after-the-start"),
    pytest.param(99.7, "closed", id="crosses-the-start-within-tolerance"),
    pytest.param(98.0, "inconclusive", id="moves-further-than-the-tolerance"),
])
def test_an_input_that_a_finer_solver_moves_across_a_start_keeps_its_counterpart(finer_us, status):
    """The nominal loop tells the rise 0.5 us after the start. With finer steps the chip may find it when it starts."""
    device = coupling(step_ratio=2, pins=PINS, enable={"pad": "7", "thresholds": LEVELS, "minimum_low_s": 0.0})

    def build(variant):
        waves = {"supply": _steps(3.3), "enable": _steps(0.0, (100, 3.3)),
                 34: _steps(0.0, (finer_us if variant.refined else 100.5, 3.3)), 35: _steps(0.0)}
        return ExactCircuit(device, HORIZON_S, lambda _: waves, variant, checks=lambda _: [{"id": "stable", "status": "pass"}])

    report = _solve(device, lambda _: [], build)
    assert report["status"] == status, report["reasons"]
    expected = [] if status == "closed" else [{
        "time_s": 0.0001005,
        "text": "the change of gpio34 at 0.0001005 s in the nominal loop is not shown to be the one at 0.0001 s in the "
                "finer loop, so nobody can say whether the run has this change",
    }]
    assert report["reasons"] == expected


@pytest.mark.parametrize("mode", ["extra-pulse", "no-extra-pulse", "same-pads"])
def test_an_extra_pulse_behind_a_start_snapshot_cannot_borrow_another_correction(mode):
    """A chip that starts late finds GPIO34 high already, so its reactions have other inputs before them than the nominal ones."""
    band = {name: {"supply_fraction": share} for name, share in (
        ("low", 0.25), ("high", 0.75), ("rising", 0.5), ("falling", 0.5),
    )}
    device = coupling(step_ratio=2, pins=PAD_DEVICE["pins"], enable={"pad": "7", "thresholds": band, "minimum_low_s": 0.0})
    no_margin = "the check timed has no margin for times that are 1 µs off: in the loop with enable rising "

    def answer(events):
        start = next((event.at_ns for event in events if event.channel == "enable" and event.value), None)
        high = next((event.at_ns for event in events if event.channel == "gpio34" and event.value), None)
        trigger = next((event.at_ns for event in events if event.channel == "gpio35" and event.value and event.at_ns), None)
        if trigger is None:
            return []
        found = start is not None and high == start and mode != "same-pads"
        prefix = [(390_000, "1"), (392_000, "Z")] if found and mode == "extra-pulse" else []
        states = [*prefix, (400_000 if found else 415_000, "1"), (500_000, "Z"),
                  (703_000 if trigger >= 382_200 else 700_000, "1"), (800_000, "Z")]
        return [PadChange(at, 18, state, "N") for at, state in states]

    def checks(drives):
        at = next((time for time, state in drives[18] if 395 * US < time < 600 * US and state == "1"), None)
        margin = (at / US - 399.7) * US if at is not None else 50 * US
        end = (18, round(at * 1e9)) if at is not None else None
        return [{"id": "timed", "status": "pass" if margin >= 0 else "fail", "margin_s": margin,
                 "lengths": [(margin, None, end)]}]

    def build(variant):
        delta = 0.15 if variant.refined else 0
        waves = {"supply": _steps(3.3), "enable": [(0., 0.), (100 * US, 0.), (200 * US, 3.3), (1., 3.3)],
                 34: _steps(0.0, (160, 3.3)),
                 35: [(0., 0.), ((370 + delta) * US, 0.), ((390 + delta) * US, 3.3), (1., 3.3)]}
        return ExactCircuit(device, HORIZON_S, lambda _: waves, variant, checks=checks)

    report = _solve(device, answer, build)
    texts = [reason["text"] for reason in report["reasons"]]
    if mode == "same-pads":
        assert report["status"] == "closed", report["reasons"]
        assert texts == []
    elif mode == "no-extra-pulse":
        assert report["status"] == "inconclusive"
        assert report["reasons"] == [{
            "time_s": 0.0,
            "text": no_margin + "late, gpio35 rising early it is 0.3 µs from a limit, and that is known to 1 µs",
        }]
    else:
        assert report["status"] == "inconclusive", report["reasons"]
        assert texts[:2] == [
            no_margin + "late, gpio35 rising early it is 0.3 µs from a limit, and that is known to 7 µs",
            no_margin + "late, gpio35 rising late it is 0.3 µs from a limit, and that is known to 7 µs",
        ]
        assert all(text.startswith(no_margin) and text.endswith("it is 0.3 µs from a limit, and that is known to 7 µs")
                   for text in texts)
