"""Moved bench solves keep their case and their errors across a process boundary."""

import json
import multiprocessing
import os
import signal
import subprocess
import sys
import tempfile
from contextlib import closing
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest
from coupling_fixtures import DRIVE, ExactCircuit, ScriptedGuest, coupling
from test_coupling_siblings import BAND, OUTPUT_18, OUTPUT_19, _always, _ramp, _rises
from test_sim_supervision import ended, gone, read_when_written

from tracecad.sim.backends import ngspice
from tracecad.sim.firmware import corner
from tracecad.sim.firmware.circuit import BenchCircuit
from tracecad.sim.firmware.corner import BenchSetup, IncompleteObservation, Loops, Setup
from tracecad.sim.firmware.couple import couple_corners
from tracecad.sim.firmware.history import GuestRun, PadChange
from tracecad.sim.firmware.locate import Locator, SolverFailure
from tracecad.sim.firmware.variants import NOMINAL
from tracecad.sim.supervision import Crew, Ending

HORIZON_S = 500e-6
WAIT_S = 60
ROOT = Path(__file__).resolve().parents[1]


def _lines(_):
    return {"supply": [(0.0, 3.3), (1.0, 3.3)]}


def _checks(drives):
    first_high = next((time_s for time_s, level in drives[18] if level == "1"), None)
    return [{"id": "started", "status": "pass", "value": first_high}]


def _late_fails(drives):
    [check] = _checks(drives)
    if check["value"] is not None and check["value"] > 200e-6:
        check["status"] = "fail"
    return [check]


def _answer(_):
    return [PadChange(200_000, 18, "1", "N")]


class _LocalProbe(ExactCircuit):
    def __init__(self, chip, variant, ledger):
        super().__init__(chip, HORIZON_S, _lines, variant, checks=_checks)
        self._case = bool(variant.moves)
        self._ledger = ledger

    def solve(self, run, inputs):
        with self._ledger.open("a") as log:
            print(json.dumps({"pid": os.getpid(), "scratch": tempfile.gettempdir(), "moved": self._case}), file=log)
        return super().solve(run, inputs)


class _BenchProbe(_LocalProbe, BenchCircuit):
    """The process-capable adapter with a deterministic substitute for ngspice."""

    def solve(self, run, inputs):
        observation = super().solve(run, inputs)
        observation.solution.bench = {"analysis": "tran"}
        observation.solution.compiled = {"deck": "probe", "vectors": ["v(out)"]}
        return observation


class _ImportedBench(_BenchProbe):
    def solve(self, run, inputs):
        observation = super().solve(run, inputs)
        observation.solution.compiled["models"] = {"external": {"kind": "subckt"}}
        return observation


class _LocatorBench(_BenchProbe):
    def __init__(self, chip, variant, ledger):
        super().__init__(chip, variant, ledger)
        self._locator = Locator(2.5e-6, 1e-6, 1e-9)

    follow = BenchCircuit.follow

    def solve(self, run, inputs):
        if self._case:
            assert self._locator._stops == [9e-6]
        else:
            self._locator._stops = [9e-6]
        return super().solve(run, inputs)


def _speculative_lines(refined, _drives):
    shift = 0.3e-6 if refined else 0.0
    return {**_lines(None), 34: _ramp(100e-6 + shift, 160e-6)}


def _speculative_answer(inputs):
    if rise := _rises(inputs).get("gpio34"):
        return [PadChange(rise + 60_000, 18, "1", "N"), PadChange(rise + 160_000, 19, "1", "N")]
    return []


class _SpeculativeBench(_BenchProbe):
    def __init__(self, chip, variant, ledger):
        super().__init__(chip, variant, ledger)
        self._variant = variant
        self._lines = partial(_speculative_lines, variant.refined)
        self._checks = _always
        self._parallel = chip["budget"]["solvers"] > 1

    def solve(self, run, inputs):
        variant = self._variant
        if variant.settled and variant.moves:
            ready = self._ledger.with_suffix(".ready")
            if variant.name == "gpio34 rising early" and all(0 < delta < 1000 for delta in variant.moves.values()):
                if self._parallel:
                    read_when_written(ready)
                raise SolverFailure("the needed move failed")
            if self._parallel:
                ready.write_text(json.dumps({"pid": os.getpid()}))
                read_when_written(self._ledger.with_suffix(".release"))
                raise IncompleteObservation("an unneeded move failed")
        return super().solve(run, inputs)


class _ThresholdBench(_BenchProbe):
    def __init__(self, chip, variant, ledger):
        super().__init__(chip, variant, ledger)
        self._checks = _late_fails


class _MalformedBench(_BenchProbe):
    def solve(self, run, inputs):
        observation = super().solve(run, inputs)
        return replace(observation, end_s=-1) if self._case else observation


class _CrashingBench(_BenchProbe):
    def solve(self, run, inputs):
        observation = super().solve(run, inputs)
        if self._case:
            raise RuntimeError("injected worker exception")
        return observation


class _HangingBench(_BenchProbe):
    def solve(self, run, inputs):
        if not self._case:
            return super().solve(run, inputs)
        with tempfile.TemporaryDirectory() as folder, subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(300)"], cwd=folder,
        ) as solver:
            busy = self._ledger.with_suffix(".busy")
            pending = self._ledger.with_suffix(".busy.tmp")
            pending.write_text(json.dumps({
                "worker": os.getpid(), "solver": solver.pid, "scratch": tempfile.gettempdir(), "folder": folder,
            }))
            os.replace(pending, busy)
            try:
                solver.wait(timeout=WAIT_S)
            finally:
                solver.kill()
                solver.wait(timeout=WAIT_S)
        raise AssertionError("the fake solver unexpectedly finished")


class _SolverLimitBench(_BenchProbe):
    def solve(self, run, inputs):
        if not self._case:
            return super().solve(run, inputs)
        # Exercise the real backend's timeout handler without running out the whole wall budget.
        with pytest.MonkeyPatch.context() as patch:
            def expired(*args, **kwargs):
                raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

            patch.setattr(subprocess, "run", expired)
            try:
                ngspice._execute(sys.executable, "fake deck", ngspice.MAX_TIMEOUT_SECONDS)
            except ValueError as error:
                raise SolverFailure(str(error)) from error
        raise AssertionError("ngspice's wall limit was ignored")


def _setup(probe, slots, ledger):
    chip = coupling(pins=[{"gpio": 18, "pad": "30", "output": DRIVE}],
                    shortest_pulse_s=10e-6, budget={"solvers": slots, "chips": 0})
    arguments = chip, ScriptedGuest(chip, _answer), lambda variant: probe(chip, variant, ledger)
    return BenchSetup(*arguments, "nominal") if issubclass(probe, BenchCircuit) else Setup(*arguments)


def _report(probe, slots, ledger):
    return couple_corners({"nominal": _setup(probe, slots, ledger)}, HORIZON_S)


@pytest.mark.parametrize("slots", [1, 2])
def test_bench_moves_keep_the_report_and_collect_the_workers(slots, tmp_path):
    ledger = tmp_path / "solves"
    expected = _report(_LocalProbe, 1, tmp_path / "reference")
    actual = _report(_BenchProbe, slots, ledger)
    records = [json.loads(line) for line in ledger.read_text().splitlines()]
    moved = [record for record in records if record["moved"]]
    assert actual == expected
    assert actual["status"] == "closed"
    assert actual["corners"][0]["effort"]["margin_runs"] == 4
    assert len(moved) == 2
    assert not any(record["pid"] == os.getpid() for record in moved)
    assert all(record["pid"] == os.getpid() for record in records if not record["moved"])
    assert all(not Path(record["scratch"]).exists() for record in moved)
    for pid in {record["pid"] for record in moved}:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


@pytest.mark.parametrize("failure", ["error", "timeout"])
def test_crew_failure_aborts_the_coupled_run(monkeypatch, failure, tmp_path):
    def fail(_, items):
        yield Ending(next(iter(items)), 0.0, failure=failure, reason="probe failure")

    monkeypatch.setattr(Crew, "run", fail)
    ledger = tmp_path / "solves"
    with pytest.raises(RuntimeError, match=f"nominal.*move 1.*{failure}.*probe failure"):
        _report(_BenchProbe, 2, ledger)
    assert not any(json.loads(line)["moved"] for line in ledger.read_text().splitlines())


def test_imported_models_do_not_start_a_process_worker(monkeypatch, tmp_path):
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", "sha256:" + "0" * 64)
    ledger = tmp_path / "solves"
    expected = _report(_LocalProbe, 1, tmp_path / "reference")
    assert _report(_ImportedBench, 2, ledger) == expected
    moved = [row for line in ledger.read_text().splitlines() if (row := json.loads(line))["moved"]]
    assert len(moved) == 2
    assert {row["pid"] for row in moved} == {os.getpid()}


def test_moved_worker_inherits_the_predecessors_locator_stops(tmp_path):
    report = _report(_LocatorBench, 2, tmp_path / "solves")
    assert report == _report(_LocalProbe, 1, tmp_path / "reference")
    assert report["corners"][0]["effort"]["margin_runs"] == 4


def test_unneeded_process_reply_leaves_report_and_counts_unchanged(monkeypatch, tmp_path):
    worker_run = Crew.run
    unused = []
    worker_ledger = tmp_path / "workers"

    def count_unused(crew, items):
        with closing(worker_run(crew, items)) as endings:
            for ending in endings:
                if isinstance(ending.reply, IncompleteObservation):
                    unused.append(str(ending.reply))
                if isinstance(ending.reply, SolverFailure) and str(ending.reply) == "the needed move failed":
                    worker_ledger.with_suffix(".release").write_text("{}")
                yield ending

    monkeypatch.setattr(Crew, "run", count_unused)

    def run(setup, slots, ledger):
        chip = coupling(
            pins=[OUTPUT_18, OUTPUT_19, {"gpio": 34, "pad": "9", "input": BAND}],
            shortest_pulse_s=3e-6, budget={"solvers": slots, "chips": 0},
        )
        arguments = chip, ScriptedGuest(chip, _speculative_answer), lambda variant: _SpeculativeBench(chip, variant, ledger)
        case = BenchSetup(*arguments, "nominal") if setup is BenchSetup else Setup(*arguments)
        return couple_corners({"nominal": case}, HORIZON_S)

    expected = run(Setup, 1, tmp_path / "inline")
    actual = run(BenchSetup, 3, worker_ledger)
    assert actual == expected
    assert actual["status"] == "inconclusive"
    assert any("the needed move failed" in reason["text"] for reason in actual["corners"][0]["reasons"])
    assert unused and all("an unneeded move failed" in error for error in unused)


def test_stop_while_a_moved_pad_is_solving_ends_the_crew(monkeypatch, tmp_path):
    from tracecad.sim.allowance import Ended, interruptible

    monkeypatch.setattr(corner, "_MOVED_LIMIT_S", WAIT_S)
    ledger = tmp_path / "solves"
    started = ledger.with_suffix(".busy")

    def stop_when_busy():
        if started.exists():
            raise Ended("STOPPED")

    with interruptible(stop_when_busy), pytest.raises(Ended, match="STOPPED"):
        _report(_HangingBench, 1, ledger)
    busy = read_when_written(started)
    assert ended(busy["worker"]) and ended(busy["solver"])
    assert gone(Path(busy["scratch"])) and gone(Path(busy["folder"]))


def test_started_worker_that_never_replies_times_out_and_leaves_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(corner, "_MOVED_LIMIT_S", 10.0)
    ledger = tmp_path / "solves"
    with pytest.raises(RuntimeError, match="nominal.*move 1.*timeout.*case limit"):
        _report(_HangingBench, 1, ledger)
    busy = read_when_written(ledger.with_suffix(".busy"))
    assert ended(busy["worker"]) and ended(busy["solver"])
    assert gone(Path(busy["scratch"])) and gone(Path(busy["folder"]))


def test_out_of_order_move_replies_name_the_correct_move(monkeypatch, tmp_path):
    ordinary_run = Crew.run

    def reversed_pair(crew, items):
        with closing(ordinary_run(crew, items)) as endings:
            pair = list(endings)
        yield from sorted(pair, key=lambda ending: ending.item[0], reverse=True)

    monkeypatch.setattr(Crew, "run", reversed_pair)
    report = _report(_ThresholdBench, 2, tmp_path / "solves")
    [reason] = report["corners"][0]["reasons"]
    assert report["status"] == "inconclusive"
    assert reason["text"].endswith("it changes if all outputs come later")


def test_bad_moved_observation_preserves_the_original_reason(tmp_path):
    report = _report(_MalformedBench, 2, tmp_path / "solves")
    assert report["status"] == "inconclusive"
    assert report["corners"][0]["reasons"] == [{
        "time_s": 0.0, "text": "refinement needs a complete observation: the clipped solution ends at a different horizon",
    }]


def test_worker_exception_aborts_and_removes_the_scratch(tmp_path):
    ledger = tmp_path / "solves"
    with pytest.raises(RuntimeError, match="moved solve worker error: .*exit code 1"):
        _report(_CrashingBench, 1, ledger)
    [moved] = [row for line in ledger.read_text().splitlines() if (row := json.loads(line))["moved"]]
    assert not Path(moved["scratch"]).exists()
    with pytest.raises(ProcessLookupError):
        os.kill(moved["pid"], 0)


def test_solver_wall_timeout_keeps_its_old_text(tmp_path):
    report = _report(_SolverLimitBench, 2, tmp_path / "solves")
    assert report["status"] == "inconclusive"
    [reason] = report["corners"][0]["reasons"]
    assert reason["text"].endswith(": Simulation failed or exceeded its limits")


@pytest.mark.parametrize("replace_dead_worker", [False, True])
def test_later_moves_use_their_own_history_in_a_persistent_worker(replace_dead_worker, tmp_path):
    ledger = tmp_path / "solves"
    loops = Loops(_setup(_BenchProbe, 1, ledger), HORIZON_S)
    variant = replace(NOMINAL, moves={(18, 1): 1000})

    def order(index, high_ns):
        run = GuestRun((PadChange(0, 18, "Z", "N"), PadChange(high_ns, 18, "1", "N")))
        item = replace(loops.nominal, closure=replace(loops.nominal.closure, run=run))
        return index, loops.move_order(item, variant)

    with loops.shared_pool():
        crew = loops.moved_crew
        assert crew is not None
        with closing(crew.run([order(0, 200_000)])) as batch:
            first = next(batch)
        assert first.failure is None and first.reply[0].solution.checks()[0]["value"] == 201e-6
        first_pid = json.loads(ledger.read_text().splitlines()[-1])["pid"]
        if replace_dead_worker:
            os.kill(first_pid, signal.SIGKILL)
            for process in multiprocessing.active_children():
                if process.pid == first_pid:
                    process.join(WAIT_S)
            assert ended(first_pid)
        middle, last = crew.run([order(1, 250_000), order(2, 200_000)])
        assert middle.failure is None and middle.reply[0].solution.checks()[0]["value"] == 251e-6
        assert last.failure is None and last.reply == first.reply
    pids = [json.loads(line)["pid"] for line in ledger.read_text().splitlines() if json.loads(line)["moved"]]
    assert len(pids) == 3 and pids[1] == pids[2]
    assert (pids[0] != pids[1]) == replace_dead_worker


@pytest.mark.parametrize("stop", ["worker killed", "coordinator killed", "interrupt"])
def test_interrupted_moved_solve_leaves_no_process_or_scratch(stop, tmp_path):
    ledger = tmp_path / "solves"
    code = (
        "import signal\n"
        "from pathlib import Path\n"
        "from test_coupling_processes import _HangingBench, _report\n"
        "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
        f"_report(_HangingBench, 1, Path({str(ledger)!r}))\n"
    )
    env = {**os.environ, "PYTHONPATH": f"{ROOT}:{ROOT / 'tests'}"}
    with subprocess.Popen([sys.executable, "-c", code], env=env, stderr=subprocess.PIPE) as coordinator:
        try:
            busy = read_when_written(ledger.with_suffix(".busy"))
            if stop == "worker killed":
                os.kill(busy["worker"], signal.SIGKILL)
            else:
                coordinator.send_signal(signal.SIGKILL if stop == "coordinator killed" else signal.SIGINT)
            _, stderr = coordinator.communicate(timeout=WAIT_S)
        finally:
            if coordinator.poll() is None:
                coordinator.kill()
                coordinator.wait(timeout=WAIT_S)
    if stop == "worker killed":
        assert coordinator.returncode == 1 and b"moved solve worker error" in stderr and b"SIGKILL" in stderr
    elif stop == "interrupt":
        assert coordinator.returncode == -signal.SIGINT and b"KeyboardInterrupt" in stderr
    else:
        assert coordinator.returncode == -signal.SIGKILL
    assert ended(busy["worker"]) and ended(busy["solver"])
    assert gone(Path(busy["scratch"])) and gone(Path(busy["folder"]))
