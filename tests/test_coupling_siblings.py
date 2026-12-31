"""Concurrent sibling closure and windowed margin pipeline invariants on exact circuits."""

import json
import threading
from collections import Counter
from dataclasses import replace

import pytest
from coupling_fixtures import DRIVE, EXACT_LEVELS, ExactCircuit, ScriptedGuest, coupling

from tracecad.sim.firmware.corner import Loops, Setup
from tracecad.sim.firmware.couple import couple_corners
from tracecad.sim.firmware.history import PadChange
from tracecad.sim.firmware.locate import SolverFailure
from tracecad.sim.firmware.loop import GuestFailure

US = 1e-6
HORIZON_S = 500 * US
# Busy CI runners can pause a thread for seconds; only a deadlock takes this long.
WAIT_TIMEOUT_S = 30.0
STEADY = [(0.0, 3.3), (1.0, 3.3)]
LOW = [(0.0, 0.0), (1.0, 0.0)]
BAND = {
    "low": {"supply_fraction": 0.25},
    "high": {"supply_fraction": 0.75},
    "rising": {"supply_fraction": 0.5},
    "falling": {"supply_fraction": 0.5},
}
OUTPUT_18 = {"gpio": 18, "pad": "30", "output": DRIVE}
OUTPUT_19 = {"gpio": 19, "pad": "31", "output": DRIVE}


def _edge(at_s: float, before: float = 0.0, after: float = 3.3, width_s: float = 2e-10) -> list[tuple[float, float]]:
    return [(0.0, before), (at_s - 0.6 * width_s, before), (at_s + 0.4 * width_s, after), (1.0, after)]


def _ramp(start_s: float, end_s: float) -> list[tuple[float, float]]:
    return [(0.0, 0.0), (start_s, 0.0), (end_s, 3.3), (1.0, 3.3)]


def _rises(inputs) -> dict[str, int]:
    return {event.channel: event.at_ns for event in inputs if event.value and event.channel.startswith("gpio")}


def _driven_us(drives: dict[int, list[tuple[float, str]]], gpio: int) -> list[float]:
    return [time / US for time, level in drives[gpio] if level == "1"]


def _always(_drives) -> list[dict]:
    return [{"id": "always", "status": "pass"}]


def _by(deadline_us: float, gpio: int = 18):
    return lambda drives: [{"id": "deadline", "status": "pass" if any(t < deadline_us for t in _driven_us(drives, gpio)) else "fail"}]


def _serialized(report: dict) -> str:
    return json.dumps(report, sort_keys=True)


def test_concurrent_sibling_closure_overlaps_guest_runs_on_worker_threads():
    """Sibling loops run their guest evaluations concurrently on worker threads and produce identical reports at 1, 2 and 4 solvers."""
    caller_thread = threading.current_thread()

    def run_for(solvers: int, *, use_barrier: bool) -> tuple[dict, set[str], set[threading.Thread]]:
        barrier = threading.Barrier(2, timeout=WAIT_TIMEOUT_S)
        seen_sides: set[str] = set()
        seen_lock = threading.Lock()
        guest_threads: set[threading.Thread] = set()

        def answer(inputs):
            rise_ns = _rises(inputs).get("gpio34")
            if use_barrier and rise_ns in {115_000, 145_000}:
                side = "early" if rise_ns < 130_000 else "late"
                with seen_lock:
                    first_call = side not in seen_sides
                    seen_sides.add(side)
                if first_call:
                    guest_threads.add(threading.current_thread())
                    barrier.wait()
            return [PadChange(rise_ns + 60_000, 18, "1", "N")] if rise_ns else []

        device = coupling(
            pins=[OUTPUT_18, {"gpio": 34, "pad": "9", "input": BAND}],
            shortest_pulse_s=3 * US,
            budget={"solvers": solvers, "chips": 0},
        )
        setup = Setup(
            device,
            ScriptedGuest(device, answer),
            lambda variant: ExactCircuit(
                device, HORIZON_S, lambda _: {"supply": STEADY, 34: _ramp(100 * US, 160 * US)}, variant, checks=_by(260)
            ),
        )
        return couple_corners({"nominal": setup}, HORIZON_S), seen_sides, guest_threads

    serial, _, _ = run_for(1, use_barrier=False)
    reports = {1: serial}
    for solvers in (2, 4):
        report, seen_sides, guest_threads = run_for(solvers, use_barrier=True)
        try:
            assert seen_sides == {"early", "late"}
            assert caller_thread not in guest_threads and len(guest_threads) == 2
            assert all(not thread.is_alive() for thread in guest_threads)
            reports[solvers] = report
        finally:
            for thread in guest_threads:
                thread.join(timeout=WAIT_TIMEOUT_S)
    assert serial["status"] == "closed"
    assert _serialized(reports[1]) == _serialized(reports[2]) == _serialized(reports[4])


def test_margin_pipeline_overlaps_corrected_and_at_once_phases():
    """The 1-move _corrected solve and the first _judge_at_once solve overlap without a phase barrier."""
    barrier = threading.Barrier(2, timeout=WAIT_TIMEOUT_S)
    count_lock = threading.Lock()
    moved_seen = 0
    crossed = 0

    def answer(inputs):
        rise_ns = _rises(inputs).get("gpio34")
        return [PadChange(rise_ns + 100_000, 18, "1", "N")] if rise_ns else []

    def run_for(solvers: int, *, use_barrier: bool) -> dict:
        device = coupling(
            pins=[OUTPUT_18, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}],
            shortest_pulse_s=3 * US,
            budget={"solvers": solvers, "chips": 0},
        )

        def circuit_for(variant):
            class PhaseOverlapCircuit(ExactCircuit):
                def solve(self, run, inputs):
                    nonlocal moved_seen, crossed
                    if use_barrier and variant.moves:
                        with count_lock:
                            moved_seen += 1
                            order = moved_seen
                        if order in (1, 2):
                            barrier.wait()
                            with count_lock:
                                crossed += 1
                    return super().solve(run, inputs)

            edge_s = (100.3 if variant.refined else 100.0) * US
            return PhaseOverlapCircuit(
                device, HORIZON_S, lambda _: {"supply": STEADY, 34: _edge(edge_s)}, variant, checks=_by(250)
            )

        setup = Setup(device, ScriptedGuest(device, answer), circuit_for)
        return couple_corners({"nominal": setup}, HORIZON_S)

    concurrent = run_for(2, use_barrier=True)
    serial = run_for(1, use_barrier=False)
    assert crossed == 2
    assert concurrent["status"] == "closed"
    assert _serialized(concurrent) == _serialized(serial)


def test_margin_pipeline_overlaps_across_loops_in_one_judge_batch():
    """Loop 0's last _judge_one_by_one solve and Loop 1's first margin solve execute concurrently."""
    barrier = threading.Barrier(2, timeout=WAIT_TIMEOUT_S)
    lock = threading.Lock()
    crossed: list[tuple[str, int]] = []

    def answer(inputs):
        rise_ns = _rises(inputs).get("gpio34")
        if not rise_ns:
            return []
        return [
            PadChange(rise_ns + 60_000, 18, "1", "N"),
            PadChange(rise_ns + 160_000, 19, "1", "N"),
        ]

    def make_report(solvers: int, *, early_last: int | None = None) -> tuple[dict, Counter]:
        counts: Counter = Counter()
        early_seen = 0
        late_seen = 0
        device = coupling(
            pins=[OUTPUT_18, OUTPUT_19, {"gpio": 34, "pad": "9", "input": BAND}],
            shortest_pulse_s=3 * US,
            budget={"solvers": solvers, "chips": 0},
        )

        def circuit_for(variant):
            class CrossLoopCircuit(ExactCircuit):
                def solve(self, run, inputs):
                    nonlocal early_seen, late_seen
                    if variant.moves and variant.settled:
                        with lock:
                            counts[variant.name] += 1
                            if variant.name == "gpio34 rising early":
                                early_seen += 1
                                hit = early_last is not None and early_seen == early_last
                                order = early_seen
                            elif variant.name == "gpio34 rising late":
                                late_seen += 1
                                hit = early_last is not None and late_seen == 1
                                order = late_seen
                            else:
                                hit = False
                                order = 0
                        if hit:
                            barrier.wait()
                            with lock:
                                crossed.append((variant.name, order))
                    return super().solve(run, inputs)

            return CrossLoopCircuit(
                device, HORIZON_S, lambda _: {"supply": STEADY, 34: _ramp(100 * US, 160 * US)}, variant, checks=_always
            )

        setup = Setup(device, ScriptedGuest(device, answer), circuit_for)
        return couple_corners({"nominal": setup}, HORIZON_S), counts

    serial, serial_counts = make_report(1)
    total_early_unique = serial_counts["gpio34 rising early"]
    assert total_early_unique > 4

    concurrent, _ = make_report(2, early_last=total_early_unique)
    assert sorted(crossed) == [("gpio34 rising early", total_early_unique), ("gpio34 rising late", 1)]
    assert concurrent["status"] == "closed"
    assert _serialized(concurrent) == _serialized(serial)


def test_within_loop_duplicate_margin_moves_solve_once_with_unchanged_effort():
    """Single-output-kind _judge_at_once and _judge_one_by_one share physical solves without changing effort or coverage."""
    def answer(_inputs):
        return [PadChange(200_000, 18, "1", "N")]

    reports: dict[int, dict] = {}
    for solvers in (1, 2, 4):
        physical_moves: Counter = Counter()
        lock = threading.Lock()
        device = coupling(
            pins=[OUTPUT_18, {"gpio": 34, "pad": "9", "input": EXACT_LEVELS}],
            shortest_pulse_s=3 * US,
            budget={"solvers": solvers, "chips": 0},
        )

        def circuit_for(variant, *, seen=physical_moves, guard=lock, declared=device):
            class CountingCircuit(ExactCircuit):
                def solve(self, run, inputs):
                    if variant.moves:
                        key = (
                            variant.name,
                            bool(variant.moves),
                            tuple(sorted((entry, delta) for entry, delta in variant.moves.items() if delta)),
                            variant.shortest_ns,
                        )
                        with guard:
                            seen[key] += 1
                    return super().solve(run, inputs)

            return CountingCircuit(declared, HORIZON_S, lambda _: {"supply": STEADY, 34: LOW}, variant, checks=_by(250))

        setup = Setup(device, ScriptedGuest(device, answer), circuit_for)
        reports[solvers] = couple_corners({"nominal": setup}, HORIZON_S)
        corner = reports[solvers]["corners"][0]
        assert corner["status"] == "closed"
        assert corner["effort"]["margin_runs"] == 4
        assert sum(physical_moves.values()) == 2
        assert set(physical_moves.values()) == {1}
        assert corner["coverage"]["verified_observations"] == corner["effort"]["solver_runs"]

    assert _serialized(reports[1]) == _serialized(reports[2]) == _serialized(reports[4])


@pytest.mark.parametrize("failure_mode", ["check_fail", "solver_failure"])
def test_early_stop_discards_prefetched_speculative_margin_solves(failure_mode):
    """Unconsumed speculative margin tasks (including credible=False and SolverFailure) leave zero trace in the report."""
    def answer(inputs):
        rise_ns = _rises(inputs).get("gpio34")
        if not rise_ns:
            return []
        return [
            PadChange(rise_ns + 60_000, 18, "1", "N"),
            PadChange(rise_ns + 160_000, 19, "1", "N"),
        ]

    def run_for(solvers: int) -> dict:
        device = coupling(
            pins=[OUTPUT_18, OUTPUT_19, {"gpio": 34, "pad": "9", "input": BAND}],
            shortest_pulse_s=3 * US,
            budget={"solvers": solvers, "chips": 0},
        )
        lock = threading.Lock()
        speculative_index = 0
        speculative_ready = threading.Event()
        speculative_finished = 0

        def mark_speculative_done() -> None:
            nonlocal speculative_finished
            with lock:
                speculative_finished += 1
                if speculative_finished >= min(solvers - 1, 2):
                    speculative_ready.set()

        def circuit_for(variant):
            shift_s = 0.3 * US if variant.refined else 0.0
            fail_check = False

            def evaluate(_drives):
                return [{"id": "guard", "status": "fail" if fail_check else "pass"}]

            class SpeculativeCircuit(ExactCircuit):
                _tiny_step = False

                @property
                def max_step_s(self):
                    return 1e-12 if self._tiny_step else super().max_step_s

                def solve(self, run, inputs):
                    nonlocal speculative_index, fail_check
                    if variant.settled and variant.moves:
                        # Phase 1 (_corrected) shifts by +400 ns (< tolerance_ns = 1000 ns); Phase 2+ shifts by >= 600 ns around that.
                        is_corrected = variant.name == "gpio34 rising early" and all(0 < delta < 1000 for delta in variant.moves.values())
                        if is_corrected:
                            if solvers >= 2:
                                assert speculative_ready.wait(timeout=WAIT_TIMEOUT_S)
                            if failure_mode == "solver_failure":
                                raise SolverFailure("chunk zero failed")
                            fail_check = True
                        elif solvers >= 2:
                            with lock:
                                speculative_index += 1
                                spec_order = speculative_index
                            if spec_order == 1:
                                self._tiny_step = True
                                try:
                                    return super().solve(run, inputs)
                                finally:
                                    mark_speculative_done()
                            else:
                                mark_speculative_done()
                                raise SolverFailure("speculative boom")
                    return super().solve(run, inputs)

            return SpeculativeCircuit(
                device,
                HORIZON_S,
                lambda _: {"supply": STEADY, 34: _ramp(100 * US + shift_s, 160 * US + shift_s)},
                variant,
                checks=evaluate,
            )

        setup = Setup(device, ScriptedGuest(device, answer), circuit_for)
        return couple_corners({"nominal": setup}, HORIZON_S)

    baseline = run_for(1)
    corner = baseline["corners"][0]
    assert corner["status"] == "inconclusive"
    assert all("speculative boom" not in reason["text"] for reason in corner["reasons"])
    assert all("credible configured maximum step" not in reason["text"] for reason in corner["reasons"])

    for solvers in (2, 4, 8):
        candidate = run_for(solvers)
        assert _serialized(candidate) == _serialized(baseline)


def test_incomplete_observation_in_sibling_matches_serial_report_exactly():
    """When sibling 1 raises IncompleteObservation on Round 1 while sibling 0 takes 2 rounds and sibling 2 is queued, all solver widths agree."""
    def answer(inputs):
        seen = _rises(inputs)
        pads = []
        if "gpio34" in seen:
            pads.append(PadChange(seen["gpio34"] + 40_000, 18, "1", "N"))
        if "gpio35" in seen:
            pads.append(PadChange(seen["gpio35"] + 50_000, 19, "1", "N"))
        return pads

    def run_for(solvers: int) -> dict:
        device = coupling(
            pins=[
                OUTPUT_18,
                OUTPUT_19,
                {"gpio": 34, "pad": "9", "input": BAND},
                {"gpio": 35, "pad": "10", "input": BAND},
            ],
            shortest_pulse_s=3 * US,
            budget={"solvers": solvers, "chips": 0},
        )
        sibling_two_round_one = threading.Event()

        def circuit_for(variant):
            class FailingSiblingCircuit(ExactCircuit):
                def solve(self, run, inputs):
                    observed = super().solve(run, inputs)
                    if variant.name == "gpio34 rising late, gpio35 rising early":
                        sibling_two_round_one.set()
                    if variant.name == "gpio34 rising early, gpio35 rising late":
                        if solvers >= 4:
                            # Force sibling 2's Round 1 to complete first so coordinator ordering & guest restore are tested.
                            assert sibling_two_round_one.wait(timeout=WAIT_TIMEOUT_S)
                        return replace(observed, end_s=observed.end_s - 1e-6)
                    return observed

            lines = {"supply": STEADY, 34: _ramp(80 * US, 140 * US), 35: _ramp(180 * US, 240 * US)}
            return FailingSiblingCircuit(device, HORIZON_S, lambda _: lines, variant, checks=_always)

        setup = Setup(device, ScriptedGuest(device, answer), circuit_for)
        return couple_corners({"nominal": setup}, HORIZON_S)

    reports = {solvers: run_for(solvers) for solvers in (1, 2, 4)}
    corner = reports[1]["corners"][0]
    assert corner["status"] == "inconclusive"
    assert [item["name"] for item in corner["variants"]] == ["refined"]
    assert "clipped solution ends at a different horizon" in corner["reasons"][0]["text"]
    assert _serialized(reports[1]) == _serialized(reports[2]) == _serialized(reports[4])


@pytest.mark.parametrize("abort_later", [False, True])
def test_sibling_guest_failure_preserves_serial_guest_run_counts(abort_later):
    """A failing sibling guest run counts identically across solver widths, including when a later sibling aborts the batch."""
    def answer(inputs):
        seen = _rises(inputs)
        if seen.get("gpio34") == 115_000:
            raise GuestFailure("early history could not finish")
        pads = []
        if "gpio34" in seen:
            pads.append(PadChange(seen["gpio34"] + 40_000, 18, "1", "N"))
        if "gpio35" in seen:
            pads.append(PadChange(seen["gpio35"] + 50_000, 19, "1", "N"))
        return pads

    def run_for(solvers: int) -> dict:
        device = coupling(
            pins=[
                OUTPUT_18,
                OUTPUT_19,
                {"gpio": 34, "pad": "9", "input": BAND},
                {"gpio": 35, "pad": "10", "input": BAND},
            ],
            shortest_pulse_s=3 * US,
            budget={"solvers": solvers, "chips": 0},
        )

        def circuit_for(variant):
            class MaybeAbortingCircuit(ExactCircuit):
                def solve(self, run, inputs):
                    observed = super().solve(run, inputs)
                    if abort_later and variant.name == "gpio34 rising late, gpio35 rising early":
                        return replace(observed, end_s=observed.end_s - 1e-6)
                    return observed

            lines = {"supply": STEADY, 34: _ramp(100 * US, 160 * US), 35: _ramp(180 * US, 240 * US)}
            return MaybeAbortingCircuit(device, HORIZON_S, lambda _: lines, variant, checks=_always)

        setup = Setup(device, ScriptedGuest(device, answer), circuit_for)
        return couple_corners({"nominal": setup}, HORIZON_S)

    reports = {solvers: run_for(solvers) for solvers in (1, 2, 4)}
    assert reports[1]["corners"][0]["status"] == "inconclusive"
    assert _serialized(reports[1]) == _serialized(reports[2]) == _serialized(reports[4])


def test_standalone_loops_methods_leave_no_worker_threads():
    """Direct Loops callers without Verification.verify() get a temporary pool that shuts down cleanly."""
    device = coupling(
        pins=[OUTPUT_18, {"gpio": 34, "pad": "9", "input": BAND}],
        shortest_pulse_s=3 * US,
        budget={"solvers": 4, "chips": 0},
    )
    worker_threads = set()

    class ThreadTrackingCircuit(ExactCircuit):
        def solve(self, run, inputs):
            worker_threads.add(threading.current_thread())
            return super().solve(run, inputs)

    setup = Setup(
        device,
        ScriptedGuest(device, lambda _: [PadChange(200_000, 18, "1", "N")]),
        lambda variant: ThreadTrackingCircuit(device, HORIZON_S, lambda _: {"supply": STEADY, 34: _ramp(100 * US, 160 * US)}, variant, checks=_always),
    )
    loops = Loops(setup, HORIZON_S)
    variants = [replace(loops.nominal.variant, name=f"v{index}") for index in range(3)]
    loops.guest.fresh = False
    try:
        assert len(loops.compare(variants, loops.nominal)) == 3
        assert loops._pool is None
        workers = worker_threads - {threading.current_thread()}
        assert workers and all(not thread.is_alive() for thread in workers)
    finally:
        for thread in worker_threads - {threading.current_thread()}:
            thread.join(timeout=WAIT_TIMEOUT_S)
