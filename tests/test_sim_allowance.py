"""Runs with an allowance: the same report as without one, and an end that leaves nothing behind."""

import copy
import errno
import json
import math
import os
import select
import signal
import subprocess
import sys
import time
import tracemalloc
from array import array
from contextlib import suppress
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

from tracecad import own_code
from tracecad.sim import (
    bench,
    children,
    contracts,
    evaluation,
    host,
    matrix,
    metered,
    qualification,
    service,
)
from tracecad.sim.allowance import Broken, Course, Ended
from tracecad.sim.backends import digital, isolated, ngspice, pipe, plot, recording
from tracecad.sim.devices import buck_loop
from tracecad.sim.firmware.circuit import BenchCircuit
from tracecad.sim.study.testbench import bench_problem

ROOT = Path(__file__).resolve().parents[1]
GIB = 1 << 30


class Allowed:
    """An allowance that remembers every tick and does what `on_tick` says."""

    def __init__(self, directory: Path, on_tick=lambda reached, can_pause: True, memory_bytes: int = GIB):
        self.directory, self.memory_bytes, self._on_tick, self.ticks = directory, memory_bytes, on_tick, []

    def tick(self, reached, can_pause):
        self.ticks.append((time.monotonic(), reached, can_pause))
        may_go_on = self._on_tick(reached, can_pause)
        assert may_go_on or can_pause
        return may_go_on

    @property
    def shares(self) -> list[float]:
        return [reached.share for _, reached, _ in self.ticks if reached]


def filter_design(samples: int = 1000, probes: int = 1, **bench) -> dict:
    """A low pass whose source switches 50 times, with steps for about so many samples."""
    pulse = {"id": "feed", "net": "IN", "kind": "pulse", "value": 1.0, "low": 0.0, "rise_s": 1e-6, "fall_s": 1e-6, "width_s": 1e-2,
             "period_s": 2e-2}
    declared = {"id": "b", "analysis": "tran", "duration_s": 1.0, "step_s": 1 / samples, "sources": [pulse],
                "probes": [{"id": f"p{index}", "kind": "voltage", "net": "OUT" if index % 2 else "IN"} for index in range(probes)],
                "assertions": [{"id": "high", "requirement": "r", "probe": "p0", "metric": "max", "minimum": 0.9}], **bench}
    parts = {"R1": ("resistor", "1k", "IN", "OUT"), "C1": ("capacitor", "1uF", "OUT", "GND")}
    return {"name": "allowed",
            "components": [{"ref": ref, "value": value, "pins": {"1": a, "2": b}} for ref, (_, value, a, b) in parts.items()],
            "simulation_spec": {"version": 1, "ground": "GND", "requirements": {"r": "It switches."}, "testbenches": [declared],
                                "bindings": {ref: {"model": kind, "pin_map": {"p": "1", "n": "2"}} for ref, (kind, *_) in parts.items()}}}


def ring_design(toggles: int) -> dict:
    """Two gates in a ring, so that it switches once per microsecond for as long as the bench lasts."""
    parts = {"U1": ("and", {"a": "A", "b": "ENABLE", "out": "B", "vn": "GND"}), "U2": ("not", {"a": "B", "out": "A", "vn": "GND"})}
    gates = [{"ref": ref, "kind": kind, "delay_s": 1e-6, "vil": 1, "vih": 2, "resistance_ohm": 10} for ref, (kind, _) in parts.items()]
    events = [{"net": "ENABLE", "time_s": 0, "level": "0"}, {"net": "ENABLE", "time_s": 5e-6, "level": "1"}]
    end = {"id": "end", "requirement": "r", "probe": "enable", "metric": "last", "minimum": 1}
    return {"components": [{"ref": ref, "value": kind, "pins": pins} for ref, (kind, pins) in parts.items()],
            "simulation_spec": {"version": 1, "ground": "GND", "requirements": {"r": "It switches."},
                                "bindings": {ref: {"model": "digital", "pin_map": {role: role for role in pins}} for ref, (_, pins) in parts.items()},
                                "testbenches": [{
                                    "id": "ring", "analysis": "digital", "duration_s": toggles * 1e-6, "assertions": [end],
                                    "probes": [{"id": name.lower(), "kind": "logic", "net": name} for name in ("A", "ENABLE")],
                                    "digital": {"gates": gates, "events": events}}]}}


def example(name: str, bench: str) -> tuple[dict, dict]:
    design = json.loads((ROOT / "examples" / name).read_text())
    [declared] = [item for item in design["simulation_spec"]["testbenches"] if item["id"] == bench]
    return design, {"bench": bench, **({"corner": declared["corners"][0]["id"]} if declared.get("corners") else {})}


def swept_design() -> tuple[dict, dict]:
    design, settings = example("amplifier/design.json", "operating-point")
    settings.pop("corner", None)
    bench = next(item for item in design["simulation_spec"]["testbenches"] if item["id"] == "operating-point")
    bench.update(analysis="dc", corners=[], assertions=[], sweep={"source": "signal", "start": 0, "stop": 1.6, "points": 1001})
    return design, settings


CASES = {
    "op": lambda: example("amplifier/design.json", "operating-point"),
    "dc": swept_design,
    "ac": lambda: example("converters/lmr36510a-5v.json", "loop-response"),
    "tran": lambda: example("interconnect/plane-feed/design.json", "load-step"),
    "late": lambda: (filter_design(20_000, solver={"record_from_s": 0.123456789012345}, assertions=[]), {}),
}


@pytest.fixture
def started(monkeypatch):
    """The process groups of all children that a test starts."""
    groups = []

    class Watched(children.Child):
        def __init__(self, *args, **options):
            super().__init__(*args, **options)
            groups.append(self._process.pid)

    monkeypatch.setattr(children, "Child", Watched)
    return groups


def is_gone(group: int) -> bool:
    return subprocess.run(["pgrep", "-g", str(group)], capture_output=True, check=False).returncode == 1


def processes(group: int) -> dict[int, str]:
    """The members of a group with their state and name."""
    listing = subprocess.run(["ps", "-A", "-o", "pid=,pgid=,stat=,comm="], capture_output=True, text=True, check=True).stdout
    rows = [line.split(maxsplit=3) for line in listing.splitlines()]
    return {int(pid): f"{state} {Path(name).name}" for pid, owner, state, name in rows if int(owner) == group}


def solver_of(group: int) -> int:
    return next(pid for pid, name in processes(group).items() if "ngspice" in name)


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("record", [False, True], ids=["plain", "recorded"])
@pytest.mark.parametrize("apart", [False, True], ids=["here", "apart"])
def test_the_report_is_the_same_as_without_an_allowance(tmp_path, monkeypatch, case, record, apart):
    design, settings = CASES[case]()
    if apart:
        monkeypatch.setattr(metered, "APART_NUMBERS", 0)
    allowed = Allowed(tmp_path)
    expected = service.run(design, settings)
    assert expected["status"] == "simulated"
    assert json.dumps(service.run(design, settings, allowed, record=record)) == json.dumps(expected)
    assert sorted(path.name for path in tmp_path.iterdir()) == (["record.json", "record.raw"] if record else [])
    assert allowed.shares == sorted(allowed.shares)
    assert allowed.shares[-1] == 1
    assert (tmp_path / "record.raw").exists() == record


@pytest.mark.parametrize("record", [False, True], ids=["plain", "recorded"])
def test_a_diagnostic_case_is_the_same_with_an_allowance(tmp_path, record):
    design = filter_design(probes=2)
    release = design["simulation_spec"]["testbenches"][0]
    companion = {"testbenches": [{**copy.deepcopy(release), "id": "wide", "assertions": [{**check, "requirement": "d"} for check in release["assertions"]]}],
                 "requirements": {"d": "Exploratory."}}
    settings, digest = {"bench": "wide"}, "f" * 64
    expected = service.run(design, settings, diagnostic_spec=companion, diagnostic_suite_digest=digest)
    assert (expected["status"], expected["purpose"], expected["diagnostic_suite_digest"]) == ("simulated", "diagnostic", digest)
    output = next(trace for trace in expected["traces"] if trace["name"] == "p1")
    assert max(output["values"]) > 0.5
    allowed = service.run(design, settings, Allowed(tmp_path), record=record, diagnostic_spec=companion, diagnostic_suite_digest=digest)
    assert json.dumps(allowed) == json.dumps(expected)


def test_the_record_is_a_whole_plot_with_the_proof_of_its_run(tmp_path):
    design, settings = CASES["tran"]()
    report = service.run(design, settings, Allowed(tmp_path), record=True)
    proof = json.loads((tmp_path / "record.json").read_text())
    assert proof == {"sha256": evaluation.file_digest(str(tmp_path / "record.raw")), "waveform_sha256": report["waveform_sha256"],
                     "compiled_sha256": report["compiled_sha256"], "rows": proof["rows"], "share": None}
    header, _, rows = (tmp_path / "record.raw").read_bytes().partition(b"Binary:\n")
    columns = int(header.partition(b"No. Variables:")[2].split()[0])
    assert int(header.partition(b"No. Points:")[2].split()[0]) == proof["rows"] == len(rows) // columns // 8
    assert columns > 1 + len(report["traces"])


def test_every_sample_comes_back_from_solve(tmp_path):
    design, settings = CASES["tran"]()
    expected, solution = service.solve(design, settings), service.solve(design, settings, allowance=Allowed(tmp_path))
    assert solution.waveform_sha256 == expected.waveform_sha256
    assert solution.checks() == expected.checks()
    assert list(solution.wave["x"]) == expected.wave["x"]


def test_a_failing_circuit_gives_the_same_reason(tmp_path):
    from test_sim_runner import overloaded_design

    design = overloaded_design()
    assert service.run(design, {}, Allowed(tmp_path)) == service.run(design, {})
    assert list(tmp_path.iterdir()) == []


def test_a_large_run_repeats_the_plain_path_without_its_limits(tmp_path, monkeypatch, started):
    metrics = {"max": {"minimum": 0.9}, "rms": {"minimum": 0}, "frequency": {"threshold": 0.5, "minimum": 0},
               "settling_time": {"threshold": 0.1, "minimum": 0}, "mean": {"start": 0.25, "stop": 0.75, "minimum": 0},
               "longest_above": {"threshold": 0.5, "minimum": 0}, "rise_time": {"minimum": 0}, "at": {"at": 0.333, "minimum": 0}}
    checks = [{"id": metric, "requirement": "r", "probe": "p1", "metric": metric, **values} for metric, values in metrics.items()]
    design = filter_design(500_000, 4, assertions=checks)
    report = service.run(design, {}, Allowed(tmp_path))
    assert len(started) == 2
    for module, name in ((ngspice, "MAX_POINTS"), (ngspice, "MAX_RAW_BYTES"), (contracts, "MAX_SAMPLES")):
        monkeypatch.setattr(module, name, GIB)
    monkeypatch.setattr(ngspice, "LIMITED_EXEC", ngspice.LIMITED_EXEC.replace(str((16 << 20) + 1), str(GIB)))
    assert json.dumps(report) == json.dumps(service.run(design, {}))
    assert {check["status"] for check in report["checks"]} == {"pass"}


def test_progress_starts_at_once_also_before_the_recording(tmp_path):
    allowed = Allowed(tmp_path)
    design = filter_design(1_000_000, solver={"record_from_s": 0.999}, assertions=[])
    began = time.monotonic()
    service.run(design, {}, allowed)
    first = next((at, reached) for at, reached, _ in allowed.ticks if reached and reached.value > 0)
    assert first[0] - began < 1
    assert first[1].value < 0.5
    assert allowed.shares == sorted(allowed.shares)
    # Until the solver has ended, no share is 1. From then on nothing can be paused.
    assert {can_pause for _, reached, can_pause in allowed.ticks if reached and reached.share == 1} == {False}
    assert {can_pause for _, reached, can_pause in allowed.ticks if reached and reached.share < 1} == {True}


def test_a_paused_run_uses_no_processor_time_and_goes_on_as_if_nothing_had_been(tmp_path, started):
    design = filter_design(300_000)
    expected = service.run(design, {}, Allowed(tmp_path))
    pauses, used = [0.0, 0.2, 0.7], []

    def now_and_then(reached, can_pause):
        if can_pause and pauses and (reached.share if reached else 0) >= pauses[0]:
            now_and_then.ticks += 1
            if reached and now_and_then.ticks in (3, 6):
                pid = solver_of(started[-1])
                used.append(subprocess.run(["ps", "-o", "stat=,time=", "-p", str(pid)], capture_output=True, text=True, check=True).stdout)
            if now_and_then.ticks == 8:
                now_and_then.ticks = 0
                pauses.pop(0)
            return False
        return True

    now_and_then.ticks = 0
    allowed = Allowed(tmp_path, now_and_then)
    assert json.dumps(service.run(design, {}, allowed)) == json.dumps(expected)
    assert not pauses
    assert len(used) == 4
    assert used[0] == used[1] and used[2] == used[3]
    assert used[0].startswith("T")


def ends_when(condition, code="STOPPED"):
    def on_tick(reached, can_pause):
        if condition(reached, can_pause):
            raise Ended(code, reached)
        return True
    return on_tick


def paused_and_then_ended():
    left = [6]

    def on_tick(reached, can_pause):
        if not reached or reached.share < 0.1:
            return True
        left[0] -= 1
        if not left[0]:
            raise Ended("STOPPED", reached)
        return False
    return on_tick


@pytest.mark.parametrize("on_tick_factory, share", [
    (lambda: ends_when(lambda reached, _: True), None),
    (lambda: ends_when(lambda reached, _: reached and reached.share > 0.3), 0.3),
    (paused_and_then_ended, 0.1),
    (lambda: ends_when(lambda reached, _: reached and reached.share == 1), 1),
], ids=["start", "running", "paused", "evaluation"])
def test_a_run_that_is_ended_leaves_nothing(tmp_path, started, on_tick_factory, share):
    with pytest.raises(Ended) as ended:
        service.run(filter_design(600_000, 4), {}, Allowed(tmp_path, on_tick_factory()), record=True)
    assert all(map(is_gone, started))
    assert list(tmp_path.iterdir()) == []
    assert ended.value.code == "STOPPED"
    assert (ended.value.reached is None) if share is None else (ended.value.reached.share >= share)


def test_a_run_that_waits_for_the_evaluation_can_be_ended(tmp_path, started):
    ticks = []

    def on_tick(reached, can_pause):
        if reached and reached.share == 1:
            ticks.append(can_pause)
            if len(ticks) == 5:
                raise Ended("STOPPED", reached)
        return True

    with metered._evaluating, pytest.raises(Ended):
        service.run(filter_design(500_000, 4), {}, Allowed(tmp_path, on_tick))
    assert ticks == [False] * 5
    assert len(started) == 1
    assert is_gone(started[0])


@pytest.mark.parametrize("is_paused", [False, True])
def test_a_helper_that_is_killed_takes_its_solver_along(tmp_path, started, is_paused):
    ticks = []

    def on_tick(reached, can_pause):
        ticks.append(reached)
        if reached and reached.share > 0.1:
            if len(ticks) > 1000:
                pytest.fail("the run goes on")
            if not is_paused or "T" in processes(started[0]).get(solver_of(started[0]), ""):
                os.kill(started[0], signal.SIGKILL)
                return not is_paused
            return False
        return True

    with pytest.raises(Broken):
        service.run(filter_design(1_000_000), {}, Allowed(tmp_path, on_tick))
    until(lambda: is_gone(started[0]))


@pytest.mark.parametrize("how, expected", [(signal.SIGKILL, Ended), (signal.SIGTERM, Broken)])
def test_an_evaluation_that_the_kernel_ends_is_out_of_memory(tmp_path, started, how, expected):
    def on_tick(reached, can_pause):
        if len(started) == 2:
            with suppress(ProcessLookupError):
                os.kill(started[1], how)
        return True

    with pytest.raises(expected) as ended:
        service.run(filter_design(600_000, 4), {}, Allowed(tmp_path, on_tick))
    assert expected is Broken or ended.value.code == "MEMORY"
    assert is_gone(started[1])


OWNER = """
import sys, time
sys.path[:0] = sys.argv[1:3]
from pathlib import Path
from test_sim_allowance import Allowed, filter_design, ring_design
from tracecad.sim import children, service
state, folder = sys.argv[3], Path(sys.argv[4])
plain = children.Child.__init__
def noted(self, *args, **options):
    plain(self, *args, **options)
    print(self._process.pid, flush=True)
children.Child.__init__ = noted
def on_tick(reached, can_pause):
    share = reached.share if reached else 0
    if {"running": 0.1 < share < 1, "paused": 0.1 < share < 1, "evaluation": share == 1, "digital": 0.01 < share < 1}[state]:
        on_tick.count += 1
        if on_tick.count == 3: print("ready", flush=True)
        return state not in ("paused", "digital")
    return True
on_tick.count = 0
service.run(ring_design(2_000_000) if state == "digital" else filter_design(1_000_000, 4), {}, Allowed(folder, on_tick))
"""


@pytest.mark.parametrize("state", ["running", "paused", "evaluation", "digital"])
def test_nothing_outlives_an_owner_that_is_killed(tmp_path, state):
    owner = subprocess.Popen([sys.executable, "-c", OWNER, str(ROOT), str(ROOT / "tests"), state, str(tmp_path)], stdout=subprocess.PIPE, text=True)
    groups = []
    try:
        while (line := bounded_line(owner.stdout)) != b"ready\n":
            groups.append(int(line))
        assert groups
        assert not is_gone(groups[-1])
        owner.kill()
        owner.wait()
        until(lambda: all(map(is_gone, groups)), seconds=30)
    finally:
        if owner.poll() is None:
            owner.kill()
        owner.wait()
        for group in groups:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(group, signal.SIGKILL)


def bounded_line(stream, seconds=30):
    deadline = time.monotonic() + seconds
    line = bytearray()
    while not line.endswith(b"\n"):
        remaining = deadline - time.monotonic()
        assert remaining > 0 and select.select([stream], [], [], remaining)[0], "timed out waiting for child output"
        chunk = os.read(stream.fileno(), 1)
        assert chunk, "child closed output before sending a complete line"
        line.extend(chunk)
    return bytes(line)


def until(condition, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_a_bench_that_cannot_fit_is_refused_before_its_solver_starts(tmp_path, monkeypatch, started):
    monkeypatch.setattr(metered, "APART_NUMBERS", 0)
    allowed = Allowed(tmp_path, memory_bytes=evaluation.BASE_BYTES + (1 << 20))
    with pytest.raises(Ended) as ended:
        service.run(filter_design(1_000_000), {}, allowed)
    assert (ended.value.code, ended.value.needed_samples) == ("MEMORY", 1_000_000)
    assert ended.value.room_samples == evaluation.most_rows(2, False, allowed.memory_bytes)
    assert 10_000 < ended.value.room_samples < 50_000
    assert not started


def test_a_bench_that_turns_out_not_to_fit_ends_on_its_way(tmp_path, monkeypatch, started):
    monkeypatch.setattr(metered, "APART_NUMBERS", 0)
    pulse = {"id": "feed", "net": "IN", "kind": "pulse", "value": 1.0, "low": 0.0, "rise_s": 1e-9, "fall_s": 1e-9, "width_s": 5e-5, "period_s": 1e-4}
    allowed = Allowed(tmp_path, memory_bytes=evaluation.BASE_BYTES + (1 << 20))
    with pytest.raises(Ended) as ended:
        service.run(filter_design(10_000, sources=[pulse]), {}, allowed)
    assert (ended.value.code, ended.value.needed_samples) == ("MEMORY", None)
    assert 0 < ended.value.reached.share < 1
    assert is_gone(started[0])


def test_an_evaluation_that_needs_more_than_it_was_given_ends_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(metered, "APART_NUMBERS", 0)
    monkeypatch.setattr(evaluation, "BASE_BYTES", 0)  # The estimate says that it fits.
    with pytest.raises(Ended) as ended:
        service.run(filter_design(1000), {}, Allowed(tmp_path, memory_bytes=8 << 20))
    assert ended.value.code == "MEMORY"
    assert ended.value.reached.share == 1


def plot_header(names: list[str]) -> bytes:
    listed = "".join(f"\t{index}\t{name}\tvoltage\n" for index, name in enumerate(names))
    return f"Title: t\nFlags: real\nNo. Variables: {len(names)}\nNo. Points: 0       \nVariables:\n{listed}Binary:\n".encode()


@pytest.mark.parametrize("piece", [1, 7, 4096])
def test_rows_are_sorted_whatever_pieces_they_come_in(tmp_path, monkeypatch, piece):
    monkeypatch.chdir(tmp_path)
    table = np.arange(60, dtype="<f8").reshape(12, 5)
    data = plot_header(["time", "v(a)", "v(b)", "v(c)", "v(d)"]) + table.tobytes() + b"12"
    rows = pipe.Rows(20.0, ["v(d)", "v(b)"], 1 << 20)
    for start in range(0, len(data), piece):
        rows.feed(data[start:start + piece])
    assert rows.finish()
    assert (rows.seen, rows.kept, rows.x, rows.names) == (12, 8, 55.0, ["time", "v(b)", "v(d)"])
    assert (np.fromfile("plot", "<f8").reshape(8, 3) == table[4:, [0, 2, 4]]).all()
    record = recording.Plot.open(tmp_path / "record.raw")
    assert record.rows == 8
    assert (tmp_path / "record.raw").read_bytes().endswith(table[4:].tobytes())


def test_a_plot_without_its_count_is_not_whole(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rows = pipe.Rows(0.0, ["v(a)"], 0)
    rows.feed(plot_header(["time", "v(a)"]) + np.arange(8, dtype="<f8").tobytes())
    assert not rows.finish()


def test_a_full_disk_costs_the_record_first_and_then_the_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    header, table = plot_header(["time", "v(a)", "v(b)"]), np.arange(300, dtype="<f8")
    rows = pipe.Rows(0.0, ["v(a)"], len(header) + 1000)
    rows.feed(header + table.tobytes())
    assert not rows.is_recorded
    assert not (tmp_path / "record.raw").exists()
    assert (np.fromfile("plot", "<f8").reshape(100, 2) == table.reshape(100, 3)[:, :2]).all()
    monkeypatch.setattr(pipe.File, "write", lambda *_: False)
    with pytest.raises(pipe._Full):
        rows.feed(table.tobytes())


def test_a_record_without_room_says_so_and_the_run_goes_on(tmp_path, monkeypatch):
    monkeypatch.setattr(pipe, "free_bytes", lambda _: 4000)
    design, settings = CASES["tran"]()
    assert service.run(design, settings, Allowed(tmp_path), record=True) == service.run(design, settings)
    assert [path.name for path in tmp_path.iterdir()] == ["record.json"]
    assert "The disk had no room" in json.loads((tmp_path / "record.json").read_text())["missing"]


def test_messages_count_whatever_their_length_and_pieces():
    printed = b"".join(b" Reference value :  %.5e\r" % (index / 1000) for index in range(1, 1000))
    text = printed + b"\nwarning\n" + printed + b"\nError: 1e+255 out of range for *\n" + b"x" * 300_000 + b"\nNo. of Data Rows : 5\n"
    for size in (50, 4096, len(text)):
        messages = pipe.Messages(ngspice.PATTERNS)
        for start in range(0, len(text), size):
            messages.feed(text[start:start + size])
        messages.finish()
        assert (messages.place, messages.found) == (0.999, {"failure"})
    quiet = pipe.Messages(ngspice.PATTERNS)
    quiet.feed(printed + b"\nNo. of Data Rows : 5\n")
    quiet.finish()
    assert quiet.found == set()


def test_the_start_is_read_as_the_solver_reads_it():
    assert [pipe.spice_number(text) for text in ("0", "0.25", "1e-05", "-2.5E+3")] == [0.0, 0.25, 1e-05, -2500.0]
    text = "0.0008999999999999999"
    assert math.isclose(pipe.spice_number(text), float(text), rel_tol=1e-15)


@pytest.mark.parametrize("toggles", [100, 30_000])
def test_a_digital_bench_may_have_any_number_of_events(tmp_path, started, toggles):
    allowed = Allowed(tmp_path)
    report = service.run(ring_design(toggles), {}, allowed)
    assert report["status"] == "simulated"
    assert report["checks"][0]["status"] == "pass"
    assert allowed.shares[-1] == 1
    if toggles <= digital.LIMIT:
        assert not started
        assert report == service.run(ring_design(toggles), {})
        return
    assert len(started) == 1
    assert len(report["events"]) == digital.LIMIT
    assert "This report keeps the first 10,000 of 29,998 events. The checks use all of them." in report["limitations"]
    assert service.run(ring_design(toggles), {})["status"] == "unavailable"
    assert service.solve(ring_design(toggles), {}, allowance=Allowed(tmp_path)).waveform_sha256 == report["waveform_sha256"]


def test_a_long_digital_bench_can_be_paused_and_ended(tmp_path, started):
    seen = []

    def on_tick(reached, can_pause):
        if reached and 0 < reached.share < 1:
            seen.append(reached.value)
            if len(seen) == 8:
                raise Ended("STOPPED", reached)
            return False
        return True

    with pytest.raises(Ended):
        service.run(ring_design(3_000_000), {}, Allowed(tmp_path, on_tick))
    assert len(set(seen[4:])) == 1
    assert is_gone(started[0])


@pytest.mark.parametrize("bench, text", [
    ({"step_s": 1e-6}, "transient sample budget exceeded"),
    ({"solver": {"max_step_s": 1e-7, "record_from_s": 0.9999}}, "solver step budget exceeded"),
])
def test_without_an_allowance_a_large_bench_is_refused_before_it_is_solved(monkeypatch, bench, text):
    monkeypatch.setattr(ngspice, "_execute", lambda *_: pytest.fail("the solver was started"))
    design = filter_design(1000, **bench)
    contracts.SimulationSpec.model_validate(design["simulation_spec"])
    assert service.compile_report(design, {})["status"] == "compiled"
    report = service.run(design, {})
    assert (report["status"], report["limitations"][0]) == ("unavailable", text)
    assert {"code": "SIMULATION_ERROR", "message": text} in report["diagnostics"]
    with pytest.raises(ValueError, match=text):
        service.solve(design, {}, ngspice.MAX_TIMEOUT_SECONDS)


def test_a_fast_generator_needs_an_allowance(tmp_path, monkeypatch):
    settings = {"gen_wave": "sine", "gen_amplitude": 1.0, "gen_frequency_hz": 2000.0, "gen_net": "IN", "gen_replaces": "feed"}
    design = filter_design(1000)
    assert service.compile_report(design, settings)["status"] == "compiled"
    assert service.run(copy.deepcopy(design), settings, Allowed(tmp_path))["status"] == "simulated"
    monkeypatch.setattr(ngspice, "_execute", lambda *_: pytest.fail("the solver was started"))
    [refused] = [item for item in service.run(design, settings)["diagnostics"] if item["code"] == "GENERATOR_SHAPE"]
    assert "enough samples for up to 1 kHz" in refused["message"]


def test_the_memory_is_that_of_the_container_if_it_has_less(monkeypatch):
    monkeypatch.setattr(host, "_host_memory_bytes", lambda: 8 * GIB)
    monkeypatch.setattr(host, "container_memory_bytes", lambda: None)
    assert host.memory_bytes() == 8 * GIB
    monkeypatch.setattr(host, "container_memory_bytes", lambda: 2 * GIB)
    assert host.memory_bytes() == 2 * GIB
    monkeypatch.setattr(host, "_host_memory_bytes", lambda: None)
    assert host.memory_bytes() == host._ASSUMED_MEMORY_BYTES


def evaluation_peak(folder: Path, rows: int, names: list[str], metrics: dict[str, dict] | None = None) -> int:
    """The most memory that the evaluation of so many samples holds at once."""
    table = np.random.default_rng(1).random((rows, len(names)))
    table[:, 0] = np.linspace(0, 1, rows)
    table.astype("<f8").tofile(folder / "plot")
    probes = [{"id": name, "kind": "voltage"} for name in names[1:]]
    metrics = metrics or {metric: {"threshold": 2} for metric in ("gain", "longest_below", "settling_time")}
    checks = [{"id": metric, "requirement": "r", "probe": "v(1)", "reference": "v(2)", "metric": metric, "minimum": 0, **values}
              for metric, values in metrics.items()]
    order = evaluation.plot_order(plot.Plot(str(folder / "plot"), names, False, rows), {"vectors": names[1:], "models": {}},
                                  {"analysis": "tran", "duration_s": 1.0, "step_s": 1e-3, "probes": probes, "assertions": checks}, "47", [], None)
    del table
    tracemalloc.start()
    try:
        verdict = evaluation.judge_plot(order, lambda: False)
        assert {check["status"] for check in verdict.checks} == {"pass"}
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_the_evaluation_needs_the_memory_that_its_estimate_says(tmp_path):
    names = ["time", *(f"v({index})" for index in range(3))]
    # A short run needs most while it reads, because of what every piece takes.
    grown = evaluation_peak(tmp_path, 160_000, names) - evaluation_peak(tmp_path, 120_000, names)
    assert evaluation.most_rows(len(names), False, evaluation.BASE_BYTES + grown) == pytest.approx(40_000, rel=0.1)


DOCKER = """#!{python}
import re, select, struct, sys, time
if sys.argv[1] == "image": print("no"); sys.exit()
assert "--ulimit" not in sys.argv, "nobody could give the run more time"
if sys.argv[1] == "rm": open("{log}", "a").write("removed\\n"); sys.exit()
deck = sys.stdin.read(int(sys.argv[-1]))
assert deck.endswith(".end\\n") and "filetype=binary" in deck
assert not select.select([sys.stdin], [], [], 0.1)[0], "the input has ended, which ends the solver"
out = sys.stdout.buffer
out.write(b"Note: a message\\n Reference value :  5.00000e-01\\r"); out.flush()
time.sleep({pause})
sys.stderr.write("{message}"); sys.stderr.flush()
if {code}: sys.exit({code})
out.write(b"\\nTitle: t\\nCommand: ngspice-42, Build\\nFlags: real\\nNo. Variables: 2\\nNo. Points: 3       \\nVariables:\\n\\t0\\ttime\\ttime\\n\\t1\\tv(out)\\tvoltage\\nBinary:\\n")
out.write(struct.pack("<6d", 0, 0, 0.5, 1, 1, 0.1 + 0.2) + b"\\nngspice-42 done\\n")
"""


@pytest.fixture
def isolated_run(tmp_path, monkeypatch):
    """Run an imported model with a stand-in for Docker, which ends in the given way."""
    def run(on_tick=lambda *_: True, pause=0.5, code=0, message=""):
        docker, log = tmp_path / "docker", tmp_path / "log"
        docker.write_text(DOCKER.format(python=sys.executable, log=log, pause=pause, code=code, message=message))
        docker.chmod(0o755)
        log.touch()
        monkeypatch.setenv("TRACE_NGSPICE_IMAGE", "sha256:" + "a" * 64)
        monkeypatch.setattr(ngspice.shutil, "which", lambda _: str(docker))
        folder = tmp_path / "run"
        folder.mkdir()
        allowed = Allowed(folder, on_tick)
        compiled = {"private": True, "models": {}, "deck": "Trace electrical analysis\n.tran 0.5 1 0 0.5", "vectors": ["v(out)"]}
        bench = {"analysis": "tran", "duration_s": 1.0, "step_s": 0.5, "probes": [{"id": "o", "kind": "voltage"}]}
        try:
            with metered.solved(compiled, "", bench, Course(allowed)) as solved:
                return solved.wave(), allowed
        finally:
            assert list(folder.iterdir()) == []
            run.log = log.read_text()
    return run


def test_an_imported_model_runs_in_its_container_and_shows_how_far_it_is(isolated_run):
    wave, allowed = isolated_run()
    assert (list(wave["x"]), list(wave["traces"][0]["values"]), wave["version"]) == ([0, 0.5, 1], [0, 1, 0.3], "42")
    assert allowed.shares[0] == 0.5
    assert {can_pause for *_, can_pause in allowed.ticks} == {False}
    assert not isolated_run.log


@pytest.mark.parametrize("options, code", [
    ({"code": 137}, "MEMORY"),
    ({"pause": 30, "on_tick": ends_when(lambda reached, _: reached)}, "STOPPED"),
])
def test_an_imported_model_can_be_ended(isolated_run, options, code):
    with pytest.raises(Ended) as ended:
        isolated_run(**options)
    assert ended.value.code == code
    assert isolated_run.log == ("removed\n" if code == "STOPPED" else "")


def test_a_failed_imported_model_shows_no_message_of_its_solver(isolated_run):
    with pytest.raises(ValueError, match="^Isolated simulation failed or exceeded its limits$"):
        isolated_run(code=1, message="Error: secretfixture")


@pytest.mark.parametrize("code", [0, 1])
@pytest.mark.parametrize("prefix", ["", "doAnalyses: TRAN: "])
def test_an_imported_timestep_abort_refuses_even_a_complete_plot(isolated_run, code, prefix):
    with pytest.raises(ValueError, match="Timestep too small.*converg") as error:
        isolated_run(code=code, message=f"{prefix}Timestep too small; time = 0.00394, "
                     "trouble with node '12'; secret_node", pause=0)
    assert "secret_node" not in str(error.value)
    assert error.value.time_s == pytest.approx(0.00394)
    assert error.value.node == "12"


def test_streamed_timestep_fields_survive_split_blocks():
    messages = pipe.Messages(ngspice.PATTERNS)
    for block in (b'doAnalyses: TRAN: Timestep too small; ti', b'me = 0.00394, trouble with ',
                  b'node "12"\n'):
        messages.feed(block)
    messages.finish()
    assert messages.diagnostic == {"time_s": pytest.approx(0.00394), "node": "12"}


def test_streamed_timestep_fields_do_not_combine_different_failures():
    messages = pipe.Messages(ngspice.PATTERNS)
    messages.feed(b"Timestep too small; time = 0.00394\n")
    messages.feed(b'Timestep too small; trouble with node "12"\n')
    messages.finish()
    assert not ({"time_s", "node"} <= messages.diagnostic.keys())


def test_streamed_operating_point_takes_precedence_over_timestep():
    messages = pipe.Messages(ngspice.PATTERNS)
    messages.feed(b"Warning: source stepping failed\n"
                  b"doAnalyses: TRAN: Timestep too small; secret_node\n")
    messages.finish()
    with pytest.raises(ValueError, match="^OPERATING_POINT: ") as error:
        ngspice.refuse_failed(0, messages.found, "generic")
    assert "secret_node" not in str(error.value)


@pytest.mark.parametrize("path", ["study", "coupling", "qualification", "gate", "loop gain"])
def test_every_path_to_evidence_names_the_limit_before_it_solves(monkeypatch, path):
    monkeypatch.setattr(ngspice, "_execute", lambda *_: pytest.fail("the solver was started"))
    design, text = filter_design(1000, step_s=1e-6), "transient sample budget exceeded"
    spec = design["simulation_spec"]
    if path == "qualification":
        reasons, _, _ = qualification._static(design)
        assert f"bench b: {text}" in reasons
        return
    if path == "gate":
        with pytest.raises(matrix.Unavailable, match=text):
            matrix.solve_case(design, {})
        return
    if path == "loop gain":
        spec["testbenches"][0]["sources"] = [{"id": "in", "net": "IN", "return_net": "OUT", "kind": "sine", "value": 0.0, "amplitude": 1.0,
                                              "frequency_hz": 10.0}]
        with pytest.raises(ValueError, match=text):
            buck_loop.measure(design, {}, "in")
        return
    if path == "coupling":
        with pytest.raises(ValueError, match=text):
            BenchCircuit(design, {"bench": "b", "ref": "R1", "tolerance_s": 1e-6, "step_ratio": 2, "edge_s": 1e-9}, "nominal")
        return
    design = json.loads((ROOT / "examples/studies/hold-up.json").read_text())
    [study, *_] = design["simulation_spec"]["studies"]
    [studied] = [bench for bench in design["simulation_spec"]["testbenches"] if bench["id"] == study["bench"]]
    studied.pop("solver", None)
    studied["step_s"] = studied["duration_s"] / 200_000
    with pytest.raises(ValueError, match=text):
        bench_problem(design, study["id"])


def test_the_evaluation_loads_no_code_from_the_folder_or_the_path_of_the_caller(tmp_path, monkeypatch):
    stray, run = tmp_path / "stray", tmp_path / "run"
    (stray / "tracecad/sim").mkdir(parents=True)
    run.mkdir()
    for name in ("tracecad/__init__.py", "tracecad/sim/__init__.py", "tracecad/sim/apart.py", "numpy.py", "json.py", "runpy.py"):
        (stray / name).write_text("raise SystemExit('code of another folder')")
    monkeypatch.setattr(metered, "APART_NUMBERS", 0)
    monkeypatch.setenv("PYTHONPATH", str(stray))
    monkeypatch.chdir(stray)
    expected = service.run(filter_design(), {})
    assert service.run(filter_design(), {}, Allowed(run)) == expected


@pytest.mark.parametrize("module", ["tracecad.sim.apart", "tracecad.sim.parasitics.board_check"])
def test_a_module_started_apart_is_that_of_this_package(tmp_path, monkeypatch, module):
    monkeypatch.chdir(tmp_path)
    [*command, name] = own_code.module_command(module)
    look = f"import sys, {name}; print(sys.modules[{name!r}].__file__, sys.path)"
    (tmp_path / "tracecad.py").write_text("")
    found = subprocess.run([*command[:3], command[3].replace("runpy.run_module", look + " #"), *command[4:], name], capture_output=True, text=True, check=True)
    assert found.stdout.startswith(str(ROOT / module.replace(".", "/")) + ".py")
    assert str(tmp_path) not in found.stdout


NO_ROOM = OSError(errno.ENOSPC, "No space left on device")


def test_a_full_disk_ends_a_run_that_has_not_begun(tmp_path, monkeypatch):
    monkeypatch.setattr(metered.tempfile, "TemporaryDirectory", Mock(side_effect=NO_ROOM))
    with pytest.raises(Ended) as ended:
        service.run(filter_design(), {}, Allowed(tmp_path))
    assert ended.value.code == "DISK"


@pytest.mark.parametrize("name", ["circuit.cir", "record.json"])
def test_a_file_that_does_not_fit_ends_the_run_as_the_disk(tmp_path, monkeypatch, name):
    refuse_to_write(monkeypatch, name)
    with pytest.raises(Ended) as ended:
        service.run(*CASES["tran"](), Allowed(tmp_path), record=True)
    assert ended.value.code == "DISK"
    assert list(tmp_path.iterdir()) == []


def refuse_to_write(monkeypatch, name: str) -> None:
    write = Path.write_text

    def write_text(path, *arguments, **options):
        if path.name == name:
            path.touch()
            raise NO_ROOM
        return write(path, *arguments, **options)

    monkeypatch.setattr(Path, "write_text", write_text)


def test_no_room_for_the_proof_costs_the_record_and_not_the_report(tmp_path, monkeypatch):
    design, settings = CASES["tran"]()
    refuse_to_write(monkeypatch, "record.json.new")
    assert service.run(design, settings, Allowed(tmp_path), record=True) == service.run(design, settings)
    assert [path.name for path in tmp_path.iterdir()] == ["record.json"]
    assert "The disk had no room" in json.loads((tmp_path / "record.json").read_text())["missing"]


def test_another_fault_of_the_disk_is_not_called_full(tmp_path):
    with pytest.raises(FileNotFoundError):
        service.run(filter_design(), {}, Allowed(tmp_path / "missing"))


@pytest.mark.parametrize("how", [signal.SIGKILL, signal.SIGTERM, signal.SIGSEGV])
def test_a_solver_that_is_ended_from_outside_says_nothing_about_the_circuit(tmp_path, started, how):
    ended = []

    def on_tick(reached, can_pause):
        if not ended and reached and 0.1 < reached.share < 1:
            ended.append(os.kill(solver_of(started[0]), how))
        return True

    with pytest.raises(Broken):
        service.run(filter_design(1_000_000), {}, Allowed(tmp_path, on_tick))
    assert ended


def test_an_imported_model_whose_solver_is_ended_from_outside_is_no_finding(isolated_run):
    with pytest.raises(Broken):
        isolated_run(code=128 + signal.SIGSEGV)


@pytest.mark.parametrize("ends", ["deck", "input", "solver"])
def test_the_container_ends_with_its_solver_or_its_owner(tmp_path, ends):
    """The script of the container, run here with a stand-in for the solver."""
    solver = tmp_path / "ngspice"
    solver.write_text(f"""#!{sys.executable}
import os, sys, time
from pathlib import Path
root = Path({str(tmp_path)!r})
(root / "read").write_bytes(sys.stdin.buffer.read())
if {ends!r} != "solver":
    (root / "pid.tmp").write_text(str(os.getpid()))
    os.replace(root / "pid.tmp", root / "pid")
print("began", flush=True)
{"sys.exit(3)" if ends == "solver" else "time.sleep(60)"}
""")
    solver.chmod(0o755)
    script = isolated._WATCHED.replace("/tmp/deck", str(tmp_path / "deck"))
    shell = subprocess.Popen(["sh", "-c", script, "sh", "5"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True,
                             env={"PATH": f"{tmp_path}:{os.defpath}"})
    try:
        shell.stdin.write(b"deck\n" if ends != "deck" else b"de")
        shell.stdin.flush()
        if ends == "deck":
            shell.stdin.close()
        else:
            assert bounded_line(shell.stdout) == b"began\n"
        if ends == "input":
            assert shell.poll() is None
            shell.stdin.close()
        assert shell.wait(30) == (3 if ends == "solver" else 128 + signal.SIGKILL)
        assert ends == "deck" or (tmp_path / "read").read_text() == "deck\n"
        if ends == "input":
            pid = (tmp_path / "pid").read_text().strip()
            assert subprocess.run(["ps", "-p", pid], capture_output=True, check=False).returncode == 1
    finally:
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(shell.pid, signal.SIGKILL)
        shell.wait()


def test_checks_with_many_changes_need_no_memory_for_them(tmp_path):
    names, rows = ["time", "v(0)", "v(1)", "v(2)"], 60_000
    # The random samples of `evaluation_peak` cross these thresholds at every third step.
    metrics = {"below_while_enabled": {"threshold": 0.5, "reference_threshold": 0.5}, "delay": {"threshold": 0.5}, "frequency": {"threshold": 0.5},
               "longest_above": {"threshold": 0.5}, "duration_below": {"threshold": 0.5}, "settling_time": {"threshold": 0.1},
               "rise_time": {}}
    plain = evaluation_peak(tmp_path, rows, names, {"gain": {}})
    assert evaluation_peak(tmp_path, rows, names, metrics) < plain * 1.02


def test_the_window_of_a_check_takes_no_more_than_its_samples():
    x = array("d", range(1000))
    first, second = bench._window(x, x, {"start": 10.5, "stop": 900.5})
    for column in (first, second):
        assert column == array("d", [10.5, *range(11, 901), 900.5])
        assert sys.getsizeof(column) == sys.getsizeof(array("d")) + 8 * len(column)


def test_a_message_behind_a_place_counts_as_on_the_plain_path():
    place = b" Reference value :  1.00000e-03\r"
    for printed in (place + b"Error: later\n", place * 3 + b"Error: later\n", b"\n" + place + b"\nError: later\n", b"Error: first\n" + place):
        for size in (1, 7, len(printed)):
            messages = pipe.Messages(ngspice.PATTERNS)
            for start in range(0, len(printed), size):
                messages.feed(printed[start:start + size])
            messages.finish()
            assert ("failure" in messages.found) == bool(ngspice.FAILURE_DIAGNOSTIC.search(printed)), (printed, size)


def test_a_record_has_room_for_any_number_of_rows(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rows = pipe.Rows(0.0, ["v(a)"], 1 << 20)
    rows.feed(plot_header(["time", "v(a)"]) + np.arange(4, dtype="<f8").tobytes())
    rows.seen = rows.kept = 123_456_789_012
    rows.feed(b"123456789012")
    assert rows.finish()
    header = (tmp_path / "record.raw").read_bytes().partition(b"Binary:")[0].decode()
    assert [line.rstrip() for line in header.splitlines()][2:5] == ["No. Variables: 2", "No. Points: 123456789012", "Variables:"]


def test_a_small_machine_runs_what_is_evaluated_in_place(tmp_path):
    small = Allowed(tmp_path, memory_bytes=evaluation.BASE_BYTES)
    assert service.run(filter_design(), {}, small) == service.run(filter_design(), {})
    with pytest.raises(Ended) as ended:
        service.run(filter_design(1_000_000), {}, small)
    assert (ended.value.code, ended.value.room_samples) == ("MEMORY", metered.APART_NUMBERS // 2)


def test_control_groups_that_cannot_be_read_count_as_a_small_container_and_are_named_once(monkeypatch, caplog):
    def unreadable(*_):
        raise ValueError("no mount for cgroup membership")

    monkeypatch.setattr(host.sys, "platform", "linux")
    monkeypatch.setattr(host, "_host_memory_bytes", lambda: 8 * GIB)
    monkeypatch.setattr(host, "_memory_limits", unreadable)
    host._warn_once.cache_clear()
    for _ in range(3):
        assert host.container_memory_bytes() == host.memory_bytes() == 2 * GIB
    [record] = caplog.records
    assert "no mount for cgroup membership" in record.message


@pytest.mark.parametrize("own_limit, expected", [("536870912", GIB // 2), ("4294967296", 2 * GIB), ("max", 2 * GIB)])
def test_a_limit_that_was_read_counts_although_a_group_above_cannot_be_read(tmp_path, monkeypatch, own_limit, expected):
    above, own = tmp_path, tmp_path / "own"

    def control(path):
        if path.parent == above:
            raise PermissionError("denied")
        return own_limit

    monkeypatch.setattr(host.sys, "platform", "linux")
    monkeypatch.setattr(host, "_host_memory_bytes", lambda: 8 * GIB)
    monkeypatch.setattr(host, "_cgroup_chains", lambda _: [host._CgroupChain("v2", (above, own))])
    monkeypatch.setattr(host, "_control", control)
    assert host.container_memory_bytes() == host.memory_bytes() == expected


def test_a_worker_of_a_study_loads_nothing_that_only_long_runs_need():
    """A study starts hundreds of workers, so what each one loads takes longer than its cases."""
    loaded = "import sys, tracecad.sim.study.testbench; print({'numpy', 'tracecad.sim.metered'} & set(sys.modules))"
    answer = subprocess.run([sys.executable, "-c", loaded], cwd=ROOT, capture_output=True, text=True, check=True)
    assert answer.stdout.strip() == "set()"
