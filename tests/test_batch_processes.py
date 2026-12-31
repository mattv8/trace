import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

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
    pythonpath = os.pathsep.join(filter(None, (str(Path(__file__).resolve().parents[1]), os.environ.get("PYTHONPATH"))))
    process = subprocess.Popen([sys.executable, "-c", "from tracecad.cli import main; main()", "sim-worker"],
                               env={**os.environ, "TRACE_HOME": str(store.root),
                                    "PYTHONPATH": pythonpath})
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
    command = [sys.executable, "-c", "from tracecad.cli import main; main()", "sim-worker"]
    pythonpath = os.pathsep.join(filter(None, (str(Path(__file__).resolve().parents[1]), os.environ.get("PYTHONPATH"))))
    env = {**os.environ, "TRACE_HOME": str(store.root), "PYTHONPATH": pythonpath}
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


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_expired_run_recovers_retained_report_without_reexecution(tmp_path):
    store = Store(tmp_path)
    revision = store.save(cli.example("amplifier"), None)["revision"]
    selection = batch_spec.selection(revision, [batch_spec.Case(bench="operating-point")], None)
    source = batch_spec.prepare(store, "amplifier", selection)[0]
    book = batch_ledger.ledger(store, "amplifier")
    owner = rows.Owner(store)
    batch_id, _ = book.create("request", selection, [source], owner.id)
    case = book.claim(batch_id, owner.id, "c" * 32)
    order = batch_orders.make(book, "amplifier", batch_id, case, source,
                              batch_spec.verify(store, "amplifier", source))
    runs = Runs(store)
    try:
        run = runs.start(replace(order, on_result=None))
        run.finished.result(timeout=30)
        runs.release()
        assert book.case(batch_id, 0)["status"] == "running"
        assert run.result in lab_results.ids(store, "amplifier")
        assert lab_results.waveform_ids(store, "amplifier", [run.result]) == {run.result}
        with sqlite3.connect(rows._database(store, "amplifier")) as db:
            db.execute("UPDATE runs SET ended=? WHERE id=?", (time.time() - rows.KEPT_SECONDS - 1, case["run_id"]))
        assert rows.delete_expired(store, "amplifier")
        assert not rows.read(store, "amplifier", "id=?", (case["run_id"],))
        owner.release()
        batch_runner.reconcile(store, "amplifier")
        assert book.case(batch_id, 0)["status"] == "pass"
        batch_runner.resume(store, "amplifier", batch_id)
        deadline = time.monotonic() + 10
        while book.summary(batch_id)["state"] != "done" and time.monotonic() < deadline:
            time.sleep(0.05)
        result = book.case(batch_id, 0)
        assert book.summary(batch_id)["state"] == "done"
        assert result["run_id"] == case["run_id"]
        assert result["result_id"] == run.result
        assert lab_results.ids(store, "amplifier") == {run.result}
    finally:
        owner.release()
        runs.release()


@pytest.mark.parametrize("mismatch", ["identity", "revision"])
def test_retained_recovery_refuses_wrong_identity_or_revision(tmp_path, mismatch):
    store = Store(tmp_path)
    revision = store.save(cli.example("amplifier"), None)["revision"]
    selection = batch_spec.selection(revision, [batch_spec.Case(bench="operating-point")], None)
    source = batch_spec.prepare(store, "amplifier", selection)[0]
    book = batch_ledger.ledger(store, "amplifier")
    batch_id, _ = book.create("request", selection, [source], "owner")
    case = book.claim(batch_id, "owner", "a" * 32)
    identity = batch_orders.identity(batch_id, case)
    if mismatch == "identity":
        identity["bench"] = "other"
    else:
        identity["revision"] = "b" * 32
    report = {"status": "simulated", "checks": [{"status": "pass"}], "campaign_case": identity}
    lab_results.remember(store, "amplifier", identity["revision"], "agent", json.dumps(report), bulk=True)
    with pytest.raises(ValueError):
        batch_orders.recover_retained(store, "amplifier", book, batch_id, case, "owner")
    assert book.case(batch_id, 0)["status"] == "running"


def test_retained_recovery_records_matching_report(tmp_path):
    store = Store(tmp_path)
    revision = store.save(cli.example("amplifier"), None)["revision"]
    selection = batch_spec.selection(revision, [batch_spec.Case(bench="operating-point")], None)
    source = batch_spec.prepare(store, "amplifier", selection)[0]
    book = batch_ledger.ledger(store, "amplifier")
    batch_id, _ = book.create("request", selection, [source], "owner")
    case = book.claim(batch_id, "owner", "a" * 32)
    assert not batch_orders.recover_retained(store, "amplifier", book, batch_id, case, "owner")
    report = {"status": "simulated", "checks": [{"status": "pass"}],
              "campaign_case": batch_orders.identity(batch_id, case)}
    result_id = lab_results.remember(store, "amplifier", revision, "agent", json.dumps(report), bulk=True)
    assert batch_orders.recover_retained(store, "amplifier", book, batch_id, case, "owner")
    recovered = book.case(batch_id, 0)
    assert recovered["status"] == "pass"
    assert recovered["result_id"] == result_id
