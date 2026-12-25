"""Frequency limits must not hide a small timing margin on the other side."""

import shutil

import pytest
from coupling_fixtures import ExactCircuit, ScriptedGuest, coupling, rc_design

from tracecad.sim.firmware.corner import Loops, Setup
from tracecad.sim.firmware.couple import couple, couple_corners
from tracecad.sim.firmware.margins import Margins
from tracecad.sim.firmware.variants import REFINED

requires_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


def clock_report(**limits):
    """An independent 1 kHz clock, with the same waveform for every choice of limits."""
    chip = coupling(tolerance_s=1e-6, shortest_pulse_s=50e-6)
    check = {"id": "rate", "requirement": "clock", "probe": "clock", "metric": "frequency", "threshold": 1.65, **limits}
    design = rc_design(duration_s=0.005, step_s=5e-6, assertions=[check])
    design["components"].append({"ref": "R2", "value": "10k", "pins": {"1": "CLK", "2": "GND"}})
    spec = design["simulation_spec"]
    spec["bindings"]["R2"] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
    spec["requirements"] = {"clock": "Clock frequency"}
    spec["couplings"] = [chip]
    bench = spec["testbenches"][0]
    edges = [[(cycle + offset) * 1e-3, level] for cycle in range(5)
             for offset, level in ((0.24, 0.0), (0.26, 3.3), (0.74, 3.3), (0.76, 0.0))]
    bench["sources"].append({"id": "clock", "net": "CLK", "kind": "pwl", "value": 0.0,
                             "points": [[0.0, 0.0], *edges, [0.005, 0.0]]})
    bench["probes"].append({"id": "clock", "net": "CLK", "kind": "voltage"})
    report = couple(design, ScriptedGuest(chip, lambda _: []))
    (corner,) = report["corners"]
    assert corner["status"] == report["status"], corner
    (rate,) = corner["checks"]
    assert rate["value"] == pytest.approx(1000.0)
    return corner, rate


@requires_ngspice
@pytest.mark.parametrize("minimum", [None, 0.0, 1e-308, 1e-310, -1e-310])
def test_a_tiny_lower_limit_cannot_hide_the_upper_period_margin(minimum):
    """1000.5 Hz leaves only 0.5 µs of room. The two edges need 2 µs."""
    limits = {} if minimum is None else {"minimum": minimum}
    corner, rate = clock_report(maximum=1000.5, **limits)
    assert rate["minimum"] == minimum
    assert (corner["status"], rate["status"]) == ("inconclusive", "unknown")
    assert any("rate" in reason["text"] for reason in corner["reasons"])


@requires_ngspice
@pytest.mark.parametrize(("limits", "expected"), [
    ({"maximum": 1100.0}, "pass"),
    ({"minimum": 1e-310, "maximum": 1100.0}, "pass"),
    ({"minimum": -1e-310, "maximum": 1100.0}, "pass"),
    ({"minimum": 999.5}, "unknown"),
    ({"minimum": 1e-310, "maximum": 900.0}, "fail"),
    ({"maximum": 1e-310}, "fail"),
    ({"maximum": -1e-310}, "fail"),
])
def test_frequency_verdict_respects_the_remaining_margin(limits, expected):
    corner, rate = clock_report(**limits)
    assert rate["status"] == expected
    assert corner["status"] == ("inconclusive" if expected == "unknown" else "closed")


def frequency_pair(nominal_hz, finer_hz, **limits):
    """Synthetic adapter readings. Even a missing measurement claims the same passing status."""
    chip = coupling(tolerance_s=1e-6, step_ratio=4)
    lines = {"supply": [(0.0, 3.3), (1.0, 3.3)], 34: [(0.0, 0.0), (1.0, 0.0)]}

    def circuit_for(variant):
        row = {"name": "rate", "metric": "frequency", "status": "pass", **limits}
        value = finer_hz if variant.refined else nominal_hz
        if value is not None:
            row["value"] = value
        return ExactCircuit(chip, 0.01, lambda _: lines, variant, checks=lambda _: [row])

    return Setup(chip, ScriptedGuest(chip, lambda _: []), circuit_for)


@pytest.mark.parametrize(("nominal_hz", "finer_hz", "minimum", "expected_s"), [
    (1000.0, 1000 / 3, 1e-13, 0.008 / 3),  # A 2 ms difference, not the rounded 1.953125 ms.
    (999999.9971, 980392.1568627452, 0.03125, 26.6666628e-9),
])
def test_period_error_survives_unequal_rounded_distances(nominal_hz, finer_hz, minimum, expected_s):
    """The 4× timing allowance must depend on the periods, not their distance from a common bound."""
    loops = Loops(frequency_pair(nominal_hz, finer_hz, minimum=minimum), 0.01)
    (finer,) = loops.compare([REFINED])
    # The guest drives nothing, so fixed outputs and the finer loop have the same measurement.
    margins = Margins(loops, finer, finer.closure, 4)
    assert margins._length_errors_s == pytest.approx([expected_s], rel=1e-10, abs=1e-18)


@pytest.mark.parametrize(("finer_hz", "maximum", "expected"), [
    (1000.0, 1150.0, "pass"), (1 / 0.0011, 1150.0, "unknown"), (1 / 0.0011, 1200.0, "pass"),
])
def test_changed_period_needs_room_at_the_upper_limit(finer_hz, maximum, expected):
    """100 µs of movement needs 135⅓ µs in total. The two ceilings leave 130.4 and 166.7 µs."""
    setup = frequency_pair(1000.0, finer_hz, maximum=maximum)
    (corner,) = couple_corners({"nominal": setup}, 0.01)["corners"]
    assert corner["checks"][0]["status"] == expected
    assert corner["status"] == ("closed" if expected == "pass" else "inconclusive")


@pytest.mark.parametrize("finer_hz", [None, 0.0, -1.0, float("nan"), float("inf"), 1e-310])
def test_invalid_finer_frequency_cannot_confirm_a_pass(finer_hz):
    setup = frequency_pair(1000.0, finer_hz, maximum=5000.0)
    (corner,) = couple_corners({"nominal": setup}, 0.01)["corners"]
    assert corner["status"] == "inconclusive"
    assert corner["checks"][0]["status"] == "unknown"
    assert any("rate" in reason["text"] for reason in corner["reasons"])


@pytest.mark.parametrize("missing", ["repeat", "own-finer"])
def test_a_valid_fixed_output_pair_cannot_cover_a_missing_frequency(missing):
    good = frequency_pair(1000.0, 1000.0, maximum=5000.0)
    absent = frequency_pair(None, None, maximum=5000.0)
    ordinary, refined = iter(("nominal", "repeat")), iter(("fixed", "own-finer"))
    seen = set()

    def circuit_for(variant):
        phase = next(refined if variant.refined else ordinary, "other")
        seen.add(phase)
        return (absent if phase == missing else good).circuit_for(variant)

    setup = Setup(good.coupling, good.guest, circuit_for)
    (corner,) = couple_corners({"nominal": setup}, 0.01)["corners"]
    assert missing in seen
    assert corner["status"] == "inconclusive"
    assert corner["checks"][0]["status"] == "unknown"
    assert any("rate" in reason["text"] for reason in corner["reasons"])
