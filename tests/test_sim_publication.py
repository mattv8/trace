"""Offline report publication and Stop arbitration."""

import asyncio
import subprocess
import sys
import threading
import time
from dataclasses import replace

import pytest
from lab_run_fakes import (
    NAME,
    REPORT,
    Solver,
    ordered,
    row_of,
    runs_with,
    saved_project,
)

from tracecad import lab_results
from tracecad.lab_runs import answers, ending, rows, running
from tracecad.lab_runs.run import Run


def _start(store, order):
    """Use a controlled solver, with the same reservation and durable start as the offline worker."""
    runs = runs_with(store)
    runs.offline = True
    run = Run(order, None, None if order.is_built_in else 600, has_row=True)
    row = {**runs.row(run), "owner": rows.QUEUE, "home": rows.QUEUE, "on_server": rows.OFFLINE}
    rows.insert(store, NAME, row, payload="{}")
    assert rows.reserve(store, NAME, run.id, runs.owner)
    runs._enter(run)
    return run


@pytest.fixture
def passive(tmp_path):
    store = saved_project(tmp_path)
    ready, release = threading.Event(), threading.Event()

    def work():
        ready.set()
        assert release.wait(5)
        return REPORT

    run = _start(store, ordered(store, work, profile="legacy-passive"))
    assert ready.wait(5)
    yield store, run, release
    release.set()


def test_failed_offline_report_is_not_advertised(passive, monkeypatch):
    store, run, release = passive
    monkeypatch.setattr(running, "STORE_SECONDS", 0.02)
    monkeypatch.setattr(running, "STORE_AGAIN_SECONDS", 0.001)
    monkeypatch.setattr(ending, "write_report", lambda *args: (_ for _ in ()).throw(OSError("unavailable")))
    release.set()
    run.finished.result(5)
    row = row_of(store, run)
    assert row["report_until"] is None
    assert row["state"] != "done"


def test_passive_stop_from_another_process_wins(passive):
    store, run, release = passive
    subprocess.run(
        [sys.executable, "-c",
         ("from tracecad.store import Store; from tracecad.lab_runs import rows; import sys; "
          "rows.ask_to_stop(Store(sys.argv[1]), sys.argv[2], sys.argv[3], 'other')"),
         str(store.root), NAME, run.id],
        check=True,
    )
    release.set()
    run.finished.result(5)
    row = row_of(store, run)
    assert row["state"] == "stopped"
    assert row["stop_by"] == "other"
    assert row["result"] is None


def test_offline_report_retries_transient_write_failure(passive, monkeypatch):
    store, run, release = passive
    write_report = ending.write_report
    attempts = 0

    def flaky_write(*args):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("transient")
        write_report(*args)

    monkeypatch.setattr(ending, "write_report", flaky_write)
    monkeypatch.setattr(running, "STORE_AGAIN_SECONDS", 0.001)
    release.set()
    run.finished.result(5)
    row = row_of(store, run)
    assert row["state"] == "done"
    assert ending.read_report(store, NAME, row) == REPORT


def test_unstored_lab_result_without_report_ends_failed(tmp_path, monkeypatch):
    store = saved_project(tmp_path)
    solver = Solver()
    run = _start(store, ordered(store, solver))
    assert solver.has_begun.wait(5)
    monkeypatch.setattr(running, "STORE_SECONDS", 0.02)
    monkeypatch.setattr(running, "STORE_AGAIN_SECONDS", 0.001)
    monkeypatch.setattr(lab_results, "remember", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("unavailable")))
    monkeypatch.setattr(ending, "write_report", lambda *args: (_ for _ in ()).throw(OSError("unavailable")))
    solver.finish()
    run.finished.result(5)
    row = row_of(store, run)
    assert row["state"] == "failed"
    assert row["result"] is None and row["report_until"] is None


def test_remote_submission_uses_summary_without_report(tmp_path, monkeypatch):
    store = saved_project(tmp_path)
    order = replace(ordered(store, lambda: REPORT), kind=ending.SUBMISSION)
    run = Run(order, None, 10)
    row = {"id": run.id, "state": "done", "kind": ending.SUBMISSION, "submitted": "summary"}
    monkeypatch.setattr(answers, "public_row", lambda *args: row)
    monkeypatch.setattr(answers, "report_of", lambda *args: pytest.fail("read waveform"))
    result = asyncio.run(answers._remote_answer(store, run, time.monotonic() + 5))
    assert result.state == "done"
