"""Hidden raw transitions must not make a later order look certain."""

import pytest
from coupling_fixtures import DRIVE, SUPPLY, ExactCircuit, ScriptedGuest, coupling

from tracecad.sim.firmware.corner import Setup
from tracecad.sim.firmware.couple import couple_corners
from tracecad.sim.firmware.history import PadChange
from tracecad.sim.firmware.variants import Switching

US, HORIZON_S = 1e-6, 0.03
EXACT_LEVELS = {name: {"volts": 1.0} for name in ("low", "high", "rising", "falling")}
WIDE_LEVELS = {"low": {"volts": 1.0}, "high": {"volts": 2.5}, "rising": {"volts": 2.0}, "falling": {"volts": 1.5}}


def _step_line(initial, *steps):
    points = [(0.0, initial)]
    for at_us, value in steps:
        points.extend((((at_us - 0.0001) * US, points[-1][1]), ((at_us + 0.0001) * US, value)))
    return [*points, (1.0, points[-1][1])]


def _answer(inputs):
    rise = next((event.at_ns for event in inputs if event.channel == "gpio34" and event.value), None)
    fall = next((event.at_ns for event in inputs if event.channel == "detector" and not event.value and event.at_ns), None)
    return [PadChange(600_000, 18, "1", "N")] if rise is not None and (fall is None or rise < fall) else []


def _check(drives):
    alarm = any(500 * US < at_s < 800 * US for at_s, _ in drives[18])
    return [{"id": "alarm", "status": "fail" if alarm else "pass"}]


def _run(ratio, answer, lines, *, switching_variant=False, detector_levels=(2.5,), rounds=None):
    pins = [{"gpio": 18, "pad": "30", "output": DRIVE}, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}]
    if switching_variant:
        pins.append({"gpio": 35, "pad": "8", "input": WIDE_LEVELS})
    budget = {"budget": {"rounds": rounds}} if rounds is not None else {}
    config = coupling(step_ratio=ratio, pins=pins, supply={
        **SUPPLY, "on_v": 2.9, "off_v": 2.0, "operating_v": [2.9, 3.6], "detector_v": list(detector_levels),
        "below_range": {"longest_s": 1.0, "reason": "test"},
    }, **budget)
    setup = Setup(config, ScriptedGuest(config, answer),
                  lambda variant: ExactCircuit(config, HORIZON_S, lines(variant), variant, checks=_check))
    (corner,) = couple_corners({"nominal": setup}, HORIZON_S)["corners"]
    return corner


@pytest.mark.parametrize("bump_in, ratio, nominal_gap_us, finer_gap_us, expected", [
    pytest.param("finer", 2, 2.2, 2.05, "inconclusive", id="finer-only"),
    pytest.param("nominal", 2, 2.4, 2.4, "inconclusive", id="nominal-only-with-residual"),
    pytest.param("opposite", 3, 2.00114, 2.00114, "inconclusive", id="raw-sequences-diverge-before-witness"),
    pytest.param("finer", 3, 2.00114, 2.00114, "inconclusive", id="sub-nanosecond-shift"),
    pytest.param("finer", 2, 12, 11.85, "closed", id="hidden-pulse-with-no-nearby-change"),
    pytest.param(None, 2, 2.2, 2.05, "inconclusive", id="no-hidden-pulse"),
    pytest.param(None, 2, 12, 11.85, "closed", id="no-hidden-pulse-with-clear-order"),
])
def test_a_detector_pulse_while_off_cannot_hide_an_uncertain_order(bump_in, ratio, nominal_gap_us, finer_gap_us, expected):
    moves_with_drive = bump_in == "nominal"

    def answer(inputs):
        booted = any(event.channel == "enable" and event.value for event in inputs)
        return [PadChange(380_000, 18, "1", "N")] if moves_with_drive and booted else _answer(inputs)

    def lines(variant):
        bump = ((300, 2.7), (330, 2.2)) if bump_in == ("finer" if variant.refined else "nominal") else ()
        initial_v, fallen_v = 2.2, 2.4
        if bump_in == "opposite":
            initial_v, fallen_v = 2.5, 2.3
            bump = ((300, 2.3 if variant.refined else 2.7), (330, initial_v))
        gap_us = finer_gap_us if variant.refined else nominal_gap_us

        def waves(drives):
            fall_us = 400
            if variant.refined and moves_with_drive and any(level == "1" and time < 400 * US for time, level in drives[18]):
                fall_us += 0.08
            if variant.refined and ratio == 3:
                fall_us += 0.0008
            return {"supply": _step_line(initial_v, *bump, (360, 3.3), (fall_us, fallen_v), (900, 0.0)),
                    34: _step_line(0.0, (400 + gap_us, 3.3))}

        return waves

    detector_levels = (2.4, 2.6) if bump_in == "opposite" else (2.5,)
    # The nominal-only case uses a legal budget that closes both loops but leaves the finer remainder to judge.
    corner = _run(ratio, answer, lines, detector_levels=detector_levels, rounds=2 if moves_with_drive else None)
    assert corner["status"] == expected, corner["reasons"]
    (check,) = corner["checks"]
    assert check["status"] == ("unknown" if expected == "inconclusive" else "pass")
    assert any("detector and gpio34" in reason["text"] for reason in corner["reasons"]) == (expected == "inconclusive")


@pytest.mark.parametrize("gap_us, reason", [(2.2, "nobody tried the other order"), (1.9, "leads to another conclusion")])
def test_a_variant_with_a_hidden_pulse_cannot_borrow_a_later_crossings_error(gap_us, reason):
    def lines(variant):
        switched = Switching("gpio35", "rising") in variant.settled
        bump = ((300, 2.7), (330, 2.2)) if switched else ()
        rise_us = 400 + (gap_us if switched else (9.85 if variant.refined else 10))
        later_fall_us = 699.2 if variant.refined else 700
        return lambda _: {
            "supply": _step_line(2.2, *bump, (360, 3.3), (400, 2.4), (500, 2.7), (later_fall_us, 2.4), (900, 0.0)),
            34: _step_line(0.0, (rise_us, 3.3)),
            35: [(0.0, 0.0), (370 * US, 0.0), (390 * US, 3.3), (1.0, 3.3)],
        }

    corner = _run(2, _answer, lines, switching_variant=True)
    assert corner["status"] == "inconclusive", corner["reasons"]
    assert any("gpio35 rising" in item["text"] and reason in item["text"] for item in corner["reasons"])
