import sqlite3
from types import SimpleNamespace

import pytest
import test_accounting

account = test_accounting.account


def _store(tmp_path, name="project"):
    directory = tmp_path / "projects" / name / "lab-runs"
    directory.mkdir(parents=True)
    return SimpleNamespace(root=tmp_path), directory / "runs.sqlite3"


def test_receipt_is_transactional_and_pending(tmp_path):
    from tracecad.lab_runs import receipts

    store, path = _store(tmp_path)
    with sqlite3.connect(path) as db:
        receipts.record(db, "job", 2.5, True)
    assert receipts.pending(store, "project") == {"job"}
    with sqlite3.connect(path) as db:
        db.execute("BEGIN")
        receipts.record(db, "rolled-back", 1, False)
        db.rollback()
    assert receipts.pending(store, "project") == {"job"}


def test_reconcile_replays_after_ack_failure(tmp_path, account, monkeypatch):
    from tracecad.identity.accounting import open_usage
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect
    from tracecad.lab_runs import receipts

    store, path = _store(tmp_path)
    with bind(account):
        usage = open_usage("project", "lab")
    with sqlite3.connect(path) as db:
        receipts.record(db, usage.job_id, 2.5, True)
    original = receipts._acknowledge
    monkeypatch.setattr(receipts, "_acknowledge", lambda *args: (_ for _ in ()).throw(sqlite3.OperationalError("busy")))
    receipts.reconcile(store, account.db)
    assert receipts.pending(store, "project") == {usage.job_id}
    monkeypatch.setattr(receipts, "_acknowledge", original)
    receipts.reconcile(store, account.db)
    assert receipts.pending(store, "project") == set()
    with connect(account.db) as db:
        row = db.execute("SELECT status, duration_ms FROM job_usage WHERE job_id=%s", (usage.job_id,)).fetchone()
        events = db.execute("SELECT source, outcome FROM audit_events WHERE action='simulation.finish'").fetchall()
    assert row == {"status": "ready", "duration_ms": 2500}
    assert events == [{"source": "web", "outcome": "success"}]


def test_outage_preserves_receipt_and_wrong_project_does_not_close(tmp_path, account):
    from tracecad.identity.accounting import open_usage
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now
    from tracecad.lab_runs import receipts

    store, path = _store(tmp_path, "other")
    with connect(account.db, write=True) as db:
        db.execute(
            "INSERT INTO projects (id,slug,owner_id,state,created_at,updated_at) VALUES (%s,%s,%s,'active',%s,%s)",
            ("other-id", "other", account.user_id, now(), now()),
        )
    with bind(account):
        usage = open_usage("project", "lab")
    with sqlite3.connect(path) as db:
        receipts.record(db, usage.job_id, 5, False)
    receipts.reconcile(store, "postgresql://postgres@127.0.0.1:1/missing")
    assert receipts.pending(store, "other") == {usage.job_id}
    receipts.reconcile(store, account.db)
    assert receipts.pending(store, "other") == {usage.job_id}
    with connect(account.db) as db:
        assert db.execute("SELECT status FROM job_usage WHERE job_id=%s", (usage.job_id,)).fetchone()["status"] == "running"


def test_pending_missing_table_and_corrupt_database(tmp_path):
    from tracecad.lab_runs import receipts

    store, path = _store(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE old (id TEXT)")
    assert receipts.pending(store, "project") == set()
    path.write_bytes(b"corrupt")
    with pytest.raises(sqlite3.DatabaseError):
        receipts.pending(store, "project")


@pytest.mark.parametrize("web_first", [True, False])
def test_worker_settles_a_legacy_run_during_upgrade(tmp_path, account, web_first):
    from lab_run_fakes import saved_project

    from tracecad.identity.accounting import open_usage
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect
    from tracecad.lab_runs import receipts, rows
    from tracecad.lab_runs.run import Order, Run
    from tracecad.lab_runs.running import Runs

    store = saved_project(tmp_path, name="project")
    old = Runs(store)
    old.serve(account.db)
    with bind(account):
        job = open_usage("project", "lab")
    order = Order("project", store.revision, {}, {}, dict)
    run = Run(order, account, 600, state="running", started=1.0, usage=job)
    rows.insert(store, "project", old.row(run))
    old.release()
    offline = Runs(store)
    offline.offline = True
    previous = receipts.open_jobs(account.db)
    if web_first:
        receipts.recover(store, account.db, previous)
    assert offline.owner
    if not web_first:
        receipts.recover(store, account.db, previous)
    receipts.reconcile(store, account.db)
    offline.release()
    with connect(account.db) as db:
        assert db.execute("SELECT status FROM job_usage").fetchone()["status"] == "failed"
        assert db.execute("SELECT count(*) AS n FROM audit_events WHERE action='simulation.finish'").fetchone()["n"] == 1


def test_corrupt_project_does_not_block_other_project(tmp_path, account):
    from tracecad.identity.accounting import open_usage
    from tracecad.identity.context import bind
    from tracecad.lab_runs import receipts

    store, bad = _store(tmp_path, "bad")
    _, path = _store(tmp_path)
    bad.write_bytes(b"corrupt")
    with bind(account):
        usage = open_usage("project", "lab")
    with sqlite3.connect(path) as db:
        receipts.record(db, usage.job_id, 1, False)
    receipts.reconcile(store, account.db)
    assert receipts.pending(store, "project") == set()
