"""What a coupled result claims, and when it refuses to claim anything."""

import math
import shutil
from dataclasses import replace
from itertools import pairwise

import pytest
from coupling_fixtures import (
    DRIVE,
    EXACT_LEVELS,
    SUPPLY,
    WIDE_LEVELS,
    InvertingGuest,
    rc_design,
    schmitt_design,
)
from coupling_fixtures import coupling as declared

from tracecad.sim import service
from tracecad.sim.firmware import locate
from tracecad.sim.firmware.circuit import BenchCircuit
from tracecad.sim.firmware.corner import limits
from tracecad.sim.firmware.couple import couple
from tracecad.sim.firmware.coupling_contracts import Coupling
from tracecad.sim.firmware.history import Doubt, GuestRun, PadChange, shifts
from tracecad.sim.firmware.locate import SolverFailure
from tracecad.sim.firmware.loop import close
from tracecad.sim.service import _hash

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
HORIZON_S = 0.002


def coupling(**changes):
    """A chip whose input has no undefined levels, so that only what a test is about is uncertain."""
    pins = [{"gpio": 18, "pad": "30", "output": DRIVE}, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}]
    return declared(**{"pins": pins, **changes})


def design(chip=None, **bench):
    raw = rc_design(duration_s=HORIZON_S, step_s=4e-6, **bench)
    raw["simulation_spec"]["couplings"] = [chip or coupling()]
    return raw


def guest(**settings):
    return InvertingGuest(horizon_ns=round(HORIZON_S * 1e9), **settings)


class Slow(InvertingGuest):
    """Answers only the first input change, so every loop closes in a few rounds. Each one costs a run of ngspice."""

    answers = 1

    def run(self, inputs):
        run = super().run(inputs)
        return replace(run, pads=run.pads[:2 + self.answers])


def slow(**settings):
    return Slow(horizon_ns=round(HORIZON_S * 1e9), latency_ns=200_000, **settings)


def only(report):
    (corner,) = report["corners"]
    return corner


def test_closed_loop_reports_every_event_with_its_error_estimates():
    guest = slow()
    guest.answers = 2
    report = couple(design(), guest)
    corner = only(report)
    assert report["status"] == corner["status"] == "closed"
    assert report["qualifying"] is False
    assert not corner["reasons"]
    events = [event for event in corner["inputs"] if event["channel"] == "gpio34" and event["at_ns"]]
    assert len(events) == 3
    for event in events:
        assert event["before_s"] * 1e9 - 1 <= event["at_ns"] <= event["after_s"] * 1e9 + 1
        assert event["earliest_s"] <= event["at_ns"] / 1e9 <= event["latest_s"] + 1e-9
        assert abs(event["residual_s"]) <= 2e-9
        assert abs(event["refined_shift_s"]) <= 1e-6
        assert abs(event["loop_shift_s"]) <= 1e-6
    assert corner["estimates"]["residual_s"] <= 2e-9
    assert corner["estimates"]["tolerance_s"] == 1e-6
    assert [change["drive"] for change in corner["outputs"]] == ["Z", "1", "0", "1"]


@pytest.mark.parametrize("late_us, status", [(0.5, "fail"), (-20, "pass")])
def test_checks_end_with_the_run(late_us, status):
    """Found in review: the circuit is solved a little further than the bench declares, and a net that only rose there passed."""
    at_s = HORIZON_S + late_us * 1e-6
    raw = design(probes=[{"id": "late", "kind": "voltage", "net": "LATE"}], assertions=[
        {"id": "reaches", "requirement": "r", "probe": "late", "metric": "max", "minimum": 2.0},
        {"id": "ends", "requirement": "r", "probe": "late", "metric": "last", "minimum": 2.0}])
    spec = raw["simulation_spec"]
    spec["requirements"] = {"r": "test"}
    raw["components"].append({"ref": "R9", "value": "1k", "pins": {"1": "LATE", "2": "GND"}})
    spec["bindings"]["R9"] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
    # The solver has no reason of its own to stop at the end of the run: this edge begins before it and ends after it.
    spec["testbenches"][0]["sources"].append({"id": "late", "net": "LATE", "kind": "pwl", "value": 0, "points": [
        [0, 0], [at_s - 1e-7, 0], [at_s, 3.3], [HORIZON_S + 1e-3, 3.3]]})
    corner = only(couple(raw, slow()))
    assert [check["status"] for check in corner["checks"]] == [status] * 2, corner["checks"]


def test_repeats_must_give_the_same_histories():
    corner = only(couple(design(), slow()))
    assert corner["repeats"] == 2
    assert len(corner["events_sha256"]) == 64

    class Moody(Slow):
        loops = 0

        def run(self, inputs):
            if len(self.histories) and len(inputs) < len(self.histories[-1]):
                self.loops += 1
            run = super().run(inputs)
            shift = 200 if self.loops else 0
            return replace(run, pads=(run.pads[0], *(replace(pad, at_ns=pad.at_ns + shift) for pad in run.pads[1:])))

    corner = only(couple(design(), Moody(horizon_ns=2_000_000, latency_ns=200_000)))
    assert corner["status"] == "failed"
    assert "repeat" in corner["reasons"][0]["text"]


def test_checks_come_from_the_final_solution():
    probe = {"id": "sense", "kind": "voltage", "net": "SENSE"}
    bench = {"probes": [probe], "assertions": [
        {"id": "reaches", "requirement": "r", "probe": "sense", "metric": "max", "minimum": 1.9},
        {"id": "stays", "requirement": "assumed", "probe": "sense", "metric": "max", "maximum": 1.0}]}
    raw = design(**bench)
    raw["simulation_spec"]["requirements"] = {"r": "ordinary requirement", "assumed": "assumed requirement"}
    raw["simulation_spec"]["assumed_requirements"] = ["assumed"]
    corner = only(couple(raw, slow()))
    assert [check["status"] for check in corner["checks"]] == ["pass", "fail"]
    assert [(check["requirement_text"], check["assumed"]) for check in corner["checks"]] == [
        ("ordinary requirement", False), ("assumed requirement", True)]


def wide(**changes):
    pins = [{"gpio": 18, "pad": "30", "output": DRIVE}, {"gpio": 34, "pad": "9", "input": WIDE_LEVELS}]
    return coupling(**{"budget": {"rounds": 12}, "pins": pins, **changes})


def sensing(chip, **check):
    """A design with one check on the voltage of the capacitor."""
    raw = design(chip, probes=[{"id": "sense", "kind": "voltage", "net": "SENSE"}],
                 assertions=[{"id": "sense", "requirement": "r", "probe": "sense", **check}])
    raw["simulation_spec"]["requirements"] = {"r": "test"}
    return raw


@pytest.mark.parametrize("pulled_us, status", [(200, "inconclusive"), (198, "closed")])
def test_pull_that_switches_on_moves_with_the_error_like_any_drive(pulled_us, status):
    """Found in review: the pad only pulls its net up, through 45 kOhm against 10 kOhm. At 200.5 us it has to be high."""
    class Pulling(Slow):
        def run(self, inputs):
            return GuestRun((PadChange(0, 18, "Z", "N"), PadChange(pulled_us * 1000, 18, "Z", "U")))

    chip = coupling(pins=[{"gpio": 18, "pad": "30", "output": DRIVE, "pull_ohm": 45e3}])
    raw = design(chip, probes=[{"id": "out", "kind": "voltage", "net": "OUT"}],
                 assertions=[{"id": "up", "requirement": "r", "probe": "out", "metric": "at", "at": 200.5e-6, "minimum": 0.2}])
    raw["simulation_spec"]["testbenches"][0] |= {"duration_s": 5e-4, "step_s": 1e-6}
    raw["components"].append({"ref": "R9", "value": "10k", "pins": {"1": "OUT", "2": "GND"}})
    raw["simulation_spec"]["bindings"]["R9"] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
    raw["simulation_spec"]["requirements"] = {"r": "test"}
    corner = only(couple(raw, Pulling(horizon_ns=500_000)))
    assert corner["status"] == status, corner["reasons"]


def test_digests_belong_to_the_waveform_that_is_judged():
    """Found in review: the solver looks a little past the end, and the digest was that of the longer run."""
    raw = design(coupling())
    circuit = BenchCircuit(raw, raw["simulation_spec"]["couplings"][0], "nominal")
    observation = circuit.solve(Slow(horizon_ns=2_000_000).idle, ())
    assert observation.times[-1] > observation.solution.wave["x"][-1] == circuit.horizon_s
    assert observation.solution.waveform_sha256 == _hash(observation.solution.wave)


def test_coupled_solve_computes_no_waveform_digest_until_read(monkeypatch):
    hashed = []

    def record_hash(data):
        hashed.append(data)
        return _hash(data)

    monkeypatch.setattr(service, "_hash", record_hash)
    monkeypatch.setattr(service, "waveform_digest", record_hash)
    raw = design(coupling())
    circuit = BenchCircuit(raw, raw["simulation_spec"]["couplings"][0], "nominal")
    observation = circuit.solve(Slow(horizon_ns=2_000_000).idle, ())
    assert not hashed
    assert observation.times[-1] > observation.solution.wave["x"][-1] == circuit.horizon_s
    assert observation.solution.waveform_sha256 == _hash(observation.solution.wave)
    assert hashed == [observation.solution.wave]


def test_switching_point_that_changes_the_conclusion_makes_the_result_inconclusive():
    """The firmware turns the ramp around 0.6 ms after its input rose: at 78 % of the supply, or at 86 % if it rises late."""
    corner = only(couple(sensing(wide(), metric="max", minimum=0.82 * 3.3), Slow(horizon_ns=2_000_000, latency_ns=600_000)))
    assert corner["status"] == "inconclusive"
    assert [variant["same_checks"] for variant in corner["variants"] if "rising late" in variant["name"]] == [False, False]
    assert any("rising late leads to another conclusion" in reason["text"] for reason in corner["reasons"])


def test_oscillator_that_lives_from_the_levels_of_the_chip_has_no_verdict():
    """The input turns its own net around where it switches. Nobody can say where that is, or how often noise repeats it."""
    corner = only(couple(design(wide()), guest()))
    assert corner["status"] == "inconclusive"
    assert "gpio34 turns around between its guaranteed levels" in corner["reasons"][0]["text"]


def test_switching_point_that_keeps_the_conclusion_is_reported_with_its_shift():
    class Charge(InvertingGuest):
        def run(self, inputs):
            run = super().run(inputs)
            return replace(run, pads=run.pads[:2])

    corner = only(couple(design(wide()), Charge(horizon_ns=2_000_000)))
    assert corner["status"] == "closed", corner["reasons"]
    early, late = (next(v for v in corner["variants"] if v["name"] == f"gpio34 rising {how}") for how in ("early", "late"))
    # The capacitor charges through 10 kOhm + 30 Ohm: 0.25, 0.6 and 0.75 of the supply are known times.
    tau = 10_030 * 1e-7
    assert early["largest_shift_s"] == pytest.approx(tau * math.log(0.75 / 0.4), rel=1e-3)
    assert late["largest_shift_s"] == pytest.approx(tau * math.log(0.4 / 0.25), rel=1e-3)
    rise = next(event for event in corner["inputs"] if event["channel"] == "gpio34" and event["at_ns"])
    assert rise["earliest_s"] == pytest.approx(1e-5 + tau * math.log(1 / 0.75), rel=1e-3)
    assert rise["latest_s"] == pytest.approx(1e-5 + tau * math.log(1 / 0.25), rel=1e-3)


def test_band_that_the_budget_leaves_untried_is_a_reason():
    """Found in review: a result with only the declared switching points rested on a band that nobody tried."""
    corner = only(couple(design(wide(budget={"rounds": 12, "variants": 0})), Slow(horizon_ns=2_000_000, latency_ns=600_000)))
    assert corner["status"] == "inconclusive"
    assert corner["reasons"][0]["text"] == ("the level at which gpio34 falls and the level at which gpio34 rises can be settled in 4 ways, "
                                            "but only 0 of the 0 variants in the budget are left")


def test_unmodelled_execution_is_inconclusive_from_that_time():
    class Unmodelled(Slow):
        def run(self, inputs):
            return replace(super().run(inputs), doubts=(Doubt(1e-3, "unmodelled write rtc_cntl d4"),))

    raw = design(probes=[{"id": "sense", "kind": "voltage", "net": "SENSE"}], assertions=[
        {"id": "reaches", "requirement": "r", "probe": "sense", "metric": "max", "minimum": 1.6}])
    raw["simulation_spec"]["requirements"] = {"r": "test"}
    corner = only(couple(raw, Unmodelled(horizon_ns=2_000_000)))
    assert corner["status"] == "inconclusive"
    assert corner["inconclusive_from_s"] == 1e-3
    assert corner["checks"][0]["status"] == "unknown"


def test_pull_that_the_circuit_does_not_have_makes_the_result_inconclusive():
    class Pulled(Slow):
        def run(self, inputs):
            run = super().run(inputs)
            return replace(run, pads=(*run.pads, PadChange(1_500_000, 34, "Z", "U")))

    corner = only(couple(design(), Pulled(horizon_ns=2_000_000)))
    assert corner["status"] == "inconclusive"
    assert corner["reasons"] == [{"time_s": 1.5e-3, "text": "GPIO34 has an internal pull, but its declaration gives no pull_ohm"}]


def unknown_guest(length_ns):
    class Unknown(Slow):
        def run(self, inputs):
            run = super().run(inputs)
            pads = list(run.pads)
            pads.insert(1, PadChange(pads[1].at_ns - length_ns, 18, "X", "N"))
            return GuestRun(pads=tuple(pads))

    return Unknown(horizon_ns=2_000_000, latency_ns=200_000)


def test_unknown_drive_is_inconclusive_unless_declared_and_verified():
    corner = only(couple(design(), unknown_guest(500)))
    assert corner["status"] == "inconclusive"
    assert "GPIO18" in corner["reasons"][0]["text"]
    allowed = {"gpio": 18, "pad": "30", "output": DRIVE, "unknown": {"longest_s": 1e-6, "reason": "configuration order"}}
    chip = coupling(pins=[allowed, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}])
    corner = only(couple(design(chip), unknown_guest(500)))
    assert corner["status"] == "closed"
    assert [(item["gpio"], round(item["end_s"] - item["start_s"], 9), item["verified"])
            for item in corner["unknown_states"]] == [(18, 5e-7, True)]
    assert {"gpio18 unknown as low", "gpio18 unknown as high"} <= {variant["name"] for variant in corner["variants"]}


def test_unknown_drive_longer_than_declared_is_not_accepted():
    allowed = {"gpio": 18, "pad": "30", "output": DRIVE, "unknown": {"longest_s": 1e-6, "reason": "configuration order"}}
    chip = coupling(pins=[allowed, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}])
    corner = only(couple(design(chip), unknown_guest(5000)))
    assert corner["status"] == "inconclusive"
    assert "longer than the declaration accepts" in corner["reasons"][0]["text"]
    assert corner["unknown_states"][0]["verified"] is False


@pytest.mark.parametrize("length_ns, words", [(900, None), (9000, "changes what the chip sees at its inputs")])
def test_unknown_drive_must_not_reach_the_chip(length_ns, words):
    """The pad charges the capacitor before the 1 ms ramp, so the input rises as much earlier. The tolerance is 1 us."""
    allowed = {"gpio": 18, "pad": "30", "output": DRIVE, "unknown": {"longest_s": 1e-5, "reason": "configuration order"}}
    chip = coupling(pins=[allowed, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}])
    corner = only(couple(sensing(chip, metric="at", at=4e-5, maximum=0.2), unknown_guest(length_ns)))
    assert corner["status"] == ("inconclusive" if words else "closed"), corner["reasons"]
    assert corner["unknown_states"][0]["verified"] is (words is None)
    assert [reason["text"] for reason in corner["reasons"]] == [f"the loop with gpio18 unknown as high {words}"] * bool(words)
    if words is None:
        shift = max(variant["largest_shift_s"] for variant in corner["variants"] if "unknown" in variant["name"])
        assert shift == pytest.approx(length_ns / 1e9, rel=0.05)


def test_unknown_drive_must_not_reach_a_check():
    """The pad is low all the time, but for 900 ns nobody knows it. As high it charges the capacitor by only 3 mV."""
    class Glitch(Slow):
        def run(self, inputs):
            return GuestRun(tuple(PadChange(at_ns, 18, drive, "N") for at_ns, drive in ((0, "Z"), (10_000, "0"), (1_000_000, "X"), (1_000_900, "0"))))

    allowed = {"gpio": 18, "pad": "30", "output": DRIVE, "unknown": {"longest_s": 1e-6, "reason": "configuration order"}}
    raw = design(coupling(pins=[allowed, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}]), probes=[{"id": "out", "kind": "voltage", "net": "OUT"}],
                 assertions=[{"id": "quiet", "requirement": "r", "probe": "out", "metric": "max", "maximum": 1.0}])
    raw["simulation_spec"]["requirements"] = {"r": "test"}
    corner = only(couple(raw, Glitch(horizon_ns=2_000_000)))
    assert corner["status"] == "inconclusive"
    assert [reason["text"] for reason in corner["reasons"]] == ["the loop with gpio18 unknown as high leads to another conclusion"]
    assert corner["unknown_states"][0]["verified"] is False


@pytest.mark.parametrize("highest_v, status", [(2.0, "closed"), (0.5, "inconclusive")])
def test_unknown_pull_needs_no_time_limit_but_must_not_change_the_conclusion(highest_v, status):
    """45 kOhm charge the capacitor to about 1 V within the run, so whether they are there decides only one check."""
    class Floating(Slow):
        def run(self, inputs):
            return GuestRun(pads=(PadChange(0, 18, "Z", "N"), PadChange(10_000, 18, "Z", "X")))

    chip = coupling(pins=[{"gpio": 18, "pad": "30", "output": DRIVE, "pull_ohm": 45e3}, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}])
    raw = design(chip, probes=[{"id": "sense", "kind": "voltage", "net": "SENSE"}], assertions=[
        {"id": "low", "requirement": "r", "probe": "sense", "metric": "max", "maximum": highest_v}])
    raw["simulation_spec"]["requirements"] = {"r": "test"}
    corner = only(couple(raw, Floating(horizon_ns=2_000_000)))
    assert corner["status"] == status, corner["reasons"]
    (pull,) = corner["unknown_states"]
    assert (pull["what"], pull["start_s"], pull["end_s"], pull["verified"]) == ("pull", 1e-5, HORIZON_S, status == "closed")


def test_state_that_is_unknown_for_too_long_does_not_blame_the_others():
    """A short unknown time that is accepted and harmless is not a reason, although another one is far too long."""
    class Unknown(Slow):
        def run(self, inputs):
            pads = super().run(inputs).pads
            return GuestRun(pads=(pads[0], replace(pads[1], at_ns=pads[1].at_ns - 500, drive="X"), pads[1],
                                  PadChange(1_900_000, 18, "X", "N")))

    allowed = {"gpio": 18, "pad": "30", "output": DRIVE, "unknown": {"longest_s": 1e-6, "reason": "configuration order"}}
    chip = coupling(pins=[allowed, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}])
    corner = only(couple(design(chip), Unknown(horizon_ns=2_000_000)))
    # Nothing is tried once the nominal loop itself is in doubt, so nothing is verified either.
    assert [(round(item["start_s"], 7), item["verified"]) for item in corner["unknown_states"]] == [(9.5e-6, False), (1.9e-3, False)]
    (reason,) = corner["reasons"]
    assert reason["time_s"] == 1.9e-3
    assert "longer than the declaration accepts" in reason["text"]


@pytest.mark.parametrize("failing, words", [
    ("refined", "a finer solver with the same outputs failed: too slow"),
    ("gpio34 rising early", "the loop with gpio34 rising early"), ("gpio34 rising late", "the loop with gpio34 rising late")])
def test_verification_that_cannot_finish_keeps_the_loop_but_not_its_verdict(monkeypatch, failing, words):
    solve = BenchCircuit._observe

    def observe(circuit, bench):
        if circuit._variant.name == failing:
            raise SolverFailure("too slow")
        return solve(circuit, bench)

    class Once(Slow):
        def run(self, inputs):
            return replace(super().run(inputs), pads=super().run(inputs).pads[:2])

    monkeypatch.setattr(BenchCircuit, "_observe", observe)
    corner = only(couple(design(wide()), Once(horizon_ns=2_000_000)))
    assert corner["status"] == "inconclusive"
    assert any(words in reason["text"] and "too slow" in reason["text"] for reason in corner["reasons"])
    assert [change["drive"] for change in corner["outputs"]] == ["Z", "1"]
    assert {variant["name"] for variant in corner["variants"] if not variant["finished"]} == {failing}


class Nervous(Slow):
    """Like the boot of a real chip: its answer comes 5 µs later when its first input moves by a nanosecond."""

    usual_start_ns = None

    def run(self, inputs):
        run = super().run(inputs)
        start_ns = next((event.at_ns for event in inputs if event.channel == "gpio34" and event.at_ns), None)
        self.usual_start_ns = self.usual_start_ns or start_ns
        if start_ns in (None, self.usual_start_ns):
            return run
        return replace(run, pads=(*run.pads[:2], *(replace(pad, at_ns=pad.at_ns + 5_000) for pad in run.pads[2:])))


def test_sensitivity_of_the_firmware_is_reported_and_judged_by_the_conclusion():
    """A finer solver moves no event by more than the tolerance, but the firmware answers one of them much later."""
    def corner_with(assertions):
        raw = design(probes=[{"id": "drive", "kind": "voltage", "net": "OUT"}], assertions=assertions)
        raw["simulation_spec"]["requirements"] = {"r": "test"}
        raw["simulation_spec"]["testbenches"][0]["step_s"] = 6e-5
        return only(couple(raw, Nervous(horizon_ns=2_000_000, latency_ns=200_000)))

    corner = corner_with([])
    assert corner["status"] == "closed", corner["reasons"]
    assert corner["estimates"]["refined_shift_s"] < 1e-6
    assert 4.9e-6 < corner["estimates"]["loop_shift_s"] < 2e-5
    assert corner["estimates"]["known_to_s"] > 6e-6
    # The pad falls with the first answer. At this time it has fallen, but not yet in the finer loop.
    looks_s = corner["outputs"][2]["at_ns"] / 1e9 + 2.5e-6
    corner = corner_with([{"id": "off", "requirement": "r", "probe": "drive", "metric": "at", "at": looks_s, "maximum": 1.0}])
    assert corner["status"] == "inconclusive"
    assert "finer solver in its own closed loop leads to another conclusion" in corner["reasons"][0]["text"]


@pytest.mark.parametrize("latency_ns, status", [(440, "inconclusive"), (100_000, "closed")])
def test_answer_that_ends_its_own_cause_needs_more_time_than_the_errors(latency_ns, status):
    """An oscillator: the firmware turns the capacitor around as soon as the comparator flips. If this output moves by the tolerance
    of 5 us against the others, it comes before the comparator, which then never flips. A firmware that debounces its input
    leaves enough time."""
    read = {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}
    raw = schmitt_design(1e-4, duration_s=0.025)
    raw["simulation_spec"]["testbenches"][0]["initial_v"] = {"CAP": 0.0, "PLUS": 0.0}
    raw["simulation_spec"]["couplings"] = [coupling(tolerance_s=5e-6, pins=[{"gpio": 18, "pad": "30", "output": DRIVE}, read], budget={"solvers": 2})]
    corner = only(couple(raw, InvertingGuest(horizon_ns=26_000_000, latency_ns=latency_ns, boot_ns=1_000_000)))
    assert corner["status"] == status, corner["reasons"]
    if status == "inconclusive":
        assert "gpio34 may see other edges, because times can be 5" in corner["reasons"][0]["text"]
        assert "An output changes only 0.44 µs after such an edge, so it can come before what it answers" in corner["reasons"][0]["text"]


def test_exhausted_budget_is_unfinished_and_carries_no_checks():
    raw = design(coupling(budget={"rounds": 2}))
    corner = only(couple(raw, guest()))
    assert corner["status"] == "unfinished"
    assert corner["checks"] == []
    assert 0 < corner["agreed_until_s"] < HORIZON_S


def true_crossings(outputs):
    """Closed form: when the RC capacitor crosses the input levels for the drives the loop itself reports."""
    drives = [(row["at_ns"] / 1e9, row["drive"]) for row in outputs if row["gpio"] == 18 and row["drive"] in "01"]
    volts, found = 0.0, []
    for (start, drive), (end, _) in pairwise([*drives, (HORIZON_S, "")]):
        rising = drive == "1"
        final, tau = 3.3 * rising, (10e3 + DRIVE["high_ohm" if rising else "low_ohm"]) * 100e-9
        ratio = (final - volts) / (final - 3.3 / 2)
        crossing = start + tau * math.log(ratio) if ratio > 1 else math.inf
        found += [crossing] * (crossing < end)
        volts = final + (volts - final) * math.exp((start - end) / tau)
    return found


@pytest.mark.parametrize("step_s, tolerance_s, closes", [
    (4e-6, 1e-7, True), (4e-6, 1e-8, None), (4e-5, 1e-7, True), (4e-5, 1e-8, False), (1e-4, 5e-7, True), (1e-4, 1e-7, False),
    (4e-4, 1e-6, False), (8e-4, 1e-6, None), (8e-4, 5e-7, False)])
def test_closed_loop_is_as_exact_as_its_tolerance(step_s, tolerance_s, closes):
    """Nothing passes whose events are not where the closed form has them. The true error is up to 0.9 of the tolerance in the
    loops that close, and from 1.5 times the tolerance in the others. Two of them close with ngspice 47 but not with 45, which
    rejects other steps."""
    raw = design(coupling(tolerance_s=tolerance_s))
    raw["simulation_spec"]["testbenches"][0]["step_s"] = step_s
    corner = only(couple(raw, slow()))
    assert closes in (None, corner["status"] == "closed"), corner["reasons"]
    if corner["status"] != "closed":
        assert any("solver" in reason["text"] for reason in corner["reasons"])
        return
    events = [row["at_ns"] / 1e9 for row in corner["inputs"] if row["channel"] == "gpio34" and row["at_ns"]]
    # The finer solver keeps up to a quarter of the error, so it shows at least three quarters of it.
    assert events == pytest.approx(true_crossings(corner["outputs"]), abs=4 / 3 * tolerance_s + 2e-9)


def comparator_loop(tolerance_s, duration_s):
    raw = schmitt_design(5e-5, duration_s=duration_s)
    raw["simulation_spec"]["couplings"] = [coupling(tolerance_s=tolerance_s)]
    return only(couple(raw, InvertingGuest(boot_ns=10_000_000, latency_ns=500, horizon_ns=round(duration_s * 1e9))))


def test_loop_that_starts_with_slightly_wrong_times_ends_with_its_own():
    """The guest was told times that are off by a third of the tolerance. A coarse look at the circuit would then reach the
    chip's answer before the comparator flips, and lose every later edge."""
    raw = schmitt_design(5e-5, duration_s=0.05)
    chip = Coupling.model_validate(coupling(tolerance_s=2e-6)).model_dump(exclude_none=True)
    guest = InvertingGuest(boot_ns=10_000_000, latency_ns=500, horizon_ns=50_000_000)
    first = BenchCircuit(raw, chip, "nominal")
    closed = close(guest, first, limits(chip, 0.05))
    late = tuple(replace(event, at_ns=event.at_ns + 700 * (event.at_ns > 0)) for event in closed.inputs)
    again = BenchCircuit(raw, chip, "nominal")
    again.follow(first)
    found = close(guest, again, limits(chip, 0.05), replace(closed, inputs=late, run=guest.run(late)))
    assert found.unfinished is None
    assert len(found.inputs) == len(closed.inputs) >= 6
    assert sum(map(abs, shifts(found.inputs, found.observation.events))) <= 200
    assert max(map(abs, shifts(closed.inputs, found.inputs))) < 300


def test_tolerance_below_what_the_solver_can_place_is_a_reason():
    corner = comparator_loop(1e-8, duration_s=0.03)
    assert corner["status"] == "inconclusive"
    assert corner["estimates"]["switching_s"] == 5e-5 / 4096
    assert any("places an abrupt event" in reason["text"] and reason["time_s"] == 0 for reason in corner["reasons"])


def test_more_abrupt_events_than_the_solver_can_place_end_the_loop_at_the_first_of_them(monkeypatch):
    monkeypatch.setattr(locate, "MOST_STOPS", 120)
    corner = comparator_loop(2e-6, duration_s=0.05)
    assert corner["status"] == "unfinished"
    assert 0.01 < corner["agreed_until_s"] < 0.05
    assert "places abrupt events only within 50 µs" in corner["reasons"][0]["text"]


def test_circuit_as_fast_as_the_edges_of_its_pads_still_gets_a_verdict():
    """1 us of time constant and a tolerance of 1 ns: solver stops would have to be closer than a pad's own edge."""
    raw = rc_design("1k", "1nF", duration_s=1.2e-6, step_s=4e-9)
    raw["simulation_spec"]["couplings"] = [coupling(tolerance_s=1.3e-9)]
    corner = only(couple(raw, InvertingGuest(boot_ns=100, latency_ns=20, horizon_ns=1200)))
    assert corner["status"] in ("closed", "inconclusive"), corner["reasons"]
    assert any(event["channel"] == "gpio34" and event["value"] for event in corner["inputs"])


def test_corners_are_independent_loops():
    raw = design(corners=[{"id": "nominal"}, {"id": "slow", "parameters": {"C1": {"value": 2e-7}}}])
    report = couple(raw, slow())
    first = {corner["corner"]: next(e["at_ns"] for e in corner["inputs"] if e["channel"] == "gpio34" and e["at_ns"])
             for corner in report["corners"]}
    assert first["slow"] - 10_000 == pytest.approx(2 * (first["nominal"] - 10_000), rel=1e-3)
    assert [corner["corner"] for corner in couple(raw, slow(), corners=["slow"])["corners"]] == ["slow"]
    with pytest.raises(ValueError, match="corner"):
        couple(raw, slow(), corners=["missing"])


def test_execution_outside_the_operating_range_is_listed_and_a_reason():
    raw = design(coupling(supply={**SUPPLY, "operating_v": [3.0, 3.2]}))
    corner = only(couple(raw, slow()))
    (excursion,) = corner["outside_range"]
    assert excursion["extreme_v"] == pytest.approx(3.3)
    assert corner["reasons"] == [{"time_s": 0.0, "text": "the chip runs outside its operating range of 3 to 3.2 V"}]


@pytest.mark.parametrize("step_s, status", [(4e-6, "closed"), (2e-5, "inconclusive")])
def test_solver_has_to_step_twice_in_the_shortest_pulse_that_matters(step_s, status):
    raw = design(coupling(shortest_pulse_s=5e-6))
    raw["simulation_spec"]["testbenches"][0]["step_s"] = step_s
    corner = only(couple(raw, slow()))
    assert corner["status"] == status, corner["reasons"]
    assert corner["estimates"]["shortest_seen_s"] == pytest.approx(step_s / 2, rel=0.01)


@pytest.mark.parametrize("change, message", [
    (lambda raw: raw["simulation_spec"].pop("couplings"), "NO_COUPLING"),
    (lambda raw: raw["simulation_spec"]["couplings"][0].update(bench="missing"), "UNKNOWN_BENCH"),
    (lambda raw: raw["simulation_spec"]["couplings"][0].update(ref="U9"), "UNKNOWN_CHIP"),
    (lambda raw: raw["components"][0]["pins"].update({"9": ""}), "UNCONNECTED"),
    (lambda raw: raw["simulation_spec"]["testbenches"][0].update(analysis="op"), "UNKNOWN_BENCH"),
])
def test_unsupported_declarations_are_refused(change, message):
    raw = design()
    change(raw)
    with pytest.raises(ValueError, match=message):
        couple(raw, slow())
