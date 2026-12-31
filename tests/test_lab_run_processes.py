"""Lab runs of several processes on one store: Stop and more time from outside, and what is found after kill -9."""

import json
import select
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from lab_run_fakes import NAME, REPORT, Solver, ordered, runs_with, saved_project, until

from tracecad import field_store, lab_results, lab_runs
from tracecad.lab_runs import answers, ending, rows, running
from tracecad.sim import tools

SCRIPT = Path(__file__).with_name("lab_run_process.py")


@pytest.fixture
def store(tmp_path):
    return saved_project(tmp_path)


@pytest.fixture
def program(store):
    """Start a process with one run; returns the process and the id of its run."""
    started = []

    def start(killed_at="never", kind="lab"):
        process = subprocess.Popen([sys.executable, str(SCRIPT), str(store.root), store.revision, killed_at, kind],
                                   stdout=subprocess.PIPE, text=True)
        started.append(process)
        ready, _, _ = select.select([process.stdout], [], [], 30)
        assert ready, "child did not report its run ID within 30 seconds"
        line = process.stdout.readline()
        assert line or killed_at == "after the take-over", (
            f"child exited before reporting its run ID (returncode={process.poll()})"
        )
        return process, line.strip()

    yield start
    for process in started:
        process.kill()
        process.wait()
        process.stdout.close()


def locks(store) -> list[str]:
    return sorted(path.name for path in (Path(store.root) / "locks").glob("*lab-*"))


def folders(store) -> list[Path]:
    return [path for path in rows.folder(store, NAME).iterdir() if path.is_dir()]


def test_stop_and_more_time_reach_a_run_of_another_process(store, program):
    process, run_id = program()
    here = runs_with(store)
    seen = answers.described(here.find(NAME, run_id))
    assert seen["state"] == "running" and seen["max_seconds"] == 600.0
    lab_runs.set_limit(store, NAME, 900)
    lab_runs.set_limit(store, NAME, 1200, run_id)
    assert here.find(NAME, run_id)["max_seconds"] == 1200.0
    began = time.monotonic()
    here.stop(NAME, run_id, "maria")
    row = until(lambda: (row := here.find(NAME, run_id))["state"] == "stopped" and row)
    assert time.monotonic() - began < 3
    assert row["stop_by"] == "maria" and row["max_seconds"] == 1200.0
    assert process.wait(5) == 0
    assert until(lambda: locks(store) == []) and folders(store) == [], "an orderly end leaves nothing"


@pytest.mark.parametrize("killed_at", ["while running", "while waiting", "while paused", "before the id", "after the id"])
def test_a_run_whose_process_was_killed_is_interrupted(store, program, killed_at):
    process, run_id = program(killed_at)
    assert process.wait(10) == -signal.SIGKILL
    here = runs_with(store)
    seen = answers.described(here.find(NAME, run_id))
    assert seen["state"] == "interrupted"
    assert seen["reason"] == {"code": "INTERRUPTED", "text": "The program that ran it has ended. There is no result."}
    assert seen["result"] is None and lab_results.list_results(store, NAME) == []
    assert run_id in {run["id"] for run in here.listed(NAME)}
    assert here.listed(NAME)[0]["state"] != "running"
    assert locks(store) == [f"lab-{here.owner}.lock"] and folders(store) == []


@pytest.mark.parametrize("killed_at", ["after the result", "after the record", "after the field request", "after the submission",
                                       "before done", "after done"])
def test_a_stored_result_is_never_called_missing(store, program, monkeypatch, killed_at):
    process, run_id = program(killed_at, ending.SUBMISSION)
    assert process.wait(10) == -signal.SIGKILL
    steps = []
    monkeypatch.setattr(field_store, "keep_record", lambda *_: steps.append("record"))
    monkeypatch.setattr(field_store, "follow", lambda *_: steps.append("follow"))
    here = runs_with(store)
    row = here.find(NAME, run_id)
    assert row["state"] == "done" and row["reason"] is None
    assert row["result"] in lab_results.ids(store, NAME)
    assert steps == ([] if killed_at == "after done" else ["record", "follow"])
    answer = answers.answer(store, NAME, row, hosted=False)
    assert answer["id"] == row["submitted"] and answer["status"] == "simulated"
    assert here.owner
    assert locks(store) == [f"lab-{here.owner}.lock"] and folders(store) == []
    here.find(NAME, run_id)
    assert len(steps) in (0, 2), "once is enough"


@pytest.mark.parametrize("killed_at", ["while running", "after the result"])
def test_a_reader_that_lives_already_clears_up_after_a_killed_process(store, program, killed_at):
    here = runs_with(store)
    assert here.owner
    process, run_id = program(killed_at)
    assert process.wait(10) == -signal.SIGKILL
    assert len(folders(store)) == 1 and len(locks(store)) == 2
    assert here.find(NAME, run_id)["state"] == ("done" if killed_at == "after the result" else "interrupted")
    assert locks(store) == [f"lab-{here.owner}.lock"] and folders(store) == []


def test_a_settler_that_is_killed_is_settled_by_the_next(store, program):
    process, run_id = program("after the result")
    assert process.wait(10) == -signal.SIGKILL
    settler, _ = program("after the take-over")
    assert settler.wait(10) == -signal.SIGKILL
    before = rows.read(store, NAME, "id = ?", (run_id,))[0]
    assert before["state"] == "running" and before["owner"] != before["home"]
    here = runs_with(store)
    assert here.find(NAME, run_id)["state"] == "done"
    assert locks(store) == [f"lab-{here.owner}.lock"] and folders(store) == []


def test_two_settlers_do_the_steps_once(store, program, monkeypatch):
    process, run_id = program("after the result")
    assert process.wait(10) == -signal.SIGKILL
    steps = []
    monkeypatch.setattr(field_store, "keep_record", lambda *_: steps.append("record"))
    monkeypatch.setattr(field_store, "follow", lambda *_: (steps.append("follow"), time.sleep(0.1)))
    row = rows.read(store, NAME, "id = ?", (run_id,))[0]
    owners = [rows.Owner(store) for _ in range(4)]
    together = threading.Barrier(4, timeout=30)

    def settle(owner):
        together.wait()
        ending.settle(store, NAME, row, owner.id, lambda *_: steps.append("usage"), lambda: False)

    threads = [threading.Thread(target=settle, args=(owner,)) for owner in owners]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert all(not thread.is_alive() for thread in threads), "settlers did not finish"
    finally:
        together.abort()
        for thread in threads:
            if thread.ident is not None:
                thread.join(timeout=30)
    assert steps == ["record", "follow"]
    assert rows.read(store, NAME, "id = ?", (run_id,))[0]["state"] == "done"


def test_a_starting_process_leaves_living_ones_alone(store, program):
    process, run_id = program()
    here = runs_with(store)
    assert here.owner
    assert here.find(NAME, run_id)["state"] == "running"
    assert len(locks(store)) == 2 and len(folders(store)) == 1
    here.stop(NAME, run_id)
    process.wait(5)


def test_a_lock_file_has_its_name_only_once_it_is_locked(tmp_path, monkeypatch):
    seen = []
    rename = rows.os.rename

    def watched(source, target):
        seen.append((rows._is_free(Path(source)), Path(target).exists()))
        rename(source, target)

    store = saved_project(tmp_path)
    monkeypatch.setattr(rows.os, "rename", watched)
    owner = rows.Owner(store)
    assert seen == [(False, False)]
    assert rows.is_alive(store, owner.id)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], close_fds=False)
    try:
        owner._lock.close()
        # The child lives on without the lock. Popen can return a moment before the child has closed its copy.
        until(lambda: not rows.is_alive(store, owner.id))
    finally:
        child.kill()
        child.wait()


def test_the_server_says_that_it_restarted(store, program):
    process, run_id = program("while running")
    process.wait(10)
    with rows.existing(store, NAME) as db:
        db.execute("UPDATE runs SET on_server = 1")
    here = running.Runs(store)
    here.settle_at_start()
    until(lambda: here.listed(NAME)[0]["state"] == "interrupted")
    row = rows.read(store, NAME, "id = ?", (run_id,))[0]
    assert json.loads(row["reason"])["text"] == "The server restarted while it ran. There is no result."


def record_of(store, run_row) -> dict:
    return tools.read_result(store, NAME, run_row["submitted"], store.revision)


def test_a_recovered_submission_is_the_record_a_normal_end_writes(store):
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver, kind=ending.SUBMISSION))
    solver.finish()
    run.finished.result(5)
    normal = runs.find(NAME, run.id)
    assert normal["state"] == "done" and normal["result"] in lab_results.ids(store, NAME)
    # Settling a run whose submission is missing takes the same step, from the stored result alone.
    recovered = ending._submission(store, NAME, {**normal, "submitted": None})["submitted"]
    assert recovered == normal["submitted"]
    assert record_of(store, {**normal, "submitted": recovered})["lab_result"] == normal["result"]


def test_settle_publishes_the_same_submission_as_normal_completion(store, program, monkeypatch):
    process, run_id = program("after the result", ending.SUBMISSION)
    assert process.wait(10) == -signal.SIGKILL
    row = rows.read(store, NAME, "id = ?", (run_id,))[0]
    report = lab_results.get_result(store, NAME, row["result"])["report"]
    normal_id = ending.submit(store, NAME, row["revision"], json.loads(row["settings"]),
                              report, lab_result=row["result"])
    summary_path = Path(store.root) / "simulation-results" / NAME / row["revision"] / f"{normal_id}.json"
    expected_bytes = summary_path.read_bytes()
    summary_path.unlink()
    monkeypatch.setattr(field_store, "keep_record", lambda *_: None)
    monkeypatch.setattr(field_store, "follow", lambda *_: None)
    owner = rows.Owner(store)
    ending.settle(store, NAME, row, owner.id, lambda *_: None, lambda: False)
    settled = rows.read(store, NAME, "id = ?", (run_id,))[0]
    assert settled["state"] == "done"
    assert settled["submitted"] == normal_id
    assert summary_path.read_bytes() == expected_bytes
    assert record_of(store, settled)["lab_result"] == row["result"]


def test_two_submissions_name_their_own_lab_results_in_any_order(store):
    runs = runs_with(store, places=2)
    first = Solver(report={**REPORT, "settings": {"bench": "b", "corner": "one"}})
    second = Solver(report={**REPORT, "settings": {"bench": "b", "corner": "two"}})
    early = runs.start(ordered(store, first, kind=ending.SUBMISSION))
    late = runs.start(ordered(store, second, kind=ending.SUBMISSION))
    second.finish()
    late.finished.result(5)
    first.finish()
    early.finished.result(5)
    stored = lab_results.ids(store, NAME)
    for run in (early, late):
        answer = answers.answer(store, NAME, runs.find(NAME, run.id), hosted=False)
        assert answer["lab_result"] == run.result in stored
        assert answer["id"] == runs.find(NAME, run.id)["submitted"]
        assert tools.read_result(store, NAME, answer["id"], store.revision)["lab_result"] == run.result
    assert early.result != late.result


def test_a_private_submission_names_no_lab_result(store):
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver, kind=ending.SUBMISSION, is_private=True))
    solver.finish()
    run.finished.result(5)
    row = runs.find(NAME, run.id)
    assert row["result"] not in lab_results.ids(store, NAME)
    assert record_of(store, row)["lab_result"] is None


def test_a_result_too_large_to_store_names_no_lab_result(store, monkeypatch):
    monkeypatch.setattr(lab_results, "is_too_large", lambda body: True)
    runs, solver = runs_with(store), Solver()
    run = runs.start(ordered(store, solver, kind=ending.SUBMISSION))
    solver.finish()
    run.finished.result(5)
    row = runs.find(NAME, run.id)
    assert row["result"] not in lab_results.ids(store, NAME)
    assert record_of(store, row)["lab_result"] is None
