import os
import shutil
import signal
import sqlite3
import subprocess
import time

import pytest

from tracecad import cli, lab_results
from tracecad.lab_runs import rows, runs_of, worker
from tracecad.lab_runs.running import Runs
from tracecad.sim import batch_ledger, batch_orders, batch_runner, batch_spec
from tracecad.store import Store


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_offline_worker_publishes_claimed_batch_result(tmp_path):
    store = Store(tmp_path)
    revision = store.save(cli.example("amplifier"), None)["revision"]
    selection = batch_spec.selection(revision, [batch_spec.Case(bench="operating-point")], None)
    source = batch_spec.prepare(store, "amplifier", selection)[0]
    book = batch_ledger.ledger(store, "amplifier")
    batch_id, _ = book.create("request", selection, [source], "owner")
    case = book.claim(batch_id, "owner", "a" * 32)
    design = batch_spec.verify(store, "amplifier", source)
    order = batch_orders.make(book, "amplifier", batch_id, case, source, design)
    process = subprocess.Popen(["tracecad", "sim-worker"], env={**os.environ, "TRACE_HOME": str(store.root)})
    runs = Runs(store)
    runs.remote = True
    try:
        deadline = time.monotonic() + 30
        while not worker.available(store) and time.monotonic() < deadline:
            assert process.poll() is None
            time.sleep(0.05)
        assert worker.available(store)
        assert runs.start(order) is not None
        while book.case(batch_id, 0)["status"] == "running" and time.monotonic() < deadline:
            assert process.poll() is None
            time.sleep(0.05)
        result = book.case(batch_id, 0)
        assert result["status"] == "pass", result
        assert result["result_id"] in lab_results.ids(store, "amplifier")
        with sqlite3.connect(lab_results._path(store, "amplifier")) as db:
            assert db.execute("SELECT bulk FROM results WHERE id=?", (result["result_id"],)).fetchone() == (1,)
    finally:
        process.terminate()
        process.wait(timeout=10)
        runs.release()


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_resume_reattaches_queued_order_after_worker_restart(tmp_path):
    store = Store(tmp_path)
    revision = store.save(cli.example("amplifier"), None)["revision"]
    selection = batch_spec.selection(revision, [batch_spec.Case(bench="operating-point")], None)
    source = batch_spec.prepare(store, "amplifier", selection)[0]
    book = batch_ledger.ledger(store, "amplifier")
    owner = rows.Owner(store)
    batch_id, _ = book.create("request", selection, [source], owner.id)
    case = book.claim(batch_id, owner.id, "b" * 32)
    order = batch_orders.make(book, "amplifier", batch_id, case, source,
                              batch_spec.verify(store, "amplifier", source))
    command = ["tracecad", "sim-worker"]
    env = {**os.environ, "TRACE_HOME": str(store.root)}
    process = subprocess.Popen(command, env=env)
    runs = runs_of(store)
    runs.remote = True
    try:
        deadline = time.monotonic() + 30
        while not worker.available(store) and time.monotonic() < deadline:
            assert process.poll() is None
            time.sleep(0.05)
        assert worker.available(store)
        os.kill(process.pid, signal.SIGSTOP)
        assert runs.start(order) is not None
        process.kill()
        process.wait(timeout=10)
        book.close(batch_id, owner.id, "interrupted")
        owner.release()
        batch_runner.resume(store, "amplifier", batch_id)
        process = subprocess.Popen(command, env=env)
        while book.summary(batch_id)["state"] != "done" and time.monotonic() < deadline:
            assert process.poll() is None
            time.sleep(0.05)
        result = book.case(batch_id, 0)
        assert book.summary(batch_id)["state"] == "done"
        assert result["status"] == "pass"
        assert result["run_id"] == case["run_id"]
        assert result["result_id"] in lab_results.ids(store, "amplifier")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        owner.release()
        runs.release()
