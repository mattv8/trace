"""A deadline must survive the refinement the sample budget permits."""

from bisect import bisect_right
from dataclasses import replace
from itertools import cycle
from types import SimpleNamespace

import pytest
from coupling_fixtures import (
    EXACT_LEVELS,
    ExactCircuit,
    ScriptedGuest,
    coupling,
    rc_design,
)
from test_coupling_soundness import (
    LOW,
    OUTPUT,
    STEADY,
    US,
    answer_after,
    by,
    edge,
    ramp,
    stays_low,
)

from tracecad.sim.firmware.chip import ChipBoundary
from tracecad.sim.firmware.circuit import BenchCircuit
from tracecad.sim.firmware.corner import Setup
from tracecad.sim.firmware.couple import couple_corners

HORIZON = 0.006  # The 60,000-step budget prevents refining below 100 ns.


def chip(requested):
    return coupling(pins=[OUTPUT, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}], tolerance_s=0.1 * US,
                    shortest_pulse_s=US, step_ratio=requested, budget={"solvers": 1})


def verdict(settings, circuit_for, horizon):
    setup = Setup(settings, ScriptedGuest(settings, answer_after(100, gpio=18)), circuit_for)
    return couple_corners({"nominal": setup}, horizon)["corners"][0]


def deadline_bench(step_us, requested, deadline_us, *, witness=False):
    settings = chip(requested)
    design = rc_design(duration_s=HORIZON, step_s=step_us * US)

    def circuit_for(variant):
        bench = BenchCircuit(design, settings, "nominal", variant)
        crossing_us = 100.235 if witness else 100.090 if variant.refined else 100.000
        # Only replace the solve. Undo ExactCircuit's own grid multiplier so samples match the real adapter.
        samples = HORIZON / bench._largest_step_s / (requested if variant.refined else 1)
        history = ExactCircuit(settings, HORIZON, lambda _: {"supply": STEADY, 34: edge(crossing_us * US)},
                               variant, samples=samples, checks=by(deadline_us, gpio=18))
        bench.solve = history.solve
        return bench

    return verdict(settings, circuit_for, HORIZON)


@pytest.mark.parametrize(("step_us", "requested", "deadline_us", "known_ns", "status", "check"), [
    pytest.param(0.30, 4, 200.227, 235, "inconclusive", "unknown", id="four-to-three"),
    pytest.param(3 / 13, 4, 200.227, 258.823529, "inconclusive", "unknown", id="four-to-30-over-13"),
    pytest.param(0.1875, 2.5, 200.270, 292.857143, "inconclusive", "unknown", id="2.5-to-1.875"),
    pytest.param(0.48, 4, 200.227, 220, "closed", "pass", id="uncapped-four"),
])
def test_deadline_uses_the_refinement_that_fits(step_us, requested, deadline_us, known_ns, status, check):
    """A 90 ns shift plus 100 ns tolerance reaches past the deadline only on the capped grids."""
    corner = deadline_bench(step_us, requested, deadline_us)
    assert corner["estimates"]["loop_shift_s"] == pytest.approx(90e-9, rel=1e-6, abs=0)
    assert corner["estimates"]["refined_shift_s"] == pytest.approx(90e-9, rel=1e-6, abs=0)
    assert (corner["status"], corner["checks"][0]["status"]) == (status, check)
    assert corner["estimates"]["known_to_s"] == pytest.approx(known_ns * 1e-9, rel=1e-6, abs=0)


def test_the_capped_deadline_has_a_failing_witness():
    """The input at 100.235 µs puts the response at 200.235 µs, after the 200.227 µs deadline."""
    assert deadline_bench(0.30, 4, 200.227, witness=True)["checks"][0]["status"] == "fail"


@pytest.mark.parametrize(("finer_ns", "fine_samples"), [
    pytest.param([None], 4000, id="missing"), pytest.param([float("nan")], 4000, id="nan"),
    pytest.param([0], 4000, id="zero"), pytest.param([400], 4000, id="unchanged"),
    pytest.param([300], 4000, id="too-little"), pytest.param([100, 150], 4000, id="disagree"),
    pytest.param([100], 1000, id="promises-100ns-but-keeps-400ns"),
])
def test_dense_samples_without_a_credible_refinement_cannot_close(finer_ns, fine_samples):
    settings, horizon = chip(4), 400 * US
    steps = cycle(finer_ns)

    def circuit_for(variant):
        circuit = ExactCircuit(settings, horizon, lambda _: {"supply": STEADY, 34: edge(100 * US)},
                               variant, samples=fine_samples / 4 if variant.refined else 1000, checks=by(200.227, gpio=18))
        adapter = SimpleNamespace(solve=circuit.solve, follow=circuit.follow)
        step = next(steps) if variant.refined else 400
        if step is not None:
            adapter.max_step_s = step * 1e-9
        return adapter

    corner = verdict(settings, circuit_for, horizon)
    assert corner["status"] == "inconclusive"
    assert corner["checks"][0]["status"] == "unknown"
    assert any("refinement" in reason["text"].lower() for reason in corner["reasons"])


def without_credit(corner, phase=None):
    assert corner["status"] == "inconclusive"
    assert any("refinement" in reason["text"].lower() for reason in corner["reasons"])
    assert "coverage" not in corner
    assert "refinement" not in corner
    assert "known_to_s" not in corner["estimates"]
    assert "finer_left_s" not in corner["estimates"]
    if phase == "nominal":
        assert corner["checks"] == []
        assert "events_sha256" not in corner
        assert "waveform_sha256" not in corner
    else:
        # The trustworthy nominal pass survives a bad later observation only as unknown.
        assert [check["status"] for check in corner["checks"]] == ["unknown"]


def partial(circuit, observation, cut):
    """Keep the clipped solution and end_s intact. Only change what the chip could observe."""
    waves = observation.view.waves
    if cut == "different-grid":
        # Both axes span the full interval and satisfy the step cap, but the view lost an interior sample.
        return replace(observation, times=[0.0, waves.times[1] / 2, *waves.times[1:]])
    through_horizon = bisect_right(waves.times, observation.end_s)

    def kept(values):
        if cut == "gap":
            return [values[0], *values[2:]]  # Both axes agree but the first interval is twice the ceiling.
        section = {"start": slice(1, None), "prefix": slice(2), "extension": slice(through_horizon),
                   "view-only": slice(through_horizon)}[cut]
        return values[section]

    shorter = replace(waves, times=kept(waves.times), supply=kept(waves.supply), pins={34: kept(waves.pins[34])})
    view = circuit._boundary.observe(shorter)
    times = observation.times if cut == "view-only" else shorter.times
    return replace(observation, view=view, events=view.events, times=times)


def coverage(target, cut=None):
    horizon = 500 * US
    settings = coupling(shortest_pulse_s=10 * US, budget={"solvers": 1, "chips": 1})
    nominal, refined = iter(("nominal", "repeat")), iter(("fixed", "finer"))
    hidden = target == "both-finer"
    affected = []

    def circuit_for(variant):
        if variant.moves:
            role = "moved"
        elif variant.settled:
            role = "alternative"
        else:
            role = next(refined if variant.refined else nominal, "other")

        class Circuit(ExactCircuit):
            previous = None

            def solve(self, run, inputs):
                observed = super().solve(run, inputs)
                phase = "fresh" if role == "nominal" and inputs == self.previous else role
                self.previous = inputs
                if cut and (phase == target or (hidden and variant.refined)):
                    affected.append(phase)
                    return cut(observed) if callable(cut) else partial(self, observed, cut)
                return observed

        line = ramp(90 * US, 110 * US)
        if hidden:
            line = edge(100 * US) if variant.refined else LOW
        return Circuit(settings, horizon, lambda _: {"supply": STEADY, 34: line}, variant,
                       checks=stays_low if hidden else by(200, gpio=18))

    setup = Setup(settings, ScriptedGuest(settings, answer_after(10, gpio=18)), circuit_for)
    corner = couple_corners({"nominal": setup}, horizon)["corners"][0]
    assert not cut or affected, (target, cut)
    return corner


def test_two_finer_samples_can_hide_a_rise_and_its_response():
    """Without truncation the finer loop sees a 100 µs rise and drives GPIO18 at 110 µs."""
    full = coverage("both-finer")
    assert full["status"] == "inconclusive"
    assert full["checks"][0]["status"] == "unknown"
    assert any(not item["same_checks"] for item in full["variants"])
    without_credit(coverage("both-finer", "prefix"))


def test_complete_grids_can_confirm_the_deadline():
    full = coverage("nominal")
    assert (full["status"], full["checks"][0]["status"]) == ("closed", "pass")
    assert full["refinement"]["effective_ratio"] == 4


@pytest.mark.parametrize("phase", ["nominal", "fixed", "finer"])
@pytest.mark.parametrize("cut", ["start", "extension", "view-only", "different-grid"])
def test_refinement_needs_both_axes_from_zero_through_the_extension(phase, cut):
    """The displayed 500 µs solution cannot vouch for the observation required through 510 µs."""
    without_credit(coverage(phase, cut), phase)


@pytest.mark.parametrize("phase", ["repeat", "fresh", "alternative", "moved"])
def test_a_partial_verification_history_cannot_confirm_a_complete_one(phase):
    without_credit(coverage(phase, "extension"))


@pytest.mark.parametrize("phase", ["repeat", "fresh", "alternative", "moved"])
def test_matching_grids_cannot_hide_a_doubled_step(phase):
    without_credit(coverage(phase, "gap"))


def test_missing_ceiling_does_not_erase_a_measured_shift():
    settings, horizon = chip(4), 500 * US

    def circuit_for(variant):
        crossing = (100.090 if variant.refined else 100.000) * US
        circuit = ExactCircuit(settings, horizon, lambda _: {"supply": STEADY, 34: edge(crossing)},
                               variant, samples=500, checks=by(250, gpio=18))
        return SimpleNamespace(solve=circuit.solve, follow=circuit.follow) if variant.refined else circuit

    corner = verdict(settings, circuit_for, horizon)
    without_credit(corner)
    rise = next(row for row in corner["inputs"] if row["channel"] == "gpio34" and row["value"])
    assert rise["refined_shift_s"] == pytest.approx(90e-9, rel=1e-6, abs=0)
    assert corner["estimates"]["refined_shift_s"] == pytest.approx(90e-9, rel=1e-6, abs=0)
    assert corner["estimates"]["loop_shift_s"] == pytest.approx(90e-9, rel=1e-6, abs=0)
    assert corner["estimates"]["shortest_seen_s"] == pytest.approx(0.5 * US, rel=1e-6, abs=0)


def response_with_view(view_us):
    """The grid always lasts 510 µs, but the chip can stop listening before GPIO34 rises."""
    horizon = 500 * US
    settings = coupling(pins=[OUTPUT, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}],
                        shortest_pulse_s=10 * US, budget={"solvers": 1})

    def circuit_for(variant):
        circuit = ExactCircuit(settings, horizon, lambda _: {"supply": STEADY, 34: edge(100 * US)}, variant, checks=stays_low)
        circuit._boundary = ChipBoundary(settings, view_us * US, variant)
        return circuit

    setup = Setup(settings, ScriptedGuest(settings, answer_after(10, gpio=18)), circuit_for)
    return couple_corners({"nominal": setup}, horizon)["corners"][0]


def test_honest_view_sees_the_response_that_fails_the_low_check():
    corner = response_with_view(500)
    assert corner["coverage"]["earliest_end_s"] == pytest.approx(510 * US)
    assert [row["at_ns"] for row in corner["outputs"] if row["gpio"] == 18 and row["drive"] == "1"] == [110_000]
    assert (corner["status"], corner["checks"][0]["status"]) == ("closed", "fail")


def test_a_complete_grid_cannot_certify_a_view_that_stops_before_the_rise():
    without_credit(response_with_view(50), "nominal")


@pytest.mark.parametrize("phase", ["nominal", "fixed", "finer"])
@pytest.mark.parametrize(("field", "value"), [
    ("horizon_s", 50 * US), ("until_s", 504 * US),  # Correct values: 500 and 505 µs.
    ("horizon_s", None), ("until_s", None),
    ("end_s", 500 * US - 0.25e-9), ("end_s", float("nan")), ("end_s", None),
])
def test_each_cutoff_must_match_the_run_even_when_the_others_do(phase, field, value):
    def change_one(observation):
        if field == "end_s":
            return replace(observation, end_s=value)
        return replace(observation, view=replace(observation.view, **{field: value}))

    without_credit(coverage(phase, change_one), phase)


@pytest.mark.parametrize("phase", ["fixed", "finer"])
def test_a_solution_for_other_pad_drives_cannot_confirm_the_run(phase):
    def wrong_drives(observation):
        return replace(observation, pads=observation.pads[:-1])

    without_credit(coverage(phase, wrong_drives), phase)
