"""A worker crew stays alive across batches of one study and leaves nothing behind."""

import gc
import hashlib
import json
import multiprocessing
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tracemalloc
from contextlib import closing
from functools import partial
from pathlib import Path

import pytest

from tracecad.sim import supervision
from tracecad.sim.matrix import (
    Case,
    Unavailable,
    evaluate_cases,
    matrix_crew,
    solve_case,
    solver_build,
)
from tracecad.sim.study import engine
from tracecad.sim.study.engine import Execution, Problem, run_study
from tracecad.sim.study.verdict import Objective
from tracecad.sim.study_contracts import Plan
from tracecad.sim.supervision import Crew, supervise

requires_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
ROOT = Path(__file__).resolve().parents[1]
WAIT_LIMIT_S = 60.0
PROVENANCE = {"solver": "probe-1"}


def ended(pid: int, limit_s: float = WAIT_LIMIT_S) -> bool:
    deadline = time.monotonic() + limit_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.02)
    return False


def collected(pid: int, limit_s: float = WAIT_LIMIT_S) -> bool:
    """True once this process has collected its child `pid`. Before that, a killed worker can still look alive."""
    deadline = time.monotonic() + limit_s
    while time.monotonic() < deadline:
        if pid not in {child.pid for child in multiprocessing.active_children()}:
            return True
        time.sleep(0.02)
    return False


def gone(path: Path, limit_s: float = WAIT_LIMIT_S) -> bool:
    deadline = time.monotonic() + limit_s
    while time.monotonic() < deadline:
        if not path.exists():
            return True
        time.sleep(0.02)
    return False


def read_when_written(note: Path, limit_s: float = WAIT_LIMIT_S) -> dict:
    deadline = time.monotonic() + limit_s
    while time.monotonic() < deadline:
        if note.exists() and (text := note.read_text()):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                pass
        time.sleep(0.02)
    raise AssertionError(f"{note} was never written")


def worker_facts(item: dict) -> dict:
    if note := item.get("note"):
        Path(note).write_text(json.dumps({"worker": os.getpid(), "scratch": tempfile.gettempdir()}))
    if wait_for := item.get("wait_for"):
        peer = Path(wait_for)
        deadline = time.monotonic() + WAIT_LIMIT_S / 2
        while not peer.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    return {"item": item["x"], "worker": os.getpid(), "scratch": tempfile.gettempdir()}


def evaluate_probe(case: Case):
    if note := case.axes.get("note"):
        Path(note).write_text(json.dumps({"worker": os.getpid(), "scratch": tempfile.gettempdir()}))
    if case.axes.get("mode") == "killed":
        os.kill(os.getpid(), signal.SIGKILL)
    value = float(case.axes.get("x", 1.0))
    return {"out": value, "worker": float(os.getpid())}, (), {
        **PROVENANCE, "compiled_sha256": f"{case.id}:{value}",
    }


def endless_or_quick(case: Case):
    if warm_note := case.axes.get("warm_note"):
        Path(warm_note).write_text(json.dumps({"worker": os.getpid(), "scratch": tempfile.gettempdir()}))
    if wait_for := case.axes.get("wait_for"):
        peer = Path(wait_for)
        deadline = time.monotonic() + WAIT_LIMIT_S / 2
        while not peer.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    if "note" not in case.axes:
        value = float(case.axes.get("x", 1.0))
        return {"out": value, "worker": float(os.getpid())}, (), PROVENANCE
    folder = Path(tempfile.mkdtemp())
    deck = folder / "endless.cir"
    deck.write_text("endless\nV1 a 0 sin(0 1 1k)\nR1 a b 1k\nC1 b 0 1u\n.print tran v(b)\n.tran 1u 1000 999 1u\n.end\n")
    solver = subprocess.Popen(
        [shutil.which("ngspice"), "-b", str(deck)],
        cwd=folder, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    Path(case.axes["note"]).write_text(json.dumps({
        "solver": solver.pid, "worker": os.getpid(),
        "solver_scratch": str(folder), "worker_scratch": tempfile.gettempdir(),
    }))
    solver.wait()
    return {"out": 0.0, "worker": float(os.getpid())}, (), PROVENANCE


def _open_descriptor_count() -> int:
    for folder in ("/proc/self/fd", "/dev/fd"):
        if os.path.isdir(folder):
            try:
                # Subtract the directory stream opened by listdir itself.
                return max(0, len(os.listdir(folder)) - 1)
            except OSError:
                pass
    soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
    upper = min(soft if soft > 0 else 4096, 4096)
    count = 0
    for fd in range(upper):
        try:
            os.fstat(fd)
        except OSError:
            continue
        count += 1
    return count


def solve_divider_and_measure_worker(case: Case):
    if not tracemalloc.is_tracing():
        tracemalloc.start()
    ratio = float(case.axes["top_ohm"])
    design = {
        "components": [
            {"ref": "R1", "value": f"{ratio}ohm", "pins": {"1": "IN", "2": "OUT"}},
            {"ref": "R2", "value": "1000ohm", "pins": {"1": "OUT", "2": "GND"}},
        ],
        "simulation_spec": {
            "version": 1,
            "ground": "GND",
            "requirements": {"divider": "Output stays near half the input"},
            "bindings": {
                "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
                "R2": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
            },
            "testbenches": [{
                "id": "dc-point",
                "analysis": "op",
                "sources": [{"id": "vin", "net": "IN", "kind": "dc", "value": 5.0}],
                "probes": [{"id": "vout", "kind": "voltage", "net": "OUT"}],
                "assertions": [{"id": "out", "requirement": "divider", "probe": "vout", "metric": "last", "minimum": 1.0}],
            }],
        },
    }
    metrics, findings, provenance = solve_case(design, {"bench": "dc-point"})
    gc.collect()
    current_bytes, _ = tracemalloc.get_traced_memory()
    rss = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return (
        {
            **metrics,
            "worker": float(os.getpid()),
            "open_fds": float(_open_descriptor_count()),
            "heap_bytes": float(current_bytes),
            "max_rss": rss,
        },
        findings,
        provenance,
    )


class NotTransferable(str):
    def __reduce_ex__(self, _protocol):
        raise TypeError("cannot send this item")


@pytest.fixture(autouse=True)
def reap_stray_children():
    before = set(multiprocessing.active_children())
    yield
    for child in set(multiprocessing.active_children()) - before:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            child.kill()
        child.join(timeout=WAIT_LIMIT_S)


def test_crew_starts_workers_on_demand_reuses_them_and_ends_them_on_close(tmp_path):
    before_children = {child.pid for child in multiprocessing.active_children()}
    crew = Crew(worker_facts, workers=3, timeout_s=WAIT_LIMIT_S)
    try:
        assert {child.pid for child in multiprocessing.active_children()} == before_children
        assert list(crew.run(())) == []
        assert {child.pid for child in multiprocessing.active_children()} == before_children

        [first] = list(crew.run([{"x": 1}]))
        assert len({child.pid for child in multiprocessing.active_children()} - before_children) == 1
        [second] = list(crew.run([{"x": 2}]))
        assert first.reply["worker"] == second.reply["worker"]

        note_a, note_b = tmp_path / "a.json", tmp_path / "b.json"
        pair = list(crew.run([
            {"x": 3, "note": str(note_a), "wait_for": str(note_b)},
            {"x": 4, "note": str(note_b), "wait_for": str(note_a)},
        ]))
        workers = {ending.reply["worker"] for ending in pair}
        scratches = [Path(ending.reply["scratch"]) for ending in pair]
        assert len(workers) == 2 and first.reply["worker"] in workers
        assert all(path.is_dir() for path in scratches)
    finally:
        crew.close()

    assert not ({child.pid for child in multiprocessing.active_children()} - before_children)
    assert all(ended(pid) for pid in workers)
    assert all(gone(path) for path in scratches)
    with pytest.raises(RuntimeError, match="closed"):
        list(crew.run([{"x": 5}]))


def test_study_keeps_one_crew_across_all_stages_and_closes_it():
    before_children = {child.pid for child in multiprocessing.active_children()}
    plan = Plan.model_validate({
        "parameters": [
            {"id": "x", "low": -1.0, "nominal": 0.0, "high": 1.0, "unit": "V", "provenance": "assumption", "source": "test"},
            {"id": "y", "low": -1.0, "nominal": 0.0, "high": 1.0, "unit": "V", "provenance": "assumption", "source": "test"},
        ],
        "one_at_a_time": {},
        "extremes": {},
        "search": {"max_runs": 12, "starts": 1},
    })
    problem = Problem("crew-reuse", plan, (Objective("out", "minimum", -5.0),), evaluate_probe, refinable=True)
    report = run_study(problem, Execution(workers=2, timeout_s=WAIT_LIMIT_S))
    assert report.status == "pass"
    stages = {record.stage for record in report.records}
    assert {"nominal", "one-at-a-time", "extremes", "search", "attribution", "refinement"} <= stages
    pids = {int(record.result.metrics["worker"]) for record in report.records}
    assert 1 <= len(pids) <= 2
    assert os.getpid() not in pids
    assert not ({child.pid for child in multiprocessing.active_children()} - before_children)
    assert all(ended(pid) for pid in pids)


def test_study_that_ends_with_an_exception_leaves_no_worker(monkeypatch):
    before_children = {child.pid for child in multiprocessing.active_children()}
    workers = []

    def interrupted(crew, cases):
        workers.extend(int(result.metrics["worker"]) for result in evaluate_cases(crew, cases))
        raise KeyboardInterrupt

    monkeypatch.setattr(engine, "evaluate_cases", interrupted)
    plan = Plan.model_validate({
        "parameters": [{"id": "x", "low": 0.0, "nominal": 1.0, "high": 2.0, "unit": "V", "provenance": "assumption", "source": "test"}],
        "one_at_a_time": {},
    })
    with pytest.raises(KeyboardInterrupt):
        run_study(Problem("interrupted", plan, (Objective("out", "minimum", 0.0),), evaluate_probe), Execution(timeout_s=WAIT_LIMIT_S))
    assert len(workers) == 1 and ended(workers[0])
    assert not ({child.pid for child in multiprocessing.active_children()} - before_children)


def bound_probe(_extra: object, case: Case):
    return evaluate_probe(case)


def test_study_still_refuses_an_evaluator_that_matrix_identity_cannot_identify():
    plan = Plan.model_validate({
        "parameters": [{"id": "x", "low": 0.0, "nominal": 1.0, "high": 2.0, "unit": "V", "provenance": "assumption", "source": "test"}],
        "one_at_a_time": {},
    })
    captured = 1.0
    closure = Problem("closure", plan, (Objective("out", "minimum", 0.0),), lambda case: ({"out": captured}, (), PROVENANCE))
    with pytest.raises(ValueError, match="function"):
        run_study(closure, Execution(workers=1, timeout_s=WAIT_LIMIT_S))

    unidentified_tuple = Problem("tuple-bound", plan, (Objective("out", "minimum", 0.0),), partial(bound_probe, (1, 2)))
    with pytest.raises(ValueError, match="bound"):
        run_study(unidentified_tuple, Execution(workers=1, timeout_s=WAIT_LIMIT_S))


def test_dead_idle_worker_is_replaced_while_worker_dying_during_case_fails_it(tmp_path):
    note = tmp_path / "first.json"
    with matrix_crew(evaluate_probe, workers=1, timeout_s=WAIT_LIMIT_S) as crew:
        [first] = evaluate_cases(crew, [Case("first", {"x": 2.0, "note": str(note)})])
        assert first.status == "pass"
        recorded = json.loads(note.read_text())
        first_pid, first_scratch = recorded["worker"], Path(recorded["scratch"])
        os.kill(first_pid, signal.SIGKILL)
        assert collected(first_pid)

        [second] = evaluate_cases(crew, [Case("second", {"x": 3.0})])
        assert second.status == "pass", second.findings
        second_pid = int(second.metrics["worker"])
        assert second_pid != first_pid
        assert ended(first_pid) and gone(first_scratch)

        [crashed] = evaluate_cases(crew, [Case("crash", {"mode": "killed"})])
        assert crashed.status == "error"
        assert "SIGKILL" in crashed.findings[0]

        [fourth] = evaluate_cases(crew, [Case("fourth", {"x": 4.0})])
        assert fourth.status == "pass"
        fourth_pid = int(fourth.metrics["worker"])
        assert fourth_pid != second_pid
    assert ended(fourth_pid)


def test_worker_that_dies_idle_within_a_batch_is_replaced():
    with closing(supervise(worker_facts, [{"x": 1}, {"x": 2}], 1, WAIT_LIMIT_S)) as endings:
        first = next(endings)
        os.kill(first.reply["worker"], signal.SIGKILL)
        assert collected(first.reply["worker"])
        second = next(endings)
    assert second.failure is None, second.reason
    assert second.reply["item"] == 2 and second.reply["worker"] != first.reply["worker"]


def test_crew_refuses_a_second_batch_while_one_runs():
    with Crew(worker_facts, workers=1, timeout_s=WAIT_LIMIT_S) as crew, closing(crew.run([{"x": 1}, {"x": 2}])) as batch:
        assert next(batch).reply["item"] == 1
        with pytest.raises(RuntimeError, match="already running"):
            next(crew.run([{"x": 3}]))
        assert [ending.reply["item"] for ending in batch] == [2]


def test_crew_refuses_another_batch_after_an_interrupted_clean_up(tmp_path, monkeypatch):
    before_children = {child.pid for child in multiprocessing.active_children()}
    end_group, interrupts = os.killpg, [KeyboardInterrupt]

    def interrupted_once(group, number):
        if interrupts:
            raise interrupts.pop()
        end_group(group, number)

    with Crew(worker_facts, workers=2, timeout_s=WAIT_LIMIT_S) as crew:
        batch = crew.run([{"x": 1}, {"x": 2, "wait_for": str(tmp_path / "never")}])
        assert next(batch).reply["item"] == 1
        monkeypatch.setattr(os, "killpg", interrupted_once)
        with pytest.raises(KeyboardInterrupt):
            batch.close()
        with pytest.raises(RuntimeError, match="already running"):
            next(crew.run([{"x": 3}]))
    assert not ({child.pid for child in multiprocessing.active_children()} - before_children)


def test_crew_that_is_closed_within_a_batch_starts_nothing_more():
    before_children = {child.pid for child in multiprocessing.active_children()}
    crew = Crew(worker_facts, workers=1, timeout_s=WAIT_LIMIT_S)
    batch = crew.run([{"x": 1}, {"x": 2}])
    next(batch)
    crew.close()
    with pytest.raises(RuntimeError, match="closed"):
        next(batch)
    assert not ({child.pid for child in multiprocessing.active_children()} - before_children)


@pytest.mark.parametrize("when", ["idle", "mid-batch"])
def test_killed_coordinator_leaves_no_idle_or_busy_worker_solver_or_scratch(tmp_path, when):
    if when == "mid-batch" and not shutil.which("ngspice"):
        pytest.skip("requires ngspice")
    note_a, note_b = tmp_path / "a.json", tmp_path / "b.json"
    ready, busy_note = tmp_path / "ready.json", tmp_path / "busy.json"
    script = tmp_path / "coordinator.py"
    script.write_text(
        "import json, time\n"
        "from pathlib import Path\n"
        "from tracecad.sim.matrix import Case, evaluate_cases, matrix_crew\n"
        "from test_sim_supervision import endless_or_quick, worker_facts\n"
        "from tracecad.sim.supervision import Crew\n"
        "if __name__ == '__main__':\n"
        f"    when = {when!r}\n"
        "    if when == 'idle':\n"
        f"        with Crew(worker_facts, workers=2, timeout_s={WAIT_LIMIT_S}) as crew:\n"
        f"            list(crew.run([{{'x': 1, 'note': {str(note_a)!r}, 'wait_for': {str(note_b)!r}}},\n"
        f"                           {{'x': 2, 'note': {str(note_b)!r}, 'wait_for': {str(note_a)!r}}}]))\n"
        f"            Path({str(ready)!r}).write_text(json.dumps({{'state': 'idle'}}))\n"
        "            time.sleep(300)\n"
        "    else:\n"
        f"        with matrix_crew(endless_or_quick, workers=2, timeout_s={WAIT_LIMIT_S}) as crew:\n"
        f"            evaluate_cases(crew, [Case('w1', {{'warm_note': {str(note_a)!r}, 'wait_for': {str(note_b)!r}}}),\n"
        f"                                  Case('w2', {{'warm_note': {str(note_b)!r}, 'wait_for': {str(note_a)!r}}})])\n"
        f"            Path({str(ready)!r}).write_text(json.dumps({{'workers_warmed': True}}))\n"
        f"            evaluate_cases(crew, [Case('endless', {{'note': {str(busy_note)!r}}})])\n"
    )
    env = {**os.environ, "PYTHONPATH": f"{ROOT}:{ROOT / 'tests'}"}
    coordinator = subprocess.Popen([sys.executable, str(script)], env=env)
    try:
        read_when_written(ready)
        first, second = read_when_written(note_a), read_when_written(note_b)
        if when == "idle":
            pids = [first["worker"], second["worker"]]
            scratches = [Path(first["scratch"]), Path(second["scratch"])]
        else:
            started = read_when_written(busy_note)
            pids = [first["worker"], second["worker"], started["worker"], started["solver"]]
            scratches = [
                Path(first["scratch"]), Path(second["scratch"]),
                Path(started["solver_scratch"]), Path(started["worker_scratch"]),
            ]
    finally:
        coordinator.kill()
        coordinator.wait(timeout=WAIT_LIMIT_S)

    assert all(ended(pid) for pid in pids)
    assert all(gone(path) for path in scratches)


@requires_ngspice
def test_abandoned_batch_ends_busy_worker_and_carries_no_case_into_next_batch(tmp_path):
    busy_note = tmp_path / "busy.json"
    cases = [Case("old-endless", {"note": str(busy_note)}), Case("quick", {"x": 7.0})]
    with matrix_crew(endless_or_quick, workers=2, timeout_s=WAIT_LIMIT_S) as crew:
        with pytest.raises(KeyboardInterrupt), closing(crew.run(cases)) as endings:
            quick = next(endings)
            read_when_written(busy_note)
            raise KeyboardInterrupt
        assert quick.item.id == "quick"
        _, metrics, *_ = quick.reply
        quick_pid = int(metrics["worker"])
        busy = json.loads(busy_note.read_text())
        assert busy["worker"] not in {child.pid for child in multiprocessing.active_children()}
        assert ended(busy["solver"]) and ended(busy["worker"])
        assert gone(Path(busy["solver_scratch"])) and gone(Path(busy["worker_scratch"]))

        [fresh] = evaluate_cases(crew, [Case("fresh", {"x": 9.0})])
        assert fresh.status == "pass" and fresh.case.id == "fresh"
        assert fresh.metrics == {"out": 9.0, "worker": quick_pid}
    assert ended(quick_pid)


@requires_ngspice
def test_timed_out_case_ends_only_its_own_worker_and_keeps_siblings(tmp_path, monkeypatch):
    # A coordinator that stood still must still hear from the worker that its case overran.
    monkeypatch.setattr(supervision, "_GUARD_GRACE_S", WAIT_LIMIT_S)
    busy_note = tmp_path / "timed_out.json"
    with matrix_crew(endless_or_quick, workers=2, timeout_s=8.0) as crew:
        overrun, in_time = evaluate_cases(crew, [Case("overrun", {"note": str(busy_note)}), Case("in-time", {"x": 5.0})])
        assert (overrun.status, in_time.status) == ("timeout", "pass")
        survivor_pid = int(in_time.metrics["worker"])
        left = json.loads(busy_note.read_text())
        assert left["worker"] != survivor_pid
        assert ended(left["solver"]) and ended(left["worker"])
        assert gone(Path(left["solver_scratch"])) and gone(Path(left["worker_scratch"]))

        [following] = evaluate_cases(crew, [Case("next", {"x": 11.0})])
        assert following.status == "pass"
        assert int(following.metrics["worker"]) == survivor_pid
    assert ended(survivor_pid)


def test_unpicklable_item_leaves_no_worker_or_scratch_in_retained_traceback(tmp_path, monkeypatch):
    before_children = {child.pid for child in multiprocessing.active_children()}
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with pytest.raises(TypeError, match="cannot send this item") as fresh_error:
        list(supervise(worker_facts, [{"x": NotTransferable("x")}], 1, WAIT_LIMIT_S))
    assert fresh_error.value.__traceback__ is not None
    assert not ({child.pid for child in multiprocessing.active_children()} - before_children)
    assert not list(tmp_path.glob("trace-matrix-*"))

    note = tmp_path / "warm.json"
    with Crew(worker_facts, workers=1, timeout_s=WAIT_LIMIT_S) as crew:
        [warm] = list(crew.run([{"x": 1, "note": str(note)}]))
        warm_pid, warm_scratch = warm.reply["worker"], Path(warm.reply["scratch"])
        with pytest.raises(TypeError, match="cannot send this item") as warm_error, closing(
            crew.run([{"x": NotTransferable("x")}])
        ) as endings:
            list(endings)
        assert warm_error.value.__traceback__ is not None
        assert ended(warm_pid)
        assert gone(warm_scratch)
        assert not ({child.pid for child in multiprocessing.active_children()} - before_children)


@requires_ngspice
def test_worker_open_files_and_memory_do_not_grow_over_200_cases():
    with matrix_crew(solve_divider_and_measure_worker, workers=1, timeout_s=WAIT_LIMIT_S) as crew:
        results = []
        for batch in range(20):
            cases = [
                Case(f"b{batch:02d}-c{index:02d}", {"top_ohm": 900.0 + batch * 10.0 + index})
                for index in range(10)
            ]
            results.extend(evaluate_cases(crew, cases))

    assert len(results) == 200
    assert {result.status for result in results} == {"pass"}
    assert len({int(result.metrics["worker"]) for result in results}) == 1
    warm = results[19].metrics
    last = results[-1].metrics
    assert last["open_fds"] <= warm["open_fds"]
    # Live Python allocations after GC and resident memory stay bounded across 180 further ngspice solves.
    assert last["heap_bytes"] - warm["heap_bytes"] < 256 * 1024
    # ru_maxrss is bytes on macOS and KiB on Linux; allow at most 8 MiB of allocator fragmentation after 20 solves.
    rss_unit = 1 if sys.platform == "darwin" else 1024
    assert (last["max_rss"] - warm["max_rss"]) * rss_unit < 8 * 1024 * 1024


def test_solver_build_reads_unchanged_file_once_and_rehashes_when_changed_or_replaced(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    solver = tmp_path / "ngspice"
    first_bytes = b"#!/bin/sh\necho build-one\n"
    solver.write_bytes(first_bytes)
    solver.chmod(0o755)
    first_inode = solver.stat().st_ino

    reads = 0
    real_read_bytes = Path.read_bytes

    def counting_read_bytes(self: Path) -> bytes:
        nonlocal reads
        if self == solver:
            reads += 1
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)

    first_digest = hashlib.sha256(first_bytes).hexdigest()
    assert solver_build() == solver_build() == solver_build() == first_digest
    assert reads == 1

    # Changed in place with the same length and same inode.
    in_place_bytes = b"#!/bin/sh\necho build-two\n"
    assert len(in_place_bytes) == len(first_bytes)
    stamp = solver.stat().st_mtime_ns + 1_000_000
    with solver.open("r+b") as handle:
        handle.write(in_place_bytes)
    os.utime(solver, ns=(stamp, stamp))
    assert solver.stat().st_ino == first_inode
    in_place_digest = hashlib.sha256(in_place_bytes).hexdigest()
    assert solver_build() == solver_build() == in_place_digest
    assert reads == 2

    # Changed in place by length alone while mtime stays put.
    grown_bytes = in_place_bytes + b"# extra\n"
    with solver.open("ab") as handle:
        handle.write(b"# extra\n")
    os.utime(solver, ns=(stamp, stamp))
    assert solver.stat().st_ino == first_inode
    grown_digest = hashlib.sha256(grown_bytes).hexdigest()
    assert solver_build() == solver_build() == grown_digest
    assert reads == 3

    # Replaced atomically by another file of identical size and mtime.
    replacement = tmp_path / "ngspice.next"
    replaced_bytes = b"#!/bin/sh\necho build-six\n# extra\n"
    assert len(replaced_bytes) == len(grown_bytes)
    replacement.write_bytes(replaced_bytes)
    replacement.chmod(0o755)
    os.utime(replacement, ns=(stamp, stamp))
    replacement.replace(solver)
    assert solver.stat().st_ino != first_inode
    replaced_digest = hashlib.sha256(replaced_bytes).hexdigest()
    assert solver_build() == solver_build() == replaced_digest
    assert reads == 4


def test_solver_build_refuses_an_executable_that_changes_while_being_hashed(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    solver = tmp_path / "ngspice"
    replacement = tmp_path / "ngspice.next"
    solver.write_bytes(b"#!/bin/sh\necho old\n")
    solver.chmod(0o755)
    next_bytes = b"#!/bin/sh\necho new-version\n"
    replacement.write_bytes(next_bytes)
    replacement.chmod(0o755)

    real_read_bytes = Path.read_bytes
    swapped = False

    def racing_read_bytes(self: Path) -> bytes:
        nonlocal swapped
        data = real_read_bytes(self)
        if self == solver and not swapped:
            swapped = True
            replacement.replace(solver)
        return data

    monkeypatch.setattr(Path, "read_bytes", racing_read_bytes)
    with pytest.raises(Unavailable, match="ngspice changed"):
        solver_build()
    assert solver_build() == hashlib.sha256(next_bytes).hexdigest()


@requires_ngspice
def test_solve_case_records_version_and_digest_while_reading_unchanged_ngspice_once():
    executable = Path(shutil.which("ngspice"))
    expected_digest = hashlib.sha256(executable.read_bytes()).hexdigest()
    probe = (
        "import json, shutil\n"
        "from pathlib import Path\n"
        "from tracecad.sim.matrix import solve_case\n"
        "exe = Path(shutil.which('ngspice'))\n"
        "reads = 0\n"
        "orig = Path.read_bytes\n"
        "def spy(self):\n"
        "    global reads\n"
        "    if self == exe:\n"
        "        reads += 1\n"
        "    return orig(self)\n"
        "Path.read_bytes = spy\n"
        "design = {\n"
        "    'components': [\n"
        "        {'ref': 'R1', 'value': '1k', 'pins': {'1': 'IN', '2': 'OUT'}},\n"
        "        {'ref': 'R2', 'value': '1k', 'pins': {'1': 'OUT', '2': 'GND'}},\n"
        "    ],\n"
        "    'simulation_spec': {\n"
        "        'version': 1, 'ground': 'GND', 'requirements': {'r': 'divider'},\n"
        "        'bindings': {'R1': {'model': 'resistor', 'pin_map': {'p': '1', 'n': '2'}},\n"
        "                     'R2': {'model': 'resistor', 'pin_map': {'p': '1', 'n': '2'}}},\n"
        "        'testbenches': [{\n"
        "            'id': 'op', 'analysis': 'op',\n"
        "            'sources': [{'id': 'v', 'net': 'IN', 'kind': 'dc', 'value': 4.0}],\n"
        "            'probes': [{'id': 'out', 'kind': 'voltage', 'net': 'OUT'}],\n"
        "            'assertions': [{'id': 'half', 'requirement': 'r', 'probe': 'out', 'metric': 'last', 'minimum': 1.0}],\n"
        "        }],\n"
        "    },\n"
        "}\n"
        "solvers = [solve_case(design, {'bench': 'op'})[2]['solver'] for _ in range(3)]\n"
        "print(json.dumps({'reads': reads, 'solvers': solvers}))\n"
    )
    out = json.loads(subprocess.check_output(
        [sys.executable, "-c", probe],
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        text=True,
    ))
    assert out["reads"] == 1
    assert len(set(out["solvers"])) == 1
    version, digest = out["solvers"][0].split()
    assert version.startswith("ngspice-") and digest == expected_digest

