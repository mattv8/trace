import json
import sqlite3
from types import SimpleNamespace

import pytest

from tracecad.firmware.ledger import MAX_PENDING, MAX_TRACE_BYTES, Capacity, Ledger
from tracecad.identity import accounting

REV = "a" * 32
DESIGN = "b" * 64
IMAGE = "c" * 64


def ready_ledger(tmp_path):
    ledger = Ledger(tmp_path / "firmware-lab")
    ledger.assign(REV, "U1", "esp32-mini-1-n4", IMAGE)
    ledger.save_scenario(REV, "U1", {"id": "functional"})
    return ledger


def test_reclaim_scans_archive_once_and_keeps_eviction_order(tmp_path, monkeypatch):
    ledger = ready_ledger(tmp_path)
    images = ledger.root / "images"
    images.mkdir()
    (images / ("d" * 64)).write_bytes(b"unused")
    runs = []
    for _ in range(3):
        run = ledger.enqueue(REV, DESIGN, "U1", "functional", "experiment", "local")
        ledger.claim("local")
        ledger.append(run["id"], [{"value": "x" * 20000}])
        ledger.finish(run["id"], "unknown", [], "test")
        runs.append(run["id"])
    original = Ledger._image_usage
    scans = []

    def scan(root):
        scans.append(root)
        return original(root)

    monkeypatch.setattr(Ledger, "_image_usage", staticmethod(scan))
    before = ledger.retained_bytes()
    scans.clear()
    deleted = []
    delete = ledger._delete_run

    def track_delete(db, run_id):
        deleted.append(run_id)
        delete(db, run_id)

    monkeypatch.setattr(ledger, "_delete_run", track_delete)
    assert ledger.reclaim(REV, 100_000_000) == 0
    assert deleted == runs and len(scans) == 1
    assert all(ledger.get(run)["id"] == run for run in runs)
    assert (images / ("d" * 64)).read_bytes() == b"unused"
    scans.clear()
    deleted.clear()
    freed = ledger.reclaim(REV, 1)
    assert len(scans) == 1
    assert deleted == runs[:1]
    assert freed == before - ledger.retained_bytes()
    with pytest.raises(KeyError):
        ledger.get(runs[0])
    assert [ledger.get(run)["id"] for run in runs[1:]] == runs[1:]


def test_trace_bytes_migrates_existing_running_runs(tmp_path):
    ledger = ready_ledger(tmp_path)
    run = ledger.enqueue(REV, DESIGN, "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.append(run["id"], [{"message": "hello"}])
    with sqlite3.connect(ledger.path) as db:
        if "trace_bytes" in {row[1] for row in db.execute("PRAGMA table_info(runs)")}:
            db.execute("ALTER TABLE runs DROP COLUMN trace_bytes")
    ledger = Ledger(ledger.root)
    with sqlite3.connect(ledger.path) as db:
        size = db.execute("SELECT trace_bytes FROM runs WHERE id=?", (run["id"],)).fetchone()[0]
        actual = db.execute("SELECT sum(length(CAST(event AS BLOB))) FROM events WHERE run_id=?",
                            (run["id"],)).fetchone()[0]
    assert size == actual
    ledger.append(run["id"], [{"message": "world"}])
    with sqlite3.connect(ledger.path) as db:
        assert db.execute("SELECT trace_bytes FROM runs WHERE id=?", (run["id"],)).fetchone()[0] > size


def test_trace_bytes_prevents_overflow_without_summing_event_rows(tmp_path):
    ledger = ready_ledger(tmp_path)
    run = ledger.enqueue(REV, DESIGN, "U1", "functional", "qualification", "local")
    ledger.claim("local")
    event = {"message": "x" * 200000}
    ledger.append(run["id"], [event] * 10)
    with sqlite3.connect(ledger.path) as db:
        before = db.execute("SELECT trace_bytes FROM runs WHERE id=?", (run["id"],)).fetchone()[0]
    with pytest.raises(ValueError, match="trace capacity"):
        ledger.append(run["id"], [event])
    with sqlite3.connect(ledger.path) as db:
        assert db.execute("SELECT trace_bytes FROM runs WHERE id=?", (run["id"],)).fetchone()[0] == before
    assert before == 10 * len(json.dumps(event, sort_keys=True, separators=(",", ":")).encode())
    assert before < MAX_TRACE_BYTES


def test_record_rejects_byte_overflow_atomically(tmp_path):
    ledger = ready_ledger(tmp_path)
    run = ledger.enqueue(REV, DESIGN, "U1", "functional", "qualification", "local")
    ledger.claim("local")
    event = {"message": "hello"}
    size = len(json.dumps(event, sort_keys=True, separators=(",", ":")).encode())
    capacity = Capacity(events=10, trace_bytes=size)
    ledger.record(run["id"], [event], b"", capacity=capacity)
    with pytest.raises(ValueError, match="trace capacity"):
        ledger.record(run["id"], [event], b"", capacity=capacity)
    with sqlite3.connect(ledger.path) as db:
        assert db.execute("SELECT trace_bytes FROM runs WHERE id=?", (run["id"],)).fetchone()[0] == size
        assert db.execute("SELECT count(*) FROM events WHERE run_id=?", (run["id"],)).fetchone()[0] == 1


def test_reclaim_insufficient_space_preserves_experiments_and_images(tmp_path):
    ledger = ready_ledger(tmp_path)
    image = ledger.root / "images"
    image.mkdir()
    unused = image / ("d" * 64)
    unused.write_bytes(b"unused")
    experiment = ledger.enqueue(REV, DESIGN, "U1", "functional", "experiment", "local")
    ledger.claim("local")
    ledger.append(experiment["id"], [{"value": 1}])
    ledger.finish(experiment["id"], "unknown", [], "test")
    assert ledger.reclaim(REV, 100_000_000) == 0
    assert ledger.get(experiment["id"])["id"] == experiment["id"]
    assert unused.read_bytes() == b"unused"


def test_reclaim_protects_current_qualification_image(tmp_path):
    ledger = ready_ledger(tmp_path)
    images = ledger.root / "images"
    images.mkdir()
    (images / IMAGE).write_bytes(b"original")
    run = ledger.enqueue(REV, DESIGN, "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.append(run["id"], [{"value": 1}])
    ledger.finish(run["id"], "fail", [], "test")
    ledger.assign(REV, "U1", "esp32-mini-1-n4", "e" * 64)
    assert ledger.reclaim(REV, 1) == 0
    assert (images / IMAGE).read_bytes() == b"original"
    assert ledger.trace(run["id"])["events"] == [{"value": 1}]


@pytest.mark.parametrize("table", ["events", "commands", "run_transitions", "command_faults"])
def test_child_run_lookup_uses_index(tmp_path, table):
    ledger = ready_ledger(tmp_path)
    with sqlite3.connect(ledger.path) as db:
        plan = db.execute(f"EXPLAIN QUERY PLAN SELECT * FROM {table} WHERE run_id=?", ("x",)).fetchall()
    assert any("INDEX" in row[3] for row in plan)


def test_reclaim_second_unlink_failure_keeps_committed_experiment_deletion(tmp_path, monkeypatch):
    from pathlib import Path

    ledger = ready_ledger(tmp_path)
    images = ledger.root / "images"
    images.mkdir()
    first = images / ("d" * 64)
    second = images / ("e" * 64)
    first.write_bytes(b"a" * 50000)
    second.write_bytes(b"b" * 50000)
    experiment = ledger.enqueue(REV, DESIGN, "U1", "functional", "experiment", "local")
    ledger.claim("local")
    ledger.finish(experiment["id"], "unknown", [], "test")
    original = Path.unlink
    calls = []

    def unlink(path, *args, **kwargs):
        calls.append(path)
        if len(calls) == 2:
            raise OSError("disk error")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    before = ledger.retained_bytes()
    freed = ledger.reclaim(REV, 90000)
    assert len(calls) == 2
    assert freed == before - ledger.retained_bytes()
    assert 0 < freed < 90000
    assert first.exists() != second.exists()
    with pytest.raises(KeyError):
        ledger.get(experiment["id"])


def test_full_project_queue_refuses_a_run_before_reclaiming(tmp_path, monkeypatch):
    ledger = ready_ledger(tmp_path)
    for _ in range(MAX_PENDING):
        ledger.enqueue(REV, DESIGN, "U1", "functional", "qualification", "local")
    images = ledger.root / "images"
    images.mkdir()
    unused = images / ("d" * 64)
    unused.write_bytes(b"unused")

    class Connection:
        def execute(self, query, parameters):
            projects = [] if "job_usage" in query else [{"slug": "board"}]
            return SimpleNamespace(fetchone=lambda: {"n": 0}, fetchall=lambda: projects)

    monkeypatch.setattr(accounting, "_reconcile_firmware", lambda *args: None)
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", ledger.retained_bytes()
                        + (MAX_PENDING + 1) * accounting.RUN_RESERVE_BYTES - 1)
    account = accounting._FirmwareAccount(Connection(), None, SimpleNamespace(user_id="user"), "project", "user",
                                          REV, "board")
    with pytest.raises(ValueError, match="pending run capacity"):
        account.admit_run(ledger)
    assert unused.exists()


def test_transfer_refusal_preserves_stale_queued_runs(tmp_path, monkeypatch, identity_db):
    from tracecad.firmware.refusals import Conflict
    from tracecad.identity.auth import bootstrap
    from tracecad.identity.db import connect, now

    user_id = bootstrap(identity_db, "owner@example.com", "correct horse battery staple", "Owner")
    destination = ready_ledger(tmp_path / "projects" / "destination")
    source = ready_ledger(tmp_path / "projects" / "source")
    runs = [ledger.enqueue(REV, DESIGN, "U1", "functional", "qualification", "hosted")
            for ledger in (destination, source)]
    for ledger in (destination, source):
        with ledger._db() as db:
            db.execute("UPDATE runs SET submitted=0")

    store = SimpleNamespace(_project=lambda name: tmp_path / "projects" / name)
    with connect(identity_db, write=True) as conn:
        for name, run in zip(("destination", "source"), runs):
            conn.execute(
                "INSERT INTO projects (id,slug,owner_id,state,created_at,updated_at) VALUES (%s,%s,%s,'active',%s,%s)",
                (name, name, user_id, now(), now()),
            )
            conn.execute(
                "INSERT INTO job_usage (id,job_kind,job_id,project_id,user_id,submitted_at,status) "
                "VALUES (%s,'firmware:qualification',%s,%s,%s,%s,'queued')",
                (name, run["id"], name, user_id, now()),
            )
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", 0)
    with connect(identity_db, write=True) as conn:
        account = accounting._FirmwareAccount(conn, store, SimpleNamespace(user_id=user_id),
                                              owner_id=user_id, revision=REV, name="destination")
        with pytest.raises(Conflict, match="storage"):
            account.admit_bytes(destination, 1, preserve_source=True)
    assert [ledger.get(run["id"])["status"] for ledger, run in zip((destination, source), runs)] == [
        "queued", "queued",
    ]
    with connect(identity_db, write=True) as conn:
        accounting._reconcile_firmware(conn, store, user_id, user_id)
    assert [ledger.get(run["id"])["status"] for ledger, run in zip((destination, source), runs)] == [
        "error", "error",
    ]
