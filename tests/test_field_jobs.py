"""Automatic field calculations after Lab runs: order, states, storage and access. The physics is replaced."""

import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import field_calculation
import numpy as np
import pytest
from fastapi.testclient import TestClient
from lab_submit import run_report

from tracecad import engine, field_jobs, field_store, field_traces, lab, lab_results
from tracecad.api import create_app
from tracecad.cli import example
from tracecad.firmware import execution
from tracecad.firmware import kisi as kisi_program
from tracecad.jobs import Jobs
from tracecad.sim import host
from tracecad.sim.backends import ngspice
from tracecad.store import Store

ROOT = Path(__file__).resolve().parents[1]
NAME = "plane-feed"
FOUR_LAYERS = {
    "layers": {"F.Cu": [0.0, 0.035], "In1.Cu": [0.235, 0.0175], "In2.Cu": [1.3, 0.0175], "B.Cu": [1.565, 0.035]},
    "resistivity_ohm_m": 1.72e-8, "temperature_c": 20.0, "via_plating_mm": 0.025, "relative_uncertainty": 0.1,
    "permittivity": [4.4, 4.4, 4.4]}
CHILD = (sys.executable, str(ROOT / "tests/field_calculation.py"))


def feed_design() -> dict:
    return {**json.loads((ROOT / "examples/interconnect/plane-feed/design.json").read_text()), "name": NAME}


def report(number: int = 0, bench: str = "load-step", **values) -> dict:
    return {"status": "simulated", "engine": "test", "axis": "ms", "x": [number], "traces": [], "checks": [],
            "settings": {"bench": bench, "corner": "nominal"}, "waveform_sha256": "a" * 64, **values}


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.delenv("KICAD_CLI", raising=False)
    def routed(design, destination, earlier_no_connects=()):
        """Without KiCad's footprints the generator routes nothing, so the board gets a track of its own."""
        findings = engine.generate(design, destination, earlier_no_connects)
        board = destination / "board.kicad_pcb"
        track = '(segment (start 1 1) (end 9 1) (width 0.5) (layer "F.Cu") (net 1))'
        board.write_text(board.read_text().rstrip().removesuffix(")") + track + ")")
        return findings

    monkeypatch.setitem(sys.modules, "tracecad.engine", SimpleNamespace(**{**vars(engine), "generate": routed}))
    monkeypatch.setattr(field_store, "_field_methods", lambda: "record-1 fields-1 ngspice-47")
    monkeypatch.setattr(field_store, "_impedance_method", lambda: "kisi-1")
    monkeypatch.setattr(field_jobs.FieldLane, "command", CHILD)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    store = Store(tmp_path / "home")
    store.revision = store.save(feed_design(), None)["revision"]
    return store


@pytest.fixture
def run(project, monkeypatch):
    """One Lab run through the queue with the solver replaced; returns the result id."""
    numbers = iter(range(1000))

    def finish(**values) -> str:
        found = report(next(numbers), **values)
        monkeypatch.setattr(lab, "_analyze", lambda *_: found)
        answer = run_report(project, NAME, project.revision, {})
        assert answer == {**found, "revision": project.revision}
        return field_store.newest(project, NAME)

    return finish


def wait_for(condition, seconds=30.0):
    deadline = time.monotonic() + seconds
    while not (found := condition()):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)
    return found


def test_a_lab_run_calculates_its_fields_by_itself(project, run):
    result = run()
    assert field_store.state(project, NAME, result)["state"] == "waiting"
    assert field_jobs.FieldLane(project).run_once()
    state = field_store.state(project, NAME, result)
    assert (state["state"], state["code"], state["reason"], state["progress"]) == ("ready", None, None, 1)
    assert state["summary"]["places"] == [field_calculation.PLACE]
    assert field_store.data(project, NAME, result) == f"TRCF {result} {project.revision}".encode()
    assert not field_jobs.FieldLane(project).run_once()


def test_of_31_runs_in_a_row_only_the_last_request_waits_and_jobs_go_first(project, run, tmp_path, monkeypatch):
    gate = tmp_path / "gate"
    monkeypatch.setenv("FIELD_GATE", str(gate))
    first = run()
    lane = field_jobs.FieldLane(project)
    thread = threading.Thread(target=lane.run_once, daemon=True)
    thread.start()
    # Until the zones are filled, a KiCad job ends the calculation.
    wait_for(field_store.board_path(project, NAME, project.revision).is_file)
    results = [first, *(run() for _ in range(30))]
    assert not field_jobs.FieldLane(project).run_once(), "a second worker must not calculate beside the first"
    started = []
    monkeypatch.setattr("tracecad.jobs.run_job", lambda source, out, kind, **_: started.append(kind) or
                        {"status": "ready", "findings": []})
    jobs = Jobs(project)
    jobs.submit(NAME, project.revision, "preview")
    jobs.submit(NAME, project.revision, "manufacturing")
    assert jobs.run_once(), "a KiCad job starts while a calculation runs"
    gate.touch()
    thread.join(30)
    assert not lane.run_once(), "a waiting KiCad job goes before the next calculation"
    assert jobs.run_once() and sorted(started) == ["manufacturing", "preview"]
    states = {result: field_store.state(project, NAME, result) for result in results}
    assert states[first]["state"] == "ready"
    assert {states[result]["code"] for result in results[1:-1]} == {"REPLACED"}
    assert states[results[-1]]["state"] == "waiting"
    assert lane.run_once() and not lane.run_once()
    assert field_store.state(project, NAME, results[-1])["state"] == "ready"
    listed = field_store.with_states(project, NAME, lab_results.list_results(project, NAME))
    assert [entry["fields"] for entry in listed] == ["ready", *["none"] * 29, "ready"]


@pytest.mark.parametrize(("end", "state", "code", "words"), [
    ("refuse", "refused", "NOT_CALCULABLE", "curved plane"),
    ("changed", "refused", "NOT_REPRODUCED", "Run the Lab again"),
    ("unfilled", "refused", "NOT_FILLED", "KiCad"),
    ("MemoryError", "failed", "TOO_LARGE", "too large for the memory available here"),
    ("memory", "failed", "TOO_LARGE", "too large for the memory available here"),
    ("killed", "failed", "TOO_LARGE", "too large for the memory available here"),
    ("crash", "failed", "CRASHED", "Start it again"),
    ("hang", "failed", "TIMEOUT", "stood still for 10 minutes"),
    ("no room", "refused", "NOT_RECORDED", "no room for the currents"),
])
def test_every_bad_end_says_why_and_costs_only_that_calculation(project, run, monkeypatch, end, state, code, words):
    monkeypatch.setenv("FIELD_CALCULATION", end)
    monkeypatch.setattr(field_jobs, "memory_limit", lambda: 400 * 1024 * 1024)
    if end == "hang":
        monkeypatch.setattr(field_jobs, "HANG_SECONDS", 2)
    result = run()
    lane = field_jobs.FieldLane(project)
    assert lane.run_once()
    answer = field_store.state(project, NAME, result)
    assert (answer["state"], answer["code"]) == (state, code)
    assert words in answer["reason"]
    assert lane.child.poll() is not None
    assert not lane.run_once()
    with pytest.raises(FileNotFoundError):
        field_store.data(project, NAME, result)
    monkeypatch.delenv("FIELD_CALCULATION")
    monkeypatch.setattr(field_jobs, "HANG_SECONDS", 600)
    assert field_store.start(project, NAME, result, {})["state"] == "waiting"
    assert lane.run_once()
    assert field_store.state(project, NAME, result)["state"] == "ready"


def test_a_calculation_killed_while_kicad_works_waits_for_kicad_and_runs_again(project, run, monkeypatch):
    monkeypatch.setenv("FIELD_CALCULATION", "killed")
    result = run()
    field_store.board_path(project, NAME, project.revision).write_text("(filled)")  # So nothing yields while zones are filled.
    lane = field_jobs.FieldLane(project)
    pending = iter([False, True] * 3 + [False] * 3)  # Alone, it tries once more with less room.
    monkeypatch.setattr(Jobs, "is_pending", lambda self: next(pending))
    for _ in range(3):
        assert lane.run_once()
        assert field_store.state(project, NAME, result)["state"] == "waiting"
    assert lane.run_once()
    assert field_store.state(project, NAME, result)["code"] == "TOO_LARGE"


FILLING_KICAD = f"""#!{sys.executable}
import json, pathlib, sys
arguments = sys.argv[1:]
pathlib.Path(arguments[arguments.index("-o") + 1]).write_text(
    json.dumps({{"violations": [], "unconnected_items": [], "schematic_parity": []}}))
board = pathlib.Path("board.kicad_pcb")
filled = '(zone (filled_polygon (layer "B.Cu") (pts (xy 0 0) (xy 1 0) (xy 0 1))) '
board.write_text(board.read_text().replace("(zone ", filled) + " ")
"""


@pytest.fixture
def kicad(tmp_path, monkeypatch):
    """A stand-in for kicad-cli; the calculation fills its zones with the worker's own code."""
    program = tmp_path / "kicad-cli"
    program.write_text(FILLING_KICAD)
    program.chmod(0o755)
    monkeypatch.setenv("KICAD_CLI", str(program))
    return program


def test_a_kicad_killed_beside_another_kicad_job_fills_the_zones_again_later(project, run, kicad, tmp_path, monkeypatch):
    started, killed = tmp_path / "started", tmp_path / "killed"
    kicad.write_text(f"#!/bin/sh\ntouch '{started}'\nwhile [ ! -e '{killed}' ]; do sleep 0.02; done\nkill -9 $$\n")
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *_: {"status": "failed", "findings": []})
    result, lane, jobs = run(), field_jobs.FieldLane(project), Jobs(project)
    for _ in range(field_jobs.MAX_ATTEMPTS + 1):
        started.unlink(missing_ok=True)
        killed.unlink(missing_ok=True)
        thread = threading.Thread(target=lane.run_once, daemon=True)
        thread.start()
        wait_for(started.exists)
        jobs.submit(NAME, project.revision, "preview")
        killed.touch()
        thread.join(30)
        state = field_store.state(project, NAME, result)
        assert (state["state"], state["code"]) == ("waiting", "QUEUED")
        assert field_store._row(project, NAME, result)["attempts"] == 0
        assert not lane.run_once(), "it waits until KiCad is done"
        assert jobs.run_once()
    kicad.write_text(FILLING_KICAD)
    assert lane.run_once()
    assert field_store.state(project, NAME, result)["state"] == "ready"


def is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_preview_ends_the_filling_of_a_calculation_and_gives_it_its_board(project, run, kicad, tmp_path, monkeypatch):
    calls = tmp_path / "calls"
    kicad.write_text(f"#!/bin/sh\necho $$ >> '{calls}'\nexec sleep 60\n")
    result, lane, jobs = run(), field_jobs.FieldLane(project), Jobs(project)
    thread = threading.Thread(target=lane.run_once, daemon=True)
    thread.start()
    pid = int(wait_for(lambda: calls.exists() and calls.read_text().strip()))
    looks, is_pending = [], Jobs.is_pending
    monkeypatch.setattr(Jobs, "is_pending", lambda self: looks.append(is_pending(self)) or looks[-1])
    jobs.submit(NAME, project.revision, "preview")
    wait_for(lambda: not is_running(pid))
    thread.join(30)
    assert looks.count(True) == 1, "the first look that sees the preview ends the filling"
    assert subprocess.run(["pgrep", "-g", str(lane.child.pid)], capture_output=True, check=False).stdout == b""
    state = field_store.state(project, NAME, result)
    assert (state["state"], state["code"]) == ("waiting", "QUEUED")
    assert field_store._row(project, NAME, result)["attempts"] == 0
    assert not list(field_store.folder(project, NAME).glob(".work-*"))
    assert not lane.run_once(), "the preview goes first"

    def preview(_source, out, *_arguments, **_named):
        (out / "board.kicad_pcb").write_text("(filled by the preview)")
        return {"status": "ready", "findings": []}

    monkeypatch.setattr("tracecad.jobs.run_job", preview)
    assert jobs.run_once()
    assert lane.run_once()
    assert field_store.state(project, NAME, result)["state"] == "ready"
    assert field_store.board_path(project, NAME, project.revision).read_text() == "(filled by the preview)"
    assert len(calls.read_text().split()) == 1, "KiCad is not asked again"


@pytest.mark.parametrize(("gate", "stage"), [("FIELD_RECORD_GATE", "recording"), ("FIELD_GATE", "calculating")])
def test_a_preview_leaves_the_other_stages_alone(project, run, kicad, tmp_path, monkeypatch, gate, stage):
    result, lane, jobs = run(), field_jobs.FieldLane(project), Jobs(project)
    board = field_store.board_path(project, NAME, project.revision)
    if stage == "recording":
        board.write_text("(filled)")
    monkeypatch.setenv(gate, str(tmp_path / "gate"))
    observed = threading.Event()
    is_wanted = field_store.is_wanted

    def observe_preview(*args):
        if jobs.is_pending():
            observed.set()
        return is_wanted(*args)

    monkeypatch.setattr(field_store, "is_wanted", observe_preview)
    thread = threading.Thread(target=lane.run_once, daemon=True)
    thread.start()
    try:
        wait_for(lambda: field_store.state(project, NAME, result)["state"] == stage and board.is_file() and lane.child)
        child = lane.child.pid
        jobs.submit(NAME, project.revision, "preview")
        assert observed.wait(30), "field worker did not poll after the preview was submitted"
        assert thread.is_alive() and is_running(child)
    finally:
        (tmp_path / "gate").touch()
        thread.join(30)
        if thread.is_alive():
            lane.stop()
            thread.join(30)
    assert not thread.is_alive()
    assert field_store.state(project, NAME, result)["state"] == "ready"
    assert lane.child.pid == child


def test_a_preview_does_not_end_the_filling_of_the_command_line(project, run, kicad, tmp_path, monkeypatch):
    started, gate = tmp_path / "started", tmp_path / "gate"
    kicad.write_text(f"#!/bin/sh\ntouch '{started}'\nwhile [ ! -e '{gate}' ]; do sleep 0.02; done\nexec '{tmp_path}/filling' \"$@\"\n")
    filling = tmp_path / "filling"
    filling.write_text(FILLING_KICAD)
    filling.chmod(0o755)
    result, lane = run(), field_jobs.FieldLane(project)
    jobs = Jobs(project)
    observed = threading.Event()
    is_wanted = field_store.is_wanted

    def observe_preview(*args):
        if jobs.is_pending():
            observed.set()
        return is_wanted(*args)

    monkeypatch.setattr(field_store, "is_wanted", observe_preview)
    thread = threading.Thread(target=lane.run_result, args=(NAME, result), daemon=True)
    thread.start()
    try:
        wait_for(started.exists)
        jobs.submit(NAME, project.revision, "preview")
        assert observed.wait(30), "field worker did not poll after the preview was submitted"
        assert thread.is_alive()
    finally:
        gate.touch()
        thread.join(30)
        if thread.is_alive():
            lane.stop()
            thread.join(30)
    assert not thread.is_alive()
    assert field_store.state(project, NAME, result)["state"] == "ready"


@pytest.mark.parametrize(("ending", "state", "code", "words"), [
    ("kill -9 $$", "failed", "NOT_FILLED", "stopped from outside"),
    ("kill -SEGV $$", "refused", "NOT_FILLED", "could not fill"),
    ("exit 1", "refused", "NOT_FILLED", "could not fill"),
    ("exec sleep 30", "failed", "NOT_FILLED", "KiCad took too long to fill"),
])
def test_a_kicad_that_fails_alone_ends_the_calculation(project, run, kicad, monkeypatch, ending, state, code, words):
    if ending == "exec sleep 30":
        monkeypatch.setenv("KICAD_SECONDS", "0.3")
    kicad.write_text(f"#!/bin/sh\n{ending}\n")
    result, lane = run(), field_jobs.FieldLane(project)
    assert lane.run_once() and not lane.run_once()
    answer = field_store.state(project, NAME, result)
    assert (answer["state"], answer["code"]) == (state, code)
    assert words in answer["reason"]
    monkeypatch.delenv("KICAD_SECONDS", raising=False)
    kicad.write_text(FILLING_KICAD)
    assert field_store.start(project, NAME, result, {})["state"] == "waiting"
    assert lane.run_once()
    assert field_store.state(project, NAME, result)["state"] == "ready"


def test_refill_lock_contention_defers_without_attempt(project, run, kicad):
    result = run()
    with field_jobs._exclusive(project, field_jobs.KICAD_LOCK) as lock:
        assert lock is not None
        assert field_jobs.FieldLane(project).run_once()
    assert field_store.state(project, NAME, result)["state"] == "waiting"
    assert field_store._row(project, NAME, result)["attempts"] == 0


def test_memory_of_a_calculation_kicad_stop_reports_memory(monkeypatch):
    import io

    output = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"worker": 1}'))
    monkeypatch.setattr(field_jobs, "_end_with", lambda *_: None)
    monkeypatch.setattr(field_jobs, "_yield_to_others", lambda: None)
    monkeypatch.setattr(field_jobs.os, "dup", lambda *_: 1)
    monkeypatch.setattr(field_jobs.os, "dup2", lambda *_: None)
    monkeypatch.setattr(field_jobs.os, "fdopen", lambda *_: output)

    def killed(*_args):
        raise field_jobs.KicadKilled(memory=True)

    monkeypatch.setattr(field_jobs, "run_request", killed)
    field_jobs.main(lambda: None)
    assert "ran out of memory" in json.loads(output.getvalue())["reason"]


def test_the_command_line_gives_up_while_a_kicad_job_stays_queued(project, run, kicad, tmp_path, monkeypatch, capsys):
    from tracecad import cli

    tries = tmp_path / "tries"
    kicad.write_text(f"#!/bin/sh\necho x >> '{tries}'\nkill -9 $$\n")
    result = run()
    Jobs(project).submit(NAME, project.revision, "checks")
    calls = iter(range(12))
    run_result = field_jobs.FieldLane.run_result

    def limited(*arguments):
        assert next(calls, None) is not None, "it repeats without end"
        run_result(*arguments)

    monkeypatch.setattr(field_jobs.FieldLane, "run_result", limited)
    monkeypatch.setenv("TRACE_HOME", str(project.root))
    monkeypatch.setattr(sys, "argv", ["tracecad", "fields", NAME, "--options", "{}"])
    with pytest.raises(SystemExit) as ended:
        cli.main()
    assert ended.value.code == 1 and "KiCad was stopped from outside" in capsys.readouterr().out
    assert len(tries.read_text().split()) == field_jobs.MAX_ATTEMPTS
    state = field_store.state(project, NAME, result)
    assert (state["state"], state["code"]) == ("failed", "NOT_FILLED")


WORKER = """
import sys
from pathlib import Path
from tracecad import field_jobs, field_store
from tracecad.store import Store
field_store._field_methods = lambda: "record-1 fields-1 ngspice-47"
field_jobs.FieldLane.command = (sys.executable, sys.argv[2])
field_jobs.FieldLane(Store(Path(sys.argv[1]))).work()
"""


def test_a_killed_worker_takes_its_calculation_along_and_the_next_one_starts_it_again(project, run, monkeypatch, tmp_path):
    result = run()
    environment = {**os.environ, "FIELD_CALCULATION": "hang"}
    for attempt in range(2):
        worker = subprocess.Popen([sys.executable, "-c", WORKER, str(project.root), CHILD[1]], env=environment)
        try:
            # The row of the worker before still says calculating until this one has counted its own attempt.
            wait_for(lambda counted=attempt + 1: field_store._row(project, NAME, result)["attempts"] == counted
                     and field_store.state(project, NAME, result)["state"] == "calculating")
        finally:
            worker.kill()
            worker.wait()
        wait_for(lambda: not field_store.held(project, field_store.FIELD_LOCK))
        state = field_store.state(project, NAME, result)
        assert (state["state"], state["code"]) == ("waiting", "INTERRUPTED"), attempt
    assert field_jobs.FieldLane(project).run_once()
    assert field_store.state(project, NAME, result)["code"] == "STOPPED_TWICE"
    assert field_store.start(project, NAME, result, {})["state"] == "waiting"
    assert field_jobs.FieldLane(project).run_once()
    assert field_store.state(project, NAME, result)["state"] == "ready"
    assert not list(field_store.folder(project, NAME).glob(".work-*"))


def test_the_calculation_of_a_killed_worker_keeps_others_out_until_it_is_gone(project, run):
    result = run()
    worker = subprocess.Popen([sys.executable, "-c", WORKER, str(project.root), CHILD[1]],
                              env={**os.environ, "FIELD_CALCULATION": "hang"})
    child = None
    try:
        wait_for(lambda: field_store.state(project, NAME, result)["state"] == "calculating")
        listing = subprocess.run(["pgrep", "-P", str(worker.pid), "-f", "field_calculation"], capture_output=True, text=True, check=True)
        child = int(listing.stdout.split()[0])
        os.kill(child, signal.SIGSTOP)  # It cannot see that its worker is gone.
        worker.kill()
        worker.wait()
        assert field_store.held(project, field_store.FIELD_LOCK)
        assert not field_jobs.FieldLane(project).run_once()
    finally:
        worker.kill()  # A child that was not stopped sees that and ends by itself.
        worker.wait()
        if child is not None:
            os.kill(child, signal.SIGKILL)
    wait_for(lambda: not field_store.held(project, field_store.FIELD_LOCK))


def test_a_stopping_worker_puts_the_request_back_without_counting_it(project, run, monkeypatch):
    monkeypatch.setenv("FIELD_CALCULATION", "hang")
    result = run()
    for _ in range(3):
        lane = field_jobs.FieldLane(project)
        thread = threading.Thread(target=lane.work, daemon=True)
        thread.start()
        wait_for(lambda: field_store.state(project, NAME, result)["state"] == "calculating")
        lane.stop()
        thread.join(30)
        assert not thread.is_alive() and lane.child.poll() is not None
        assert field_store.state(project, NAME, result)["code"] == "QUEUED"


def test_other_options_restart_a_running_calculation(project, run, monkeypatch):
    monkeypatch.setenv("FIELD_CALCULATION", "hang")
    result = run()
    lane = field_jobs.FieldLane(project)
    thread = threading.Thread(target=lane.run_once, daemon=True)
    thread.start()
    wait_for(lambda: field_store.state(project, NAME, result)["state"] == "calculating")
    assert field_store.start(project, NAME, result, {})["state"] == "calculating", "the same options change nothing"
    assert field_store.start(project, NAME, result, {"mesh_mm": 0.3})["state"] == "waiting"
    thread.join(30)
    assert not thread.is_alive()
    monkeypatch.delenv("FIELD_CALCULATION")
    assert lane.run_once()
    state = field_store.state(project, NAME, result)
    assert state["state"] == "ready" and state["options"] == {"mesh_mm": 0.3} == state["summary"]["options"]


def test_a_result_deleted_during_its_calculation_leaves_nothing(project, run, monkeypatch, tmp_path):
    gate = tmp_path / "gate"
    monkeypatch.setenv("FIELD_GATE", str(gate))
    result = run()
    thread = threading.Thread(target=field_jobs.FieldLane(project).run_once, daemon=True)
    thread.start()
    wait_for(lambda: field_store.traces(project, NAME, result)["traces"])
    monkeypatch.setattr(lab_results, "MAX_RESULTS", 0)
    lab_results.remember(project, NAME, project.revision, "agent", json.dumps(report(999)))
    gate.touch()
    thread.join(30)
    left = {path.name for path in field_store.folder(project, NAME).iterdir()}
    assert left == {"fields.sqlite3", "records"} and not list((field_store.folder(project, NAME) / "records").iterdir())
    assert field_store.query(project, NAME, "SELECT * FROM fields") == []
    with pytest.raises(FileNotFoundError):
        field_store.state(project, NAME, result)


def test_the_project_budget_removes_the_oldest_fields_and_keeps_their_results(project, run, monkeypatch):
    lane = field_jobs.FieldLane(project)
    results = []
    for _ in range(3):
        results.append(run())
        assert lane.run_once()
    size = sum(path.stat().st_size for path in field_store.folder(project, NAME).iterdir() if path.suffix in field_store.FILES)
    first = field_store._row(project, NAME, results[0])
    removed_paths = (field_store.data_path(project, NAME, first), field_store.traces_path(project, NAME, first))
    monkeypatch.setattr(field_store, "MAX_BYTES", size - 1)
    field_store.prune(project, NAME)
    states = [field_store.state(project, NAME, result) for result in results]
    assert [state["state"] for state in states] == ["evicted", "ready", "ready"]
    assert states[0]["code"] == "EVICTED" and states[0]["summary"]["places"] == [field_calculation.PLACE]
    assert all(not path.exists() for path in removed_paths)
    assert field_store.traces(project, NAME, results[0]) == {"traces": [], "moments": [], "reason": None}
    assert len(lab_results.list_results(project, NAME)) == 3


def test_a_new_calculation_keeps_the_project_within_its_budget(project, run, monkeypatch):
    lane, first = field_jobs.FieldLane(project), run()
    assert lane.run_once()
    size = sum(path.stat().st_size for path in field_store.folder(project, NAME).iterdir() if path.suffix in field_store.FILES)
    monkeypatch.setattr(field_store, "MAX_BYTES", size + 1)
    second = run()
    assert lane.run_once()
    assert [field_store.state(project, NAME, result)["code"] for result in (first, second)] == ["EVICTED", None]


def test_boards_of_older_revisions_make_room_for_the_newest_result(project, run, monkeypatch):
    monkeypatch.setattr(field_store, "MAX_BYTES", 16_000)  # A result's own files take about 1 kB.
    adopt = field_store.adopt

    def with_a_large_board(store, name, row, source, target):
        if target.suffix == ".kicad_pcb":
            source.write_bytes(b"x" * 6000)
        adopt(store, name, row, source, target)

    monkeypatch.setattr(field_store, "adopt", with_a_large_board)
    lane, results = field_jobs.FieldLane(project), []
    for number in range(1, 9):
        moved = feed_design()
        moved["components"][0]["x"] += 0.1 * number
        project.revision = project.save(moved, project.revision)["revision"]
        results.append(run())
        assert lane.run_once()
        assert field_store.state(project, NAME, results[-1])["state"] == "ready", number
        assert stored_bytes(project) <= field_store.MAX_BYTES
    states = [field_store.state(project, NAME, result)["state"] for result in results]
    assert states == ["evicted"] * 6 + ["ready"] * 2
    assert field_store.board_path(project, NAME, project.revision).is_file()
    assert field_store.data(project, NAME, results[-1])
    monkeypatch.setattr(field_store, "MAX_BYTES", 1)
    field_store.prune(project, NAME)
    assert field_store.data(project, NAME, results[-1]), "the newest one stays even when it alone is too large"
    assert field_store.traces(project, NAME, results[-1])["traces"]


def test_boards_that_no_result_shows_go_before_results(project, run, monkeypatch):
    lane, result = field_jobs.FieldLane(project), run()
    assert lane.run_once()
    old_board = field_store.board_path(project, NAME, project.revision)
    moved = feed_design()
    moved["components"][0]["x"] += 0.5
    project.revision = project.save(moved, project.revision)["revision"]
    failed = run()
    monkeypatch.setenv("FIELD_CALCULATION", "refuse")
    assert lane.run_once()
    unused = field_store.board_path(project, NAME, project.revision)
    unused.write_bytes(b"x" * 5000)
    monkeypatch.setattr(field_store, "MAX_BYTES", stored_bytes(project) - 1)
    field_store.prune(project, NAME)
    assert not unused.is_file() and old_board.is_file()
    assert [field_store.state(project, NAME, item)["state"] for item in (result, failed)] == ["ready", "refused"]


def test_making_room_leaves_the_files_of_a_running_calculation(project, run, monkeypatch, tmp_path):
    lane = field_jobs.FieldLane(project)
    run()
    assert lane.run_once()
    monkeypatch.setenv("FIELD_GATE", str(tmp_path / "gate"))
    result = run()
    thread = threading.Thread(target=lane.run_once, daemon=True)
    thread.start()
    wait_for(lambda: field_store.traces(project, NAME, result)["traces"])
    monkeypatch.setattr(field_store, "MAX_BYTES", 1)
    field_store.prune(project, NAME)
    assert field_store.traces(project, NAME, result)["traces"]
    (tmp_path / "gate").touch()
    thread.join(30)
    assert field_store.state(project, NAME, result)["state"] == "ready"
    assert field_store.traces(project, NAME, result)["traces"]


# The project fixture replaces it, and these tests need the real one.
REAL_FIELD_METHODS = field_store._field_methods


@pytest.fixture
def solver(monkeypatch):
    """The real key of the methods, with an ngspice that the tests can slow down."""
    monkeypatch.setattr(field_store, "_field_methods", REAL_FIELD_METHODS)
    monkeypatch.setattr(field_store.shutil, "which", lambda name: "/ngspice" if name == "ngspice" else None)
    monkeypatch.setattr(ngspice, "_version", lambda _: "47")
    field_store._solver.cache_clear()
    yield
    field_store._solver.cache_clear()


def too_slow(_executable):
    raise ValueError("Unable to determine ngspice version")


def test_a_solver_that_was_slow_once_is_asked_again(project, run, solver):
    first, result = run(), run()
    assert field_jobs.FieldLane(project).run_once()
    field_store._solver.cache_clear()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ngspice, "_version", too_slow)
        client = TestClient(create_app(project, None), base_url="http://localhost")
        assert client.get(url(result)).status_code == client.get(url(result, "/fields/data")).status_code == 409
        assert client.post(url(result), json={}).status_code == 409
        placement = {"source:supply": ["J1", "2"]}
        assert client.post(url(result), json={"placement": placement, "remember": True}).status_code == 409
        assert field_store.query(project, NAME, "SELECT * FROM remembered") == []
        listed = client.get(f"/api/projects/{NAME}/lab/results").json()["results"]
        assert {entry["id"] for entry in listed} == {first, result}
    assert client.get(url(result)).json()["state"] == "ready"
    assert client.post(url(result), json={}).json()["state"] == "ready", "nothing is calculated again"


def test_an_unknown_solver_costs_the_list_one_wait_and_the_worker_one_request(project, run, solver):
    lane = field_jobs.FieldLane(project)
    for _ in range(3):
        run()
        assert lane.run_once()
    result = run()
    field_store._solver.cache_clear()
    asked = []

    def slow(executable):
        asked.append(executable)
        too_slow(executable)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ngspice, "_version", slow)
        assert len(field_store.with_states(project, NAME, lab_results.list_results(project, NAME))) == 4
        assert len(asked) == 1
        assert lane.run_once()
    assert field_store.state(project, NAME, result)["state"] == "failed"
    assert field_store.start(project, NAME, result, {})["state"] == "waiting"
    assert lane.run_once()
    assert field_store.state(project, NAME, result)["state"] == "ready"


@pytest.mark.parametrize("methods", ["record-2 fields-1 ngspice-47", "record-1 fields-2 ngspice-47", "record-1 fields-1 ngspice-48"])
def test_another_method_or_solver_never_serves_old_data(project, run, monkeypatch, methods):
    result = run()
    assert field_jobs.FieldLane(project).run_once()
    monkeypatch.setattr(field_store, "_field_methods", lambda: methods)
    state = field_store.state(project, NAME, result)
    assert (state["state"], state["code"], state["summary"]) == ("none", "OUTDATED", None)
    with pytest.raises(FileNotFoundError):
        field_store.data(project, NAME, result)
    assert field_store.start(project, NAME, result, {})["state"] == "waiting"


def test_another_board_or_stack_never_serves_old_data(project, run, monkeypatch):
    result = run()
    lane = field_jobs.FieldLane(project)
    assert lane.run_once()
    row, = field_store.query(project, NAME, "SELECT * FROM fields")
    key = field_store.fields_key(project, NAME, row)
    assert field_store.fields_key(project, NAME, {**row, "options": json.dumps({"stack": FOUR_LAYERS})}) != key
    assert field_store.start(project, NAME, result, {"stack": FOUR_LAYERS})["state"] == "waiting"
    with pytest.raises(FileNotFoundError):
        field_store.data(project, NAME, result)
    moved = feed_design()
    moved["components"][0]["x"] += 0.5
    project.revision = project.save(moved, project.revision)["revision"]
    assert run() != result
    assert field_store.fields_key(project, NAME, {**row, "revision": project.revision}) != key


def test_a_remembered_choice_survives_the_next_run_until_it_is_cleared(project, run):
    lane, first = field_jobs.FieldLane(project), run()
    choice = {"placement": {"source:supply": ["J1", "2"], "load:other-bench": ["J2", "1"]}}
    assert "remember" not in field_store.start(project, NAME, first, {**choice, "remember": True})["options"]
    second = run()
    assert field_store.state(project, NAME, second)["options"] == choice
    assert lane.run_once()
    assert lane.run_once()
    summary = field_store.state(project, NAME, second)["summary"]
    assert summary["placement"] == {"source:supply": ["J1", "2"]}
    assert any("load:other-bench" in note for note in summary["limits"]["notes"])
    assert feed_design()["components"] == project.inspect(NAME)["design"]["components"]
    assert field_store.start(project, NAME, second, {"mesh_mm": 0.5})["options"] == {**choice, "mesh_mm": 0.5}
    assert field_store.start(project, NAME, second, {"placement": {}})["options"] == {}, "empty means the automatic choice"
    assert field_store.state(project, NAME, run())["options"] == choice, "without remember nothing is kept"
    field_store.start(project, NAME, second, {"placement": {}, "remember": True})
    assert field_store.state(project, NAME, run())["options"] == {}


def test_a_remembered_stack_is_left_out_once_the_board_has_other_layers(project, run):
    field_store.start(project, NAME, run(), {"stack": FOUR_LAYERS, "remember": True})
    assert field_store.state(project, NAME, run())["options"] == {"stack": FOUR_LAYERS}
    two_layers = {**FOUR_LAYERS, "layers": {name: FOUR_LAYERS["layers"][name] for name in ("F.Cu", "B.Cu")}, "permittivity": [4.4]}
    field_store._remember(project, NAME, {"stack": two_layers})
    assert field_store.state(project, NAME, run())["options"] == {}


def test_a_list_says_which_choices_the_project_remembers(project, run):
    pins, others = {"source:supply": ["J1", "2"]}, {"source:supply": ["J1", "1"]}
    result = run()
    both = {"placement": pins, "stack": FOUR_LAYERS}
    assert field_store.start(project, NAME, result, {**both, "remember": ["stack"]})["options"] == both
    assert field_store.state(project, NAME, run())["options"] == {"stack": FOUR_LAYERS}
    field_store.start(project, NAME, result, {**both, "remember": ["placement"]})
    assert field_store.state(project, NAME, run())["options"] == both
    field_store.start(project, NAME, result, {"placement": others, "stack": {}, "remember": ["stack"]})
    assert field_store.state(project, NAME, run())["options"] == {"placement": pins}
    field_store.start(project, NAME, result, {"placement": {}, "stack": FOUR_LAYERS, "remember": ["stack", "placement"]})
    assert field_store.state(project, NAME, run())["options"] == {"stack": FOUR_LAYERS}


HUGE = 10**400
HALF = "\ud800"  # Half of a pair: JSON can carry it, UTF-8 cannot.


@pytest.mark.parametrize(("options", "named"), [
    ([], "options"), ({"mesh": 1}, "mesh"),
    ({"detail": "best"}, "detail"), ({"detail": ["fine"]}, "detail"), ({"detail": {"a": 1}}, "detail"),
    ({"mesh_mm": 0}, "mesh_mm"), ({"mesh_mm": 0.01}, "mesh_mm"), ({"mesh_mm": True}, "mesh_mm"), ({"mesh_mm": HUGE}, "mesh_mm"),
    ({"max_seconds": 9.9}, "max_seconds"), ({"max_seconds": float("inf")}, "max_seconds"), ({"max_seconds": float("nan")}, "max_seconds"),
    ({"max_seconds": HUGE}, "max_seconds"), ({"max_seconds": "600"}, "max_seconds"),
    ({"heights_mm": [float("nan")]}, "heights_mm"), ({"heights_mm": [0]}, "heights_mm"), ({"heights_mm": [0.1]}, "heights_mm"),
    ({"heights_mm": [HUGE]}, "heights_mm"), ({"heights_mm": [1.0] * 9}, "heights_mm"), ({"heights_mm": []}, "heights_mm"),
    ({"refine": [{"mesh_mm": 0.1}]}, "refine"), ({"refine": [5]}, "refine"), ({"refine": [{"net": 5, "mesh_mm": 0.1}]}, "refine"),
    ({"refine": [{"net": ["V5"], "mesh_mm": 0.1}]}, "refine"), ({"refine": [{"net": "V5", "mesh_mm": 0.1, "mesh": 1}]}, "refine"),
    ({"refine": [{"net": "V5", "mesh_mm": 0.1}] * 33}, "refine"), ({"refine": [{"net": "NOPE", "mesh_mm": 0.1}]}, "refine.*NOPE"),
    ({"refine": [{"ref": "J99", "mesh_mm": 0.1}]}, "refine.*J99"), ({"refine": [{"box_mm": [1, 2, 3, HUGE], "mesh_mm": 0.1}]}, "box_mm"),
    ({"refine": [{"box_mm": [3, 3, 1, 1], "mesh_mm": 0.1}]}, "box_mm"),
    ({"placement": {"load:1": ["J2"]}}, "placement"), ({"placement": ["J2"]}, "placement"), ({"placement": {"load:1": 5}}, "placement"),
    ({"placement": {"load:1": [1, 2]}}, "placement"), ({"placement": {f"load:{n}": ["J2", "1"] for n in range(257)}}, "placement"),
    ({"stack": 5}, "stack"), ({"stack": [1]}, "stack"), ({"stack": {"layers": [1]}}, "stack"),
    ({"stack": {**FOUR_LAYERS, "layers": [1]}}, "stack"), ({"stack": {**FOUR_LAYERS, "temperature_c": 9000}}, "stack"),
    ({"stack": {**FOUR_LAYERS, "temperature_c": HUGE}}, "stack"), ({"stack": {**FOUR_LAYERS, "permittivity": [4.4]}}, "stack"),
    ({"stack": {key: value for key, value in FOUR_LAYERS.items() if key != "permittivity"}}, "stack.*permittivity"),
    ({"stack": {key: value for key, value in field_calculation.STACK.items() if key != "assumed"} | {"permittivity": [4.4]}}, "stack.*layers"),
    ({"placement": {HALF: ["J1", "1"]}}, "placement"), ({"placement": {"load:1": [HALF, "1"]}}, "placement"),
    ({"placement": {"load:1": ["J1", HALF]}}, "placement"), ({"refine": [{"net": HALF, "mesh_mm": 0.1}]}, "refine: net"),
    ({"refine": [{"ref": HALF, "mesh_mm": 0.1}]}, "refine: ref"), ({HALF: 1}, "option"),
    ({"stack": {**FOUR_LAYERS, "layers": {**FOUR_LAYERS["layers"], f"{HALF}.Cu": [1.0, 0.0175]}, "permittivity": [4.4] * 4}}, "stack: .*UTF-8"),
    ({"stack": {**FOUR_LAYERS, "assumed": True}}, "stack: leave out assumed"), ({"stack": {**FOUR_LAYERS, "assumed": float("nan")}}, "stack: leave out assumed"),
    ({"stack": {**FOUR_LAYERS, "assumed": 0}}, "stack: leave out assumed"), ({"stack": {**FOUR_LAYERS, "assumed": None}}, "stack: leave out assumed"),
    ({"remember": "yes"}, "remember"), ({"remember": 1}, "remember"), ({"remember": []}, "remember"), ({"remember": ["mesh_mm"]}, "remember"),
    ({"remember": [["stack"]]}, "remember"), ({"remember": ["stack"], "placement": {"load:1": ["J2", "1"]}}, "remember.*stack"),
])
def test_what_the_calculation_refuses_is_refused_by_name_before_anything_changes(project, run, options, named):
    result = run()
    assert field_jobs.FieldLane(project).run_once()
    before = field_store.query(project, NAME, "SELECT * FROM fields")
    wanted = {"remember": True, **options} if isinstance(options, dict) else options
    with pytest.raises(field_store.InvalidOptions, match=named):
        field_store.start(project, NAME, result, wanted)
    assert field_store.query(project, NAME, "SELECT * FROM fields") == before
    assert field_store.query(project, NAME, "SELECT * FROM remembered") == []


def test_wrong_options_are_refused_over_http_mcp_and_the_command_line(project, run, monkeypatch, capsys):
    from test_mcp import call

    from tracecad import cli
    from tracecad.mcp_server import create_server

    result = run()
    assert field_jobs.FieldLane(project).run_once()
    before = field_store.query(project, NAME, "SELECT * FROM fields")
    client = TestClient(create_app(project, None), base_url="http://localhost")
    monkeypatch.setenv("TRACE_HOME", str(project.root))
    for options in ({"mesh_mm": 0.01, "remember": True}, {"heights_mm": [0.1]}, {"stack": {**FOUR_LAYERS, "permittivity": None}, "remember": ["stack"]},
                    {"placement": {HALF: ["J1", "1"]}, "remember": True}, {"stack": {**FOUR_LAYERS, "assumed": float("nan")}, "remember": True},
                    {"stack": {**FOUR_LAYERS, "assumed": True}, "remember": True}):
        named = next(iter(options))
        refused = client.post(url(result), content=json.dumps(options))
        assert refused.status_code == 400 and named in refused.json()["detail"]
        with pytest.raises(Exception, match=named):
            call(create_server(project), "lab_fields_run", name=NAME, options=options)
        monkeypatch.setattr(sys, "argv", ["tracecad", "fields", NAME, "--options", json.dumps(options)])
        with pytest.raises(SystemExit) as ended:
            cli.main()
        assert ended.value.code == 2 and named in capsys.readouterr().err
    unnamed = client.post(url(result), content=json.dumps({HALF: 1}))
    assert unnamed.status_code == 400 and "option" in unnamed.json()["detail"]
    nested = client.post(url(result), content=b"[" * 60_000)
    # Python 3.15's iterative JSON decoder raises JSONDecodeError (a ValueError) instead of RecursionError.
    assert nested.status_code == 400
    assert nested.json()["detail"] in {"options: nested too deeply", "Invalid request"}
    assert field_store.query(project, NAME, "SELECT * FROM fields") == before
    assert field_store.query(project, NAME, "SELECT * FROM remembered") == []


@pytest.mark.parametrize("value", [float("nan"), HALF, {HALF: 1}, {1, 2}])
def test_nothing_is_stored_that_could_not_be_sent_back(project, run, monkeypatch, value):
    result = run()
    monkeypatch.setattr(field_store.Options, "from_json", lambda _: None)  # As if it had overlooked something.
    before = field_store.query(project, NAME, "SELECT * FROM fields")
    with pytest.raises(field_store.InvalidOptions, match="options"):
        field_store.start(project, NAME, result, {"placement": value, "remember": True})
    assert field_store.query(project, NAME, "SELECT * FROM fields") == before
    assert field_store.query(project, NAME, "SELECT * FROM remembered") == []


def test_a_declared_stack_is_kept_without_its_mark(project, run):
    result = run()
    sent = {"stack": {**FOUR_LAYERS, "assumed": False}}
    assert field_store.start(project, NAME, result, {**sent, "remember": True})["options"] == {"stack": FOUR_LAYERS}
    assert field_store.state(project, NAME, run())["options"] == {"stack": FOUR_LAYERS}


@pytest.mark.parametrize(("change", "values", "code"), [
    (lambda design: design["simulation_spec"]["bindings"]["J1"].update(model="private-part"), {}, "PRIVATE_MODEL"),
    (lambda design: design["simulation_spec"]["testbenches"][0].update(analysis="digital"), {}, "DIGITAL_BENCH"),
    (lambda design: design.pop("simulation_spec"), {}, "BUILT_IN_MODEL"),
    (lambda design: None, {"fault_case": "reset"}, "FIRMWARE_LOOP"),
    (lambda design: None, {"status": "unavailable"}, "NO_WAVEFORM"),
])
def test_what_cannot_have_fields_is_refused_by_name(project, monkeypatch, change, values, code):
    design = feed_design()
    bench = design["simulation_spec"]["testbenches"][0]["id"]
    change(design)
    inspect = project.inspect
    monkeypatch.setattr(project, "inspect", lambda *args: {**inspect(*args), "design": design})
    monkeypatch.setattr(field_store, "_facts", {})
    result = lab_results.remember(project, NAME, project.revision, "agent", json.dumps(report(bench=bench, **values)))
    field_store.follow(project, NAME, result, design)
    assert field_store.query(project, NAME, "SELECT * FROM fields") == []
    answer = field_store.start(project, NAME, result, {})
    assert (answer["state"], answer["code"]) == ("refused", code)
    assert not field_jobs.FieldLane(project).run_once()


def test_a_board_without_tracks_is_refused(project, monkeypatch):
    source = project.source
    bare = project.root / "bare"
    bare.mkdir()
    (bare / "board.kicad_pcb").write_text('(kicad_pcb (zone (net "GND") (layer "In1.Cu")) (gr_arc))')
    result = lab_results.remember(project, NAME, project.revision, "agent", json.dumps(report()))
    monkeypatch.setattr(project, "source", lambda *_: bare)
    monkeypatch.setattr(field_store, "_facts", {})
    assert field_store.state(project, NAME, result)["code"] == "NOT_ROUTED"
    monkeypatch.setattr(project, "source", source)


def test_the_filled_board_of_a_finished_job_is_used(project, run, monkeypatch):
    def preview(source, out, kind):
        (out / "board.kicad_pcb").write_text("(filled by preview)")
        return {"status": "partial", "findings": []}

    jobs = Jobs(project)
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *_: {"status": "failed", "findings": []})
    jobs.submit(NAME, project.revision, "checks")
    assert jobs.run_once()
    assert jobs.filled_board(NAME, project.revision) is None, "a job without filled zones publishes its source"
    monkeypatch.setattr("tracecad.jobs.run_job", preview)
    jobs.submit(NAME, project.revision, "preview")
    assert jobs.run_once()
    result = run()
    assert field_jobs.FieldLane(project).run_once()
    assert field_store.state(project, NAME, result)["summary"]["board"] == "(filled by preview)"


def test_a_field_problem_never_changes_a_lab_answer(project, run, monkeypatch, caplog):
    monkeypatch.setattr(field_store, "follow", lambda *_: (_ for _ in ()).throw(OSError("secret path")))
    run()
    message, = (record.getMessage() for record in caplog.records)
    assert "field request" in message and message.endswith("OSError") and "secret path" not in message


def test_traces_keep_full_resolution_and_read_only_requested_blocks(tmp_path, monkeypatch):
    points = 100_000
    rng = np.random.default_rng(1)
    x = np.cumsum(rng.random(points))
    noisy = {("U1", str(pad)): rng.normal(size=points) for pad in range(40)}
    record = field_calculation.Record(x=x, nets={"V5": x * 2}, pads=noisy, pad_volts={})
    listed = [{"id": f"i:U1.{pad}", "ref": "U1", "pad": str(pad), "net": "V5", "unit": "A"} for pad in range(40)]
    path = tmp_path / "traces"
    field_traces.write(path, "key", record, [*listed, {"id": "v:U1.1", "ref": "U1", "pad": "1", "net": "V5", "unit": "V"}], [])
    read_sizes = []
    original_open = type(path).open

    class CountingReader:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.handle.close()

        def read(self, size=-1):
            data = self.handle.read(size)
            read_sizes.append(len(data))
            return data

        def seek(self, *args):
            return self.handle.seek(*args)

    with monkeypatch.context() as patch:
        patch.setattr(type(path), "open", lambda self, *args, **kwargs: CountingReader(original_open(self, *args, **kwargs)))
        body = field_traces.read(path, "key", "i:U1.39")
    assert len(read_sizes) == 4
    assert sum(read_sizes) < path.stat().st_size // 4
    assert np.array_equal(np.frombuffer(body[:points * 8], "<f8"), x)
    for pad in range(40):
        stored = np.frombuffer(field_traces.read(path, "key", f"i:U1.{pad}")[points * 8:], "<f4")
        assert np.array_equal(stored, -noisy["U1", str(pad)].astype("f4")), pad
    assert np.array_equal(np.frombuffer(field_traces.read(path, "key", "v:U1.1")[points * 8:], "<f4"), (x * 2).astype("f4"))
    with pytest.raises(FileNotFoundError):
        field_traces.read(path, "key", "v:U9.1")


def test_voltages_made_on_the_fly_are_not_mixed_up(tmp_path):
    """Python gives the id of a freed array to the next one."""
    x = np.arange(1000.0)
    record = SimpleNamespace(analysis="tran", x=x, trace=lambda entry: x + float(entry["pad"]))
    pads = [{"id": f"v:U1.{pad}", "ref": "U1", "pad": str(pad), "net": f"N{pad}", "unit": "V"} for pad in range(40)]
    field_traces.write(tmp_path / "t", "key", record, pads, [])
    for pad in range(40):
        values = np.frombuffer(field_traces.read(tmp_path / "t", "key", f"v:U1.{pad}")[8000:], "<f4")
        assert np.array_equal(values, (x + pad).astype("f4")), pad


def test_ac_traces_carry_real_and_imaginary_parts(tmp_path):
    x = np.array([1.0, 10.0])
    record = field_calculation.Record(analysis="ac", x=x, nets={"V5": np.array([1 + 2j, 3 - 4j])}, pads={}, pad_volts={})
    field_traces.write(tmp_path / "t", "key", record, [{"id": "v:J1.1", "ref": "J1", "pad": "1", "net": "V5", "unit": "V"}], [])
    entry, = field_traces.listing(tmp_path / "t", "key")["traces"]
    assert (entry["points"], entry["complex"]) == (2, True)
    values = np.frombuffer(field_traces.read(tmp_path / "t", "key", "v:J1.1")[16:], "<f4").reshape(2, 2)
    assert values.tolist() == [[1, 2], [3, -4]]


def kisi(board, stack, nets, precise):
    assert Path(board).read_text() == "(filled by kicad)" and "assumed" not in stack
    ohm = 90.5 if precise else 88.0
    return {"nets": {net: {"state": "ready", "reason": None, "segments": [{"net": net, "ohm": ohm}], "precise": precise}
                     for net in nets if net != "GND"}}


def test_impedance_comes_quickly_for_all_nets_and_precisely_on_request(project, run):
    result = run()
    assert field_store.impedance(project, NAME, result, "V5")["state"] == "waiting"
    assert field_jobs.FieldLane(project).run_once()
    lane = field_jobs.ImpedanceLane(project, kisi)
    assert field_store.impedance(project, NAME, result, "V5")["state"] == "waiting"
    assert lane.run_once()
    quick = field_store.impedance(project, NAME, result, "V5")
    assert (quick["state"], quick["precise"], quick["segments"]) == ("ready", False, [{"net": "V5", "ohm": 88.0}])
    assert field_store.impedance(project, NAME, result, "GND")["state"] == "unavailable"
    asked = field_store.start_impedance(project, NAME, result, "V5")
    assert (asked["state"], asked["precise"], asked["segments"]) == ("waiting", False, quick["segments"])
    assert lane.run_once() and not lane.run_once()
    precise = field_store.impedance(project, NAME, result, "V5")
    assert (precise["state"], precise["precise"], precise["segments"][0]["ohm"]) == ("ready", True, 90.5)
    with pytest.raises(FileNotFoundError):
        field_store.impedance(project, NAME, result, "NOPE")


@pytest.mark.parametrize(("error", "state"), [
    (kisi_program.Unavailable("kisi is not installed."), "unavailable"), (ValueError("kisi refused the board."), "failed"),
])
def test_a_refused_impedance_says_why_and_can_be_asked_again(project, run, error, state):
    def refuse(*_):
        raise error

    result = run()
    assert field_jobs.FieldLane(project).run_once()
    assert field_jobs.ImpedanceLane(project, refuse).run_once()
    answer = field_store.impedance(project, NAME, result, "V5")
    assert (answer["state"], answer["reason"]) == (state, str(error))
    assert not field_jobs.ImpedanceLane(project, kisi).run_once()
    field_store.start_impedance(project, NAME, result, "V5")
    assert field_jobs.ImpedanceLane(project, kisi).run_once()
    assert field_store.impedance(project, NAME, result, "V5")["state"] == "ready"


@pytest.mark.parametrize("fields", ["waiting", "refused"])
def test_precise_impedance_is_refused_until_the_fields_are_ready(project, run, monkeypatch, fields):
    result = run()
    if fields == "refused":
        monkeypatch.setenv("FIELD_CALCULATION", "refuse")
        assert field_jobs.FieldLane(project).run_once()
        monkeypatch.delenv("FIELD_CALCULATION")
    client = TestClient(create_app(project, None), base_url="http://localhost")
    early = client.post(url(result, "/impedance"), params={"net": "V5"})
    assert early.status_code == 409
    assert early.json() == {"detail": "The fields of this result are not ready. Ask for the precise impedance once they are."}
    assert client.post(url(result, "/impedance"), params={"net": "NOPE"}).status_code == 404
    with pytest.raises(field_store.FieldsNotReady, match="once they are"):
        field_store.start_impedance(project, NAME, result, "V5")
    assert field_store.query(project, NAME, "SELECT * FROM impedance") == []
    field_store.start(project, NAME, result, {})
    assert field_jobs.FieldLane(project).run_once()
    assert client.post(url(result, "/impedance"), params={"net": "V5"}).json()["state"] == "waiting"
    lane = field_jobs.ImpedanceLane(project, kisi)
    while lane.run_once():
        pass
    assert client.get(url(result, "/impedance"), params={"net": "V5"}).json()["precise"]


def test_impedance_that_found_no_free_emulator_is_tried_again(project, run):
    def busy(*_):
        raise execution.Busy("no time")

    result = run()
    assert field_jobs.FieldLane(project).run_once()
    assert field_jobs.ImpedanceLane(project, busy).run_once()
    assert field_store.impedance(project, NAME, result, "V5")["state"] == "waiting"
    assert field_jobs.ImpedanceLane(project, kisi).run_once()
    assert field_store.impedance(project, NAME, result, "V5")["state"] == "ready"


LEAVE_A_JOURNAL = """
import os, signal, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("PRAGMA cache_size=1")
db.execute("PRAGMA cache_spill=1")
db.execute("BEGIN IMMEDIATE")
db.execute(f"UPDATE {sys.argv[2]} SET summary = ?", ("x" * 3_000_000,))
os.kill(os.getpid(), signal.SIGKILL)
"""


def kill_a_writer(path: Path, table: str) -> None:
    """Leave what SIGKILL in the middle of a commit leaves: changed pages, and the journal to undo them."""
    subprocess.run([sys.executable, "-c", LEAVE_A_JOURNAL, str(path), table], check=False)
    assert path.with_name(path.name + "-journal").stat().st_size > 0


def test_a_writer_killed_in_a_commit_blocks_nothing(project, run):
    result = run()
    kill_a_writer(field_store.folder(project, NAME) / "fields.sqlite3", "fields")
    assert field_store.state(project, NAME, result)["state"] == "waiting"
    assert field_jobs.FieldLane(project).run_once()
    assert field_store.state(project, NAME, result)["state"] == "ready"
    kill_a_writer(field_store.folder(project, NAME).parent / "lab-results" / "results.sqlite3", "results")
    assert [entry["id"] for entry in lab_results.list_results(project, NAME)] == [result]
    assert lab_results.get_result(project, NAME, result)["id"] == result


def test_an_interrupted_first_request_blocks_nothing(project, run, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(field_store, "follow", lambda *_: None)
        first = run()
    database = field_store.folder(project, NAME) / "fields.sqlite3"
    database.parent.mkdir()
    database.touch()
    client = TestClient(create_app(project, "secret"), base_url="http://localhost", headers={"Authorization": "Bearer secret"})
    assert client.get(url(first)).json()["code"] == "NOT_CALCULATED"
    assert client.get(url(first, "/traces")).json() == {"traces": [], "moments": [], "reason": None}
    assert client.get(url(first, "/impedance?net=V5")).status_code == 200
    assert not field_jobs.FieldLane(project).run_once()
    assert not field_jobs.ImpedanceLane(project, kisi).run_once()
    second = run()
    assert field_store.state(project, NAME, second)["code"] == "QUEUED"
    database.write_bytes(b"")
    assert client.post(url(first), json={}).json()["code"] == "QUEUED"
    assert field_jobs.FieldLane(project).run_once()
    assert client.get(url(first)).json()["state"] == "ready"


def test_a_table_that_is_missing_from_a_filled_database_is_an_error(project, run):
    run()
    with pytest.raises(sqlite3.OperationalError):
        field_store.query(project, NAME, "SELECT * FROM misspelt")


def test_first_requests_at_the_same_moment_all_count(project, run, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(field_store, "follow", lambda *_: None)
        results = [run() for _ in range(4)]
    design = project.inspect(NAME)["design"]
    for _ in range(25):
        shutil.rmtree(field_store.folder(project, NAME), ignore_errors=True)
        errors, together = [], threading.Barrier(len(results))

        def ask(result, together=together, errors=errors):
            together.wait()
            try:
                field_store.follow(project, NAME, result, design)
            except Exception as error:  # noqa: BLE001 - the main thread reports it
                errors.append(repr(error))

        threads = [threading.Thread(target=ask, args=(result,), daemon=True) for result in results]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert not errors
        rows = field_store.query(project, NAME, "SELECT state FROM fields")
        assert sorted(row["state"] for row in rows) == ["none", "none", "none", "waiting"]


def test_an_interrupted_first_result_does_not_block_the_list(project, run):
    database = field_store.folder(project, NAME).parent / "lab-results" / "results.sqlite3"
    database.parent.mkdir()
    database.touch()
    assert lab_results.list_results(project, NAME) == []
    with pytest.raises(FileNotFoundError):
        lab_results.get_result(project, NAME, "0" * 64)
    assert [entry["id"] for entry in lab_results.list_results(project, NAME)] == []
    result = run()
    assert field_store.state(project, NAME, result)["state"] == "waiting"


def test_the_result_list_answers_when_the_field_states_cannot_be_read(project, run):
    result = run()
    (field_store.folder(project, NAME) / "fields.sqlite3").write_bytes(b"not a database" * 100)
    client = TestClient(create_app(project, "secret"), base_url="http://localhost", headers={"Authorization": "Bearer secret"})
    entry, = client.get(f"/api/projects/{NAME}/lab/results").json()["results"]
    assert (entry["id"], entry["fields"]) == (result, "none")


def stored_bytes(store) -> int:
    files = sum(path.stat().st_size for path in field_store.folder(store, NAME).iterdir() if path.suffix in field_store.FILES)
    rows = field_store.query(store, NAME, "SELECT length(payload) AS size FROM impedance WHERE payload IS NOT NULL")
    return files + sum(row["size"] for row in rows)


@pytest.mark.parametrize("end", ["refuse", "crash", "killed"])
def test_calculations_that_end_badly_keep_the_budget(project, run, monkeypatch, end):
    lane = field_jobs.FieldLane(project)
    run()
    assert lane.run_once()
    monkeypatch.setattr(field_store, "MAX_BYTES", stored_bytes(project) + 1)
    monkeypatch.setenv("FIELD_CALCULATION", end)
    for _ in range(5):
        run()
        assert lane.run_once()
        assert stored_bytes(project) <= field_store.MAX_BYTES


def test_impedance_keeps_the_budget_and_can_be_asked_again_after_its_removal(project, run, monkeypatch):
    def large(board, stack, nets, precise):
        return {"nets": {net: {"state": "ready", "segments": ["x" * 300_000]} for net in nets[:1]}}

    result = run()
    assert field_jobs.FieldLane(project).run_once()
    monkeypatch.setattr(field_store, "MAX_BYTES", 100_000)
    assert field_jobs.ImpedanceLane(project, large).run_once()
    assert stored_bytes(project) <= field_store.MAX_BYTES
    monkeypatch.setattr(field_store, "MAX_BYTES", 10**7)
    if field_store.state(project, NAME, result)["state"] == "none":
        field_store.start(project, NAME, result, {})
        assert field_jobs.FieldLane(project).run_once()
    field_store.start_impedance(project, NAME, result, "V5")
    lane = field_jobs.ImpedanceLane(project, kisi)
    while lane.run_once():
        pass
    assert field_store.impedance(project, NAME, result, "V5")["precise"]
    assert field_store.impedance(project, NAME, result, "GND")["reason"] == "This net has no trace that kisi can judge."


def test_asking_for_removed_impedance_brings_back_the_other_nets_too(project, run):
    result, lane = run(), field_jobs.ImpedanceLane(project, kisi)
    assert field_jobs.FieldLane(project).run_once()
    with field_store.transaction(project, NAME) as db:
        db.execute("DELETE FROM impedance")
    assert field_store.impedance(project, NAME, result, "V5")["state"] == "unavailable"
    field_store.start_impedance(project, NAME, result, "V5")
    assert lane.run_once() and lane.run_once()
    rows = field_store.query(project, NAME, "SELECT net, state FROM impedance ORDER BY net")
    assert [(row["net"], row["state"]) for row in rows] == [("*", "ready"), ("V5", "ready")]


def test_the_newest_files_stay_when_old_impedance_can_go(project, run, monkeypatch):
    lane = field_jobs.FieldLane(project)
    run()
    assert lane.run_once()
    assert field_jobs.ImpedanceLane(project, lambda *_: {"nets": {"V5": {"segments": ["x" * 300_000]}}}).run_once()
    monkeypatch.setattr(field_store, "MAX_BYTES", 200_000)
    result = run()
    assert lane.run_once()
    assert field_store.state(project, NAME, result)["state"] == "ready"
    assert stored_bytes(project) <= field_store.MAX_BYTES


def test_traces_of_another_method_are_not_served(project, run, monkeypatch):
    result = run()
    assert field_jobs.FieldLane(project).run_once()
    assert field_store.trace(project, NAME, result, "v:J1.1")
    monkeypatch.setattr(field_store, "_field_methods", lambda: "record-2 fields-1 ngspice-47")
    assert field_store.traces(project, NAME, result) == {"traces": [], "moments": [], "reason": None}
    with pytest.raises(FileNotFoundError):
        field_store.trace(project, NAME, result, "v:J1.1")
    field_store.start(project, NAME, result, {})
    assert field_store.traces(project, NAME, result)["traces"] == []
    assert field_jobs.FieldLane(project).run_once()
    assert field_store.traces(project, NAME, result)["traces"]


def test_traces_follow_the_chosen_connection(project, run):
    def current(pad: str) -> list[float]:
        body = field_store.trace(project, NAME, result, f"i:J1.{pad}")
        return np.frombuffer(body[24:], "<f4").tolist()

    result, lane = run(), field_jobs.FieldLane(project)
    assert lane.run_once()
    assert (current("1"), current("2")) == ([-1, -1, -1], [0, 0, 0])
    field_store.start(project, NAME, result, {"mesh_mm": 0.4})
    assert field_store.traces(project, NAME, result)["traces"], "another mesh does not change a trace"
    field_store.start(project, NAME, result, {"placement": {"source:supply": ["J1", "2"]}})
    assert field_store.traces(project, NAME, result)["traces"] == [], "traces of the other connection must not be shown"
    assert lane.run_once()
    assert (current("1"), current("2")) == ([0, 0, 0], [-1, -1, -1])


def test_a_stopped_calculation_gives_way_to_a_newer_request(project, run, monkeypatch):
    monkeypatch.setenv("FIELD_CALCULATION", "hang")
    first = run()
    lane = field_jobs.FieldLane(project)
    thread = threading.Thread(target=lane.work, daemon=True)
    thread.start()
    wait_for(lambda: field_store.state(project, NAME, first)["state"] == "calculating")
    second = run()
    lane.stop()
    thread.join(30)
    assert [field_store.state(project, NAME, result)["code"] for result in (first, second)] == ["REPLACED", "QUEUED"]


@pytest.mark.parametrize("asked_again", [False, True])
def test_interrupted_automatic_request_gives_way_unless_asked_again(project, run, asked_again):
    first = run()
    row, = field_store.query(project, NAME, "SELECT * FROM fields")
    field_store.update(project, NAME, row, state="calculating", attempts=1)
    second = run()
    if asked_again:
        assert field_store.start(project, NAME, first, {})["code"] == "QUEUED"
    lane = field_jobs.FieldLane(project)
    while lane.run_once():
        pass
    codes = {result: field_store.state(project, NAME, result)["code"] for result in (first, second)}
    assert codes == ({first: None, second: None} if asked_again else {first: "REPLACED", second: None})


def test_missing_data_is_calculated_again(project, run):
    result, lane = run(), field_jobs.FieldLane(project)
    assert lane.run_once()
    field_store.data_path(project, NAME, field_store._row(project, NAME, result)).unlink()
    assert field_store.state(project, NAME, result)["code"] == "EVICTED"
    assert field_store.start(project, NAME, result, {})["state"] == "waiting"
    assert lane.run_once()
    field_store.board_path(project, NAME, project.revision).unlink()
    assert field_store.state(project, NAME, result)["state"] == "ready"
    assert field_store.start(project, NAME, result, {})["state"] == "waiting", "impedance needs the board"
    assert lane.run_once()
    field_store.traces_path(project, NAME, field_store._row(project, NAME, result)).unlink()
    assert field_store.start(project, NAME, result, {})["state"] == "waiting", "the scope needs the traces"
    assert lane.run_once()
    assert field_store.traces(project, NAME, result)["traces"]


def test_traces_left_out_for_their_size_do_not_restart_the_calculation(project, run, monkeypatch):
    monkeypatch.setenv("FIELD_TRACE_BYTES", "100")
    result = run()
    assert field_jobs.FieldLane(project).run_once()
    listing = field_store.traces(project, NAME, result)
    assert (listing["traces"], listing["moments"]) == ([], []) and "not shown" in listing["reason"]
    assert field_store.start(project, NAME, result, {})["state"] == "ready"
    with pytest.raises(FileNotFoundError):
        field_store.trace(project, NAME, result, "v:J1.1")


@pytest.mark.parametrize(("container", "machine", "mib"), [
    (2048, 2048, 1152), (8192, 8192, 7296), (1024, 1024, 512), (None, 8192, 3072), (None, 131072, 32768)])
def test_the_memory_of_a_calculation_follows_that_of_its_container_or_machine(monkeypatch, container, machine, mib):
    monkeypatch.setattr(host, "container_memory_bytes", lambda: container and container * field_jobs.MIB)
    monkeypatch.setattr(host, "memory_bytes", lambda: machine * field_jobs.MIB)
    assert field_jobs.memory_limit() == mib * field_jobs.MIB


def test_a_child_that_closes_its_output_and_stays_is_ended(project, run, tmp_path, monkeypatch):
    script = tmp_path / "child.py"
    script.write_text("import os, sys, time\nsys.stdin.read()\nos.close(1)\ntime.sleep(60)\n")
    monkeypatch.setattr(field_jobs.FieldLane, "command", (sys.executable, str(script)))
    result, lane = run(), field_jobs.FieldLane(project)
    started = time.monotonic()
    assert lane.run_once()
    assert time.monotonic() - started < 50, "by itself the child would stay for 60 s"
    assert field_store.state(project, NAME, result)["code"] == "CRASHED"
    assert lane.child.poll() is not None


def test_a_killed_calculation_leaves_no_temporary_files(project, run, monkeypatch, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("TMPDIR", str(outside))
    monkeypatch.setenv("FIELD_CALCULATION", "litter")
    result = run()
    assert field_jobs.FieldLane(project).run_once()
    assert field_store.state(project, NAME, result)["code"] == "TOO_LARGE"
    assert list(outside.iterdir()) == []
    assert not list(field_store.folder(project, NAME).glob(".work-*"))


def test_an_idle_look_reads_only_what_changed(project, run, monkeypatch):
    lane = field_jobs.FieldLane(project)
    run()
    assert lane.run_once() and not lane.run_once()
    path = field_store.folder(project, NAME) / "fields.sqlite3"
    long_ago = time.time() - 60
    os.utime(path, (long_ago, long_ago))
    assert not lane.run_once()
    with monkeypatch.context() as patch:
        patch.setattr(field_store, "_read", lambda *_: pytest.fail("an unchanged project was read again"))
        assert not lane.run_once()
    run()
    assert lane.run_once()


def test_a_request_in_the_same_clock_tick_as_a_look_is_not_missed(project, run, monkeypatch):
    monkeypatch.setattr(field_store, "SETTLED_NS", 3600 * 10**9)  # So the look below is a recent one on any machine.
    lane, first = field_jobs.FieldLane(project), run()
    assert lane.run_once() and not lane.run_once()
    path = field_store.folder(project, NAME) / "fields.sqlite3"
    seen = path.stat().st_mtime_ns
    second = run()
    os.utime(path, ns=(seen, seen))
    assert lane.run_once()
    assert field_store.state(project, NAME, second)["state"] == "ready" and first != second


def url(result: str, rest: str = "/fields") -> str:
    return f"/api/projects/{NAME}/lab/results/{result}{rest}"


def test_routes_with_a_token(project, run):
    result = run()
    client = TestClient(create_app(project, "secret"), base_url="http://localhost")
    assert client.get(url(result)).status_code == 401
    assert client.post(url(result), json={}).status_code == 401
    client.headers["Authorization"] = "Bearer secret"
    assert client.get(url(result)).json()["state"] == "waiting"
    assert client.get(url(result, "/fields/data")).status_code == 404
    assert client.get(url(result, "/traces")).json() == {"traces": [], "moments": [], "reason": None}
    refused = client.post(url(result), json={"mesh_mm": -1})
    assert refused.status_code == 400 and "mesh_mm" in refused.json()["detail"]
    assert client.post(url(result), content=b"{").status_code == 400
    assert client.post(url(result), content=b"x" * 70000).status_code == 413
    assert client.post(url(result), json={"detail": "fine"}).json()["options"] == {"detail": "fine"}
    assert field_jobs.FieldLane(project).run_once()
    state = client.get(url(result)).json()
    assert set(state) == {"state", "code", "reason", "ended_by", "needs_seconds", "elapsed_s", "limit_s", "project_limit_s", "ahead",
                          "progress", "options", "summary", "data_id", "earlier"}
    data = client.get(url(result, "/fields/data"))
    assert data.headers["content-type"] == "application/octet-stream" and data.content.startswith(b"TRCF")
    listed = client.get(url(result, "/traces")).json()
    assert [trace["id"] for trace in listed["traces"]] == ["v:J1.1", "v:J2.1", "i:J2.1", "i:J1.1", "i:J1.2"]
    assert listed["moments"][0]["trace"] == "v:J2.1"
    trace = client.get(url(result, "/traces/v:J1.1")).content
    assert np.frombuffer(trace[:24], "<f8").tolist() == [0.0, 0.1, 0.3]
    assert np.frombuffer(trace[24:], "<f4") == pytest.approx([6.0, 6.1, 6.3])
    assert client.get(url(result, "/traces/v:J9.1")).status_code == 404
    assert client.get(url("0" * 64)).status_code == client.get(url("..")).status_code == 404
    assert client.get(url(result, "/impedance"), params={"net": "V5"}).json()["state"] == "waiting"
    assert client.get(url(result, "/impedance"), params={"net": "NOPE"}).status_code == 404
    results = client.get(f"/api/projects/{NAME}/lab/results").json()["results"]
    assert [entry["fields"] for entry in results] == ["ready"]


@pytest.fixture
def hosted(identity_db, project, tmp_path, monkeypatch):
    """A site with accounts and the project of its owner: the store, a client for each person, and the revision."""
    from tracecad.identity.auth import bootstrap

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    password = "synthetic test passphrase"
    bootstrap(identity_db, "owner@example.org", password, "Owner")
    store = Store(tmp_path / "hosted")
    app = create_app(store, None, identity_db=identity_db)
    people = {role: TestClient(app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
              for role in ("owner", "editor", "viewer", "stranger")}
    owner = people["owner"]
    assert owner.post("/api/auth/login", json={"email": "owner@example.org", "password": password}).is_success
    for role in ("editor", "viewer", "stranger"):
        email = f"{role}@example.org"
        invite = owner.post("/api/admin/invitations", json={"email": email}).json()
        assert people[role].post("/api/auth/accept", json={
            "token": invite["token"], "password": password, "display_name": role}).is_success
        assert people[role].post("/api/auth/login", json={"email": email, "password": password}).is_success
    revision = owner.post("/api/snapshots", json={"design": feed_design(), "expected": None}).json()["revision"]
    for role in ("editor", "viewer"):
        assert owner.post(f"/api/projects/{NAME}/members", json={"email": f"{role}@example.org", "role": role}).is_success
    return store, people, revision


def test_viewers_read_members_start_and_strangers_see_nothing(identity_db, hosted, monkeypatch):
    from tracecad.identity.db import connect

    store, people, revision = hosted
    owner = people["owner"]
    numbers = iter(range(100))
    monkeypatch.setattr(lab, "_analyze", lambda *_: report(next(numbers)))
    for _ in range(31):
        assert owner.post(f"/api/projects/{NAME}/lab", json={"revision": revision, "settings": {}}).is_success
    result = lab_results.list_results(store, NAME)[0]["id"]
    body = {"revision": revision, "kind": "checks"}
    assert [owner.post(f"/api/projects/{NAME}/jobs", json=body).status_code for _ in range(3)] == [200, 200, 409]
    with connect(identity_db) as conn:
        kinds = {row["job_kind"] for row in conn.execute("SELECT job_kind FROM job_usage").fetchall()}
    assert kinds == {"simulation:lab", "checks"}
    monkeypatch.setattr(Jobs, "is_pending", lambda self: False)
    assert field_jobs.FieldLane(store).run_once()
    reads = ("/fields", "/fields/data", "/traces", "/traces/v:J1.1", "/impedance?net=V5")
    for role, status in (("owner", 200), ("editor", 200), ("viewer", 200), ("stranger", 404)):
        assert [people[role].get(url(result, path)).status_code for path in reads] == [status] * 5, role
    for role, status in (("editor", 200), ("viewer", 403), ("stranger", 404)):
        assert people[role].post(url(result, "/impedance?net=V5")).status_code == status, role
        assert people[role].post(url(result), json={"mesh_mm": 0.4}).status_code == status, role
    assert owner.post(f"/api/projects/{NAME}/access", json={"general_access": "viewer"}).is_success
    assert people["stranger"].get(url(result)).status_code == 200
    assert people["stranger"].post(url(result), json={}).status_code == 403


def test_agents_and_the_command_line_get_the_ranked_places_as_text(project, run, monkeypatch, capsys):
    from test_mcp import call

    from tracecad import cli
    from tracecad.mcp_server import create_server

    server = create_server(project)
    with pytest.raises(Exception, match="no stored Lab result"):
        call(server, "lab_fields", name=NAME)
    result = run()
    assert call(server, "lab_fields", name=NAME)["state"] == "waiting"
    assert call(server, "lab_fields_run", name=NAME, options={"mesh_mm": 0.4})["options"] == {"mesh_mm": 0.4}
    monkeypatch.setenv("TRACE_HOME", str(project.root))
    monkeypatch.setattr(sys, "argv", ["tracecad", "fields", NAME])
    with pytest.raises(SystemExit) as ended:
        cli.main()
    assert ended.value.code == 1 and "waiting" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["tracecad", "fields", NAME, "--result", result, "--options", "{}"])
    with pytest.raises(SystemExit) as ended:
        cli.main()
    text = capsys.readouterr().out
    assert ended.value.code == 0
    line = "1. V5 from J1.1 to J2.1: 75.3 mV at 200 µs. At (12.50, 8.00) mm on F.Cu."
    assert line in text and "GND: approximate, ideal net" in text and "not measured" in text
    answer = call(server, "lab_fields", name=NAME)
    assert (answer["state"], answer["result_id"]) == ("ready", result) and line in answer["text"]
    single = call(server, "lab_fields", name=NAME, net="GND")
    assert "No ranked place on GND" in single["text"] and single["impedance"]["state"] == "waiting"


def test_other_circuits_get_no_field_storage(tmp_path):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    run_report(store, "led-circuit", revision, {})
    assert not field_store.folder(store, "led-circuit").exists()
    assert field_store.state(store, "led-circuit", field_store.newest(store, "led-circuit"))["code"] == "BUILT_IN_MODEL"


def test_the_worker_runs_both_lanes_and_stops_them(project, run):
    result = run()
    with field_jobs.lanes(project):
        wait_for(lambda: field_store.state(project, NAME, result)["state"] == "ready")
    assert not [thread for thread in threading.enumerate() if thread.name == "FieldLane"]
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


@pytest.mark.parametrize("diagnostic", [True, False])
def test_a_companion_bench_reads_its_record_with_the_pinned_suite_and_is_not_reported_as_unreproduced(
        tmp_path, monkeypatch, diagnostic):
    import hashlib

    from tracecad.sim import diagnostic_suite

    digest = "e" * 64
    spec = {"testbenches": [{"id": "wide", "analysis": "op"}], "requirements": {}}
    report = {"waveform_sha256": "1" * 64, "compiled_sha256": "2" * 64}
    if diagnostic:
        report |= {"purpose": "diagnostic", "diagnostic_suite_digest": digest}
    monkeypatch.setattr(lab_results, "get_result", lambda *_: {"report": report})
    snapshots = []

    def snapshot(_store, _name, requested):
        snapshots.append(requested)
        return {"revision": "revision", "spec": spec}

    monkeypatch.setattr(diagnostic_suite, "get_snapshot", snapshot)
    raw = tmp_path / "record.raw"
    raw.write_bytes(b"plot")
    proof = {"sha256": hashlib.sha256(b"plot").hexdigest(), "rows": 1, "share": None, **report}
    entry = tmp_path / "record.json"
    entry.write_text(json.dumps(proof))
    monkeypatch.setattr(field_store, "missing_record", lambda *_: None)
    monkeypatch.setattr(field_store, "record_paths", lambda *_: (raw, entry))
    seen = []

    def read(design, settings, plot, found, **companion):
        seen.append(companion)
        return "the record"

    engine = SimpleNamespace(bytes_per_row=lambda *_, **__: 8, read=read)
    request = {"root": str(tmp_path), "name": "project", "result": "r" * 32, "revision": "revision", "settings": {"bench": "wide"},
               "memory_bytes": 10**9}
    found, _ = field_jobs.Currents(request, {}, None, lambda *_, **__: None, engine).record()
    assert found == "the record"
    if diagnostic:
        assert snapshots == [digest]
        assert seen == [{"diagnostic_spec": spec, "diagnostic_suite_digest": digest}]
    else:
        assert snapshots == [] and seen == [{}]


def test_pinned_diagnostic_suite_is_used_for_field_placement(tmp_path):
    from test_lab_runs import NAME, general_store

    from tracecad.sim import diagnostic_suite as suites
    from tracecad.sim import placement

    store = general_store(tmp_path)
    revision = store.revision
    design = store.inspect(NAME, revision)["design"]
    bench = {"id": "wide", "analysis": "op",
             "sources": [{"id": "supply", "kind": "dc", "net": "VIN24", "value": 24}],
             "probes": [{"id": "output", "kind": "voltage", "net": "OUT5"}]}
    snapshot = suites.apply(store, NAME, revision, {"testbenches": [bench], "requirements": {}})
    pinned = suites.get_snapshot(store, NAME, snapshot["digest"])
    extra = {"diagnostic_spec": pinned["spec"], "diagnostic_suite_digest": snapshot["digest"]}
    settings = {"bench": "wide"}
    engine = SimpleNamespace(place=placement.place)
    placed, ignored = field_jobs._place(engine, design, settings, {}, extra)
    assert placed and not ignored
    first = placed[0]
    again, ignored = field_jobs._place(engine, design, settings, {first.id: first.candidates[0]}, extra)
    assert again and not ignored


@pytest.mark.parametrize("diagnostic", [True, False])
def test_run_request_forwards_pinned_companion_to_placement_and_traces(tmp_path, monkeypatch, diagnostic):
    import hashlib

    from test_lab_runs import NAME, general_store

    from tracecad.sim import diagnostic_suite, placement

    store = general_store(tmp_path)
    revision = store.revision
    design = store.inspect(NAME, revision)["design"]
    bench = {"id": "wide", "analysis": "op",
             "sources": [{"id": "supply", "kind": "dc", "net": "VIN24", "value": 24}],
             "probes": [{"id": "output", "kind": "voltage", "net": "OUT5"}]}
    snapshot = diagnostic_suite.apply(store, NAME, revision, {"testbenches": [bench], "requirements": {}})
    pinned = diagnostic_suite.get_snapshot(store, NAME, snapshot["digest"])
    expected = {"diagnostic_spec": pinned["spec"], "diagnostic_suite_digest": snapshot["digest"]} if diagnostic else {}
    settings = {"bench": "wide" if diagnostic else design["simulation_spec"]["testbenches"][0]["id"]}
    report = {"waveform_sha256": "1" * 64, "compiled_sha256": "2" * 64}
    if diagnostic:
        report.update(purpose="diagnostic", diagnostic_suite_digest=snapshot["digest"])
    monkeypatch.setattr(lab_results, "get_result", lambda *_: {"report": report})
    raw = tmp_path / "record.raw"
    raw.write_bytes(b"plot")
    proof = {"sha256": hashlib.sha256(b"plot").hexdigest(), "rows": 1, "share": None, **report}
    proof_file = tmp_path / "record.json"
    proof_file.write_text(json.dumps(proof))
    monkeypatch.setattr(field_store, "missing_record", lambda *_: None)
    monkeypatch.setattr(field_store, "record_paths", lambda *_: (raw, proof_file))
    monkeypatch.setattr(field_store, "time_limit", lambda *_: 10)
    monkeypatch.setattr(field_jobs.field_traces, "write", lambda *_: None)
    monkeypatch.setattr(field_jobs, "_limit_memory", lambda *_: None)

    seen = {}
    record = SimpleNamespace(moved=lambda _placed: record)

    def place(design, settings, overrides, **kwargs):
        seen.setdefault("place", []).append(kwargs)
        return placement.place(design, settings, overrides, **kwargs)

    def trace_call(name):
        def call(_design, _settings, _record, **kwargs):
            seen[name] = kwargs
            return []
        return call

    found = SimpleNamespace(summary={}, write=lambda *_args, **_kwargs: None)
    engine = SimpleNamespace(read=lambda *_args, **_kwargs: record, bytes_per_row=lambda *_args, **_kwargs: 8,
                             place=place, traces=trace_call("traces"), moments=trace_call("moments"),
                             options=lambda options: options, calculate=lambda *_args: found)
    board = tmp_path / "source-board.kicad_pcb"
    board.write_text("board")
    request = {"root": str(tmp_path), "name": NAME, "result": "r" * 32, "revision": revision,
               "source": str(store.source(NAME, revision)), "work": str(tmp_path), "settings": settings,
               "row": {"limit_s": 10}, "spent_s": 0, "options": {}, "traces_key": "key",
               "filled": str(board), "memory_bytes": 10**9, "threads": 1, "room_bytes": 10**9}
    events = []
    field_jobs.run_request(request, lambda event, **_kwargs: events.append(event), engine)
    assert seen == {"place": [expected], "traces": expected, "moments": expected}
    assert events[-1] == "done"


@pytest.mark.parametrize("failure", ["missing", "corrupt"])
def test_unavailable_snapshot_blob_is_not_reproduced(tmp_path, monkeypatch, failure):
    from test_lab_runs import NAME, general_store

    from tracecad.sim import diagnostic_suite

    store = general_store(tmp_path)
    bench = {"id": "wide", "analysis": "op",
             "probes": [{"id": "output", "kind": "voltage", "net": "OUT5"}]}
    saved = diagnostic_suite.apply(store, NAME, store.revision, {"testbenches": [bench], "requirements": {}})
    blob = store.diagnostic_suites_dir(NAME) / "snapshots" / f"{saved['digest']}.json"
    if failure == "missing":
        blob.unlink()
    else:
        blob.chmod(0o600)
        blob.write_text("corrupt")
    monkeypatch.setattr(lab_results, "get_result", lambda *_: {
        "report": {"purpose": "diagnostic", "diagnostic_suite_digest": saved["digest"]}})
    request = {"root": str(tmp_path), "name": NAME, "result": "r" * 32, "revision": store.revision}
    currents = field_jobs.Currents(request, {}, None, lambda *_: pytest.fail("unexpected event"), None)
    with pytest.raises(field_jobs.Refused) as caught:
        currents.record()
    assert caught.value.reason.code == field_store.Code.NOT_REPRODUCED


@pytest.mark.parametrize("failure", ["missing", "corrupt", "revision"])
def test_unavailable_pinned_suite_refuses_without_retry_or_recording(tmp_path, monkeypatch, failure):
    import io

    from tracecad.sim import diagnostic_suite

    calls = []
    events = []
    monkeypatch.setattr(lab_results, "get_result", lambda *_: {
        "report": {"purpose": "diagnostic", "diagnostic_suite_digest": "a" * 64}})

    def snapshot(*args):
        calls.append(args)
        if failure == "missing":
            raise FileNotFoundError("missing blob")
        if failure == "corrupt":
            raise sqlite3.DatabaseError("corrupt index")
        return {"revision": "other", "spec": {}}

    def unexpected(*_args):
        pytest.fail("must not load the current suite or read a record")

    monkeypatch.setattr(diagnostic_suite, "get_snapshot", snapshot)
    monkeypatch.setattr(diagnostic_suite, "current", unexpected)
    monkeypatch.setattr(field_store, "missing_record", unexpected)
    request = {"root": str(tmp_path), "name": "project", "result": "r" * 32, "revision": "revision"}
    currents = field_jobs.Currents(request, {}, None, lambda *args, **kwargs: events.append((args, kwargs)), None)
    with pytest.raises(field_jobs.Refused) as caught:
        currents.record()
    assert caught.value.reason.code == field_store.Code.NOT_REPRODUCED
    assert len(calls) == 1
    assert events == []

    source = tmp_path / "source"
    source.mkdir()
    (source / "design.json").write_text("{}")
    request.update({"source": str(source), "work": str(tmp_path), "settings": {}, "row": {"limit_s": 1},
                    "spent_s": 0, "worker": 1})
    output = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    monkeypatch.setattr(field_jobs, "_end_with", lambda *_: None)
    monkeypatch.setattr(field_jobs, "_yield_to_others", lambda: None)
    monkeypatch.setattr(field_jobs.os, "dup", lambda *_: 1)
    monkeypatch.setattr(field_jobs.os, "dup2", lambda *_: None)
    monkeypatch.setattr(field_jobs.os, "fdopen", lambda *_: output)
    calls.clear()
    field_jobs.main(lambda: None)
    event = json.loads(output.getvalue())
    assert event["event"] == "refused" and event["code"] == "NOT_REPRODUCED"
    assert len(calls) == 1
