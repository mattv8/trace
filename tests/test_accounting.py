import json
import threading

import pytest

from tracecad.jobs import Jobs


def _exit_holding_publish_lock(root, ready):
    import fcntl
    import os

    root.mkdir(parents=True, exist_ok=True)
    with (root / ".publish.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        ready.set()
        os._exit(0)


def test_worker_records_execution_timestamps(tmp_path, monkeypatch):
    from test_jobs import Store

    store = Store(tmp_path)
    jobs = Jobs(store)
    job = jobs.submit("project", store.revision, "checks")
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: {"status": "ready", "findings": []})

    assert jobs.run_once()
    result = json.loads((store.job_dir("project", job["id"]) / "job.json").read_text())
    assert isinstance(result["started_at"], int)
    assert result["finished_at"] >= result["started_at"]
    assert result["duration_ms"] >= 0


@pytest.fixture
def account(identity_db):
    from tracecad.identity.context import Principal
    from tracecad.identity.db import connect, now

    with connect(identity_db, write=True) as conn:
        conn.execute(
            """INSERT INTO users (id, email, email_normalized, display_name, password_hash,
               site_role, status, created_at, updated_at)
               VALUES ('user', 'user@example.test', 'user@example.test', 'User', 'hash',
                       'admin', 'active', %s, %s)""", (now(), now()),
        )
        conn.execute(
            """INSERT INTO projects (id, slug, owner_id, state, created_at, updated_at)
               VALUES ('project-id', 'project', 'user', 'active', %s, %s)""", (now(), now()),
        )
    return Principal(db=identity_db, user_id="user", site_role="admin", source="web")


def test_queued_limit_reconciles_completed_offline_jobs(tmp_path, monkeypatch, account):
    from test_jobs import Store

    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    store = Store(tmp_path)
    jobs = Jobs(store)
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: {"status": "ready", "findings": []})
    with bind(account):
        jobs.submit("project", store.revision, "checks")
        jobs.submit("project", store.revision, "checks")
        with pytest.raises(RuntimeError, match="too many pending jobs: at most 2 per account; wait until one finishes"):
            jobs.submit("project", store.revision, "checks")
        assert jobs.run_once()
        jobs.submit("project", store.revision, "checks")
    with connect(account.db) as conn:
        row = conn.execute("SELECT * FROM job_usage WHERE status = 'ready'").fetchone()
        assert row["status"] == "ready"
        assert row["duration_ms"] is not None


def _simulations(account):
    from tracecad.identity.db import connect

    with connect(account.db) as conn:
        return conn.execute("SELECT * FROM job_usage WHERE job_kind LIKE 'simulation:%%' ORDER BY id").fetchall()


def test_simulations_of_one_member_run_side_by_side(account):
    from tracecad.identity.accounting import close_usage, open_usage
    from tracecad.identity.context import bind

    with bind(account):
        first, second = open_usage("project", "lab"), open_usage("project", "lab")
    assert [row["status"] for row in _simulations(account)] == ["running", "running"]
    close_usage(second, 2.5, succeeded=False)
    close_usage(first, 61.25, succeeded=True)
    assert {(row["job_id"], row["status"], row["duration_ms"]) for row in _simulations(account)} == {
        (first.job_id, "ready", 61250), (second.job_id, "failed", 2500)}


def test_simulations_of_killed_servers_are_closed(account):
    from tracecad.identity.accounting import (
        close_abandoned_usage,
        close_settled_usage,
        open_usage,
    )
    from tracecad.identity.context import bind

    with bind(account):
        living, dead, settled = (open_usage("project", "lab") for _ in range(3))
    close_settled_usage(account.db, settled.job_id, 7, succeeded=True)
    close_abandoned_usage(account.db, {living.job_id})
    assert {row["job_id"]: row["status"] for row in _simulations(account)} == {
        living.job_id: "running", dead.job_id: "failed", settled.job_id: "ready"}


@pytest.mark.parametrize(
    ("result_status", "metered_status", "outcome"),
    [("unavailable", "failed", "failure"), ("failed", "failed", "failure"),
     ("error", "failed", "failure"), ("partial", "ready", "success"),
     ("ready", "ready", "success")],
)
def test_run_simulation_records_result_status(account, result_status, metered_status, outcome):
    from tracecad.identity.accounting import run_simulation
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    expected = {"status": result_status, "data": [1]}
    with bind(account):
        assert run_simulation("project", "test", lambda: expected) is expected
    with connect(account.db) as conn:
        row = conn.execute("SELECT status, duration_ms FROM job_usage").fetchone()
        event = conn.execute(
            "SELECT outcome FROM audit_events WHERE action = 'simulation.finish'"
        ).fetchone()
    assert row["status"] == metered_status
    assert row["duration_ms"] >= 0
    assert event["outcome"] == outcome


def test_run_simulation_returns_result_in_local_mode():
    from tracecad.identity.accounting import run_simulation

    expected = {"status": "unavailable"}
    assert run_simulation("project", "test", lambda: expected) is expected


def test_run_simulation_records_and_propagates_exception(account):
    from tracecad.identity.accounting import run_simulation
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    def fail():
        raise ValueError("simulation error")

    with bind(account), pytest.raises(ValueError, match="simulation error"):
        run_simulation("project", "test", fail)
    with connect(account.db) as conn:
        assert conn.execute("SELECT status FROM job_usage").fetchone()["status"] == "failed"
        assert conn.execute(
            "SELECT outcome FROM audit_events WHERE action = 'simulation.finish'"
        ).fetchone()["outcome"] == "failure"


def test_admin_usage_measures_owner_storage_and_job_duration(tmp_path, account):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from test_jobs import Store

    from tracecad.identity.accounting import install
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now

    store = Store(tmp_path)
    project_dir = tmp_path / "projects" / "project"
    project_dir.mkdir(parents=True)
    (project_dir / "data").write_bytes(b"abc")
    (project_dir / "link").symlink_to(store.source_dir, target_is_directory=True)
    with connect(account.db, write=True) as conn:
        conn.execute(
            """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id,
               submitted_at, started_at, finished_at, status, duration_ms)
               VALUES ('done', 'simulation:test', 'done', 'project-id', 'user',
                       %s, %s, %s, 'ready', 123)""", (now(), now(), now()),
        )
    app = FastAPI()
    install(app, store)
    with bind(account), TestClient(app) as client:
        response = client.get("/api/admin/usage")
        assert response.status_code == 200
        row = response.json()[0]
    assert (row["projects"], row["jobs"], row["duration_ms"], row["total_bytes"]) == (1, 1, 123, 3)


@pytest.fixture
def firmware_projects(tmp_path, account, monkeypatch):
    from contextlib import contextmanager

    from tracecad.firmware import presence
    from tracecad.identity.db import connect, now
    from tracecad.identity.scoped_store import ScopedStore

    monkeypatch.setattr(presence, "available", lambda root, origin: True)

    class RawStore:
        root = tmp_path
        revision = "a" * 32

        def __init__(self):
            self.design = {"name": "project", "components": [
                {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "signal"},
                 "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "required": ["functional"]}}
            ]}

        def _project(self, name):
            return self.root / "projects" / name

        def _lock(self, name):
            from tracecad.store import Store

            return Store._lock(self, name)

        def evidence_dir(self, name):
            return self._project(name) / "firmware-evidence"

        @contextmanager
        def firmware_write(self, name, expected, capability):
            assert expected == self.revision
            yield self.design

    with connect(account.db, write=True) as conn:
        conn.execute(
            """INSERT INTO projects (id, slug, owner_id, state, created_at, updated_at)
               VALUES ('second-id', 'second', 'user', 'active', %s, %s)""", (now(), now()),
        )
        conn.execute(
            """INSERT INTO users (id, email, email_normalized, display_name, password_hash,
               site_role, status, created_at, updated_at)
               VALUES ('editor', 'editor@example.test', 'editor@example.test', 'Editor', 'hash',
                       'member', 'active', %s, %s)""", (now(), now()),
        )
        conn.execute(
            """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
               VALUES ('second-id', 'editor', 'editor', 'user', %s, %s)""", (now(), now()),
        )
    return ScopedStore(RawStore())


def test_firmware_refusal_uses_no_user_place_or_storage(firmware_projects, account, monkeypatch):
    import base64

    from tracecad.firmware import presence
    from tracecad.firmware.service import FirmwareUnavailable, Lab, ledger_for
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    lab = Lab(firmware_projects, "hosted")
    revision = "a" * 32
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    with bind(account):
        lab.register("project", revision, "U1", flash)
        lab.scenario("project", revision, "U1", {"id": "functional", "end_ns": 100})
        monkeypatch.setattr(presence, "available", lambda root, origin: False)
        with pytest.raises(FirmwareUnavailable, match="Firmware runs are not available on this server."):
            lab.run("project", revision, "U1", "functional")
        assert not ledger_for(firmware_projects, "project").recent(revision)
    with connect(account.db) as conn:
        assert conn.execute("SELECT count(*) AS n FROM job_usage WHERE job_kind LIKE 'firmware:%%'").fetchone()["n"] == 0
        assert conn.execute("SELECT count(*) AS n FROM audit_events WHERE action='firmware.run'").fetchone()["n"] == 0


def test_expired_hosted_run_fails_its_usage_on_reconcile(firmware_projects, account):
    import base64
    import sqlite3

    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.accounting import _reconcile_firmware
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    lab = Lab(firmware_projects, "hosted")
    revision = "a" * 32
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    with bind(account):
        lab.register("project", revision, "U1", flash)
        lab.scenario("project", revision, "U1", {"id": "functional", "end_ns": 100})
        run = lab.run("project", revision, "U1", "functional")
        ledger = ledger_for(firmware_projects, "project")
    with sqlite3.connect(ledger.path) as db:
        db.execute("UPDATE runs SET submitted=0 WHERE id=?", (run["id"],))
    with connect(account.db, write=True) as conn:
        _reconcile_firmware(conn, firmware_projects._store)
    with connect(account.db) as conn:
        assert conn.execute("SELECT status FROM job_usage WHERE job_id=%s", (run["id"],)).fetchone()["status"] == "failed"
    assert ledger.get(run["id"])["status"] == "error"


def test_firmware_user_limit_reconciles_completed_runs(firmware_projects, account):
    import base64

    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    lab = Lab(firmware_projects, "hosted")
    revision = "a" * 32
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    with bind(account):
        for name in ("project", "second"):
            lab.register(name, revision, "U1", flash)
            lab.scenario(name, revision, "U1", {"id": "functional", "end_ns": 100})
        first = lab.run("project", revision, "U1", "functional")
        for _ in range(3):
            lab.run("second", revision, "U1", "functional")
        with pytest.raises(RuntimeError, match="too many pending firmware runs"):
            lab.run("second", revision, "U1", "functional")
        ledger = ledger_for(firmware_projects, "project")
        ledger.claim("hosted")
        ledger.finish(first["id"], "unknown", [], "test")
        lab.run("second", revision, "U1", "functional")
    with connect(account.db) as conn:
        assert conn.execute("SELECT count(*) AS n FROM job_usage WHERE job_kind LIKE 'firmware:%%'").fetchone()["n"] == 5
        assert conn.execute("SELECT count(*) AS n FROM audit_events WHERE action='firmware.run'").fetchone()["n"] == 5
        assert conn.execute("SELECT status FROM job_usage WHERE job_id=%s", (first["id"],)).fetchone()["status"] == "ready"


def test_firmware_owner_budget_and_existing_image(firmware_projects, account, monkeypatch):
    import base64

    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.context import Principal, bind

    lab = Lab(firmware_projects, "hosted")
    revision = "a" * 32
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    other = base64.b64encode(b"y" * (4 * 1024 * 1024)).decode()
    with bind(account):
        lab.register("project", revision, "U1", flash)
        ledger = ledger_for(firmware_projects, "project")
        monkeypatch.setattr("tracecad.identity.accounting.FIRMWARE_BUDGET_BYTES", ledger.retained_bytes())
        lab.register("project", revision, "U1", flash)
    editor = Principal(db=account.db, user_id="editor", site_role="member", source="web")
    with bind(editor), pytest.raises(RuntimeError, match="firmware storage budget reached"):
        lab.register("second", revision, "U1", other)


def test_firmware_totals_include_images_without_a_ledger(tmp_path):
    from types import SimpleNamespace

    from tracecad.identity.accounting import _firmware_totals

    class Connection:
        def execute(self, query, params):
            rows = [{"slug": "one"}, {"slug": "two"}] if "SELECT slug FROM projects" in query else []
            return SimpleNamespace(fetchall=lambda: rows)

    first = tmp_path / "one" / "firmware-lab" / "images"
    second = tmp_path / "two" / "firmware-lab" / "images"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    image = first / "image"
    image.write_bytes(b"firmware")
    (second / "image").hardlink_to(image)
    store = SimpleNamespace(_project=lambda name: tmp_path / name)
    assert _firmware_totals(Connection(), store, "owner") == (len(b"firmware"), 0)


def test_firmware_totals_read_only_while_publish_lock_held(tmp_path):
    import sqlite3
    from types import SimpleNamespace

    from tracecad.firmware.ledger import Ledger
    from tracecad.identity.accounting import _firmware_totals, _publish_lock

    class Connection:
        def execute(self, query, params):
            rows = [{"slug": "one"}, {"slug": "missing"}] if "SELECT slug FROM projects" in query else []
            return SimpleNamespace(fetchall=lambda: rows)

    root = tmp_path / "one" / "firmware-lab"
    ledger = Ledger(root)
    with sqlite3.connect(ledger.path) as db:
        db.execute("ALTER TABLE uploads DROP COLUMN source_project_id")
    before = ledger.path.read_bytes()
    store = SimpleNamespace(_project=lambda name: tmp_path / name)
    with _publish_lock(root, blocking=True):
        _firmware_totals(Connection(), store, "owner")
    assert ledger.path.read_bytes() == before
    assert not (tmp_path / "missing").exists()


def test_firmware_owner_inode_dedup_and_shortfall(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from tracecad.firmware.ledger import Ledger
    from tracecad.firmware.refusals import Conflict
    from tracecad.identity.accounting import _FirmwareAccount

    class Connection:
        def execute(self, query, params):
            if "SELECT slug FROM projects" in query:
                return SimpleNamespace(fetchall=lambda: [{"slug": "one"}, {"slug": "two"}])
            return SimpleNamespace(fetchall=list)

    first = Ledger(tmp_path / "one" / "firmware-lab")
    second = Ledger(tmp_path / "two" / "firmware-lab")
    for ledger in (first, second):
        (ledger.root / "images").mkdir()
    image = first.root / "images" / "image"
    image.write_bytes(b"x" * (4 * 1024 * 1024))
    (second.root / "images" / "image").hardlink_to(image)
    monkeypatch.setattr("tracecad.identity.accounting._reconcile_firmware", lambda *args: None)
    total = first.retained_usage()[0] + second.retained_usage()[0] + image.stat().st_size
    monkeypatch.setattr("tracecad.identity.accounting.FIRMWARE_BUDGET_BYTES", total)
    account = _FirmwareAccount(Connection(), SimpleNamespace(_project=lambda name: tmp_path / name),
                               SimpleNamespace(user_id="user"),
                               owner_id="owner", revision="a" * 32, name="one")
    stat = image.stat()
    assert account.admit_bytes(first, 0, image=((stat.st_dev, stat.st_ino), stat.st_size, False)) == 0
    with pytest.raises(Conflict) as error:
        account.admit_bytes(first, 123)
    assert error.value.shortfall_bytes == 123


def test_image_credit_follows_the_owners_retained_inodes(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from tracecad.firmware.ledger import Ledger
    from tracecad.firmware.refusals import Conflict
    from tracecad.identity import accounting

    class Connection:
        def execute(self, query, params):
            rows = [{"slug": "one"}] if "SELECT slug FROM projects" in query else []
            return SimpleNamespace(fetchall=lambda: rows)

    ledger = Ledger(tmp_path / "one" / "firmware-lab")
    (ledger.root / "images").mkdir()
    retained = ledger.root / "images" / "retained"
    retained.write_bytes(b"x" * 4096)
    stat = retained.stat()
    monkeypatch.setattr(accounting, "_reconcile_firmware", lambda *args: None)
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", ledger.retained_bytes() + 100)
    account = accounting._FirmwareAccount(Connection(), SimpleNamespace(_project=lambda name: tmp_path / name),
                                          SimpleNamespace(user_id="user"), owner_id="owner", name="one")
    assert account.admit_bytes(ledger, 0, preserve_source=True, image=((stat.st_dev, stat.st_ino), 4096, False)) == 0
    with pytest.raises(Conflict) as error:
        account.admit_bytes(ledger, 0, preserve_source=True, image=((1, 2), 4096, False))
    assert error.value.image_bytes == 4096 and error.value.shortfall_bytes == 4096 - 100


def test_upload_estimate_counts_reclaimable_space_without_touching_it(tmp_path, monkeypatch):
    import sqlite3
    from types import SimpleNamespace

    from tracecad.firmware.ledger import Ledger
    from tracecad.firmware.refusals import Conflict
    from tracecad.identity import accounting

    class Connection:
        def execute(self, query, params):
            rows = [{"slug": "one"}, {"slug": "two"}] if "SELECT slug FROM projects" in query else []
            return SimpleNamespace(fetchall=lambda: rows)

    revision, size = "a" * 32, 4096
    ledger, other = (Ledger(tmp_path / name / "firmware-lab") for name in ("one", "two"))
    for each in (ledger, other):
        (each.root / "images").mkdir()
    assigned, shared, unused = (character * 64 for character in "bcd")
    for index, image in enumerate((assigned, shared, unused)):
        (ledger.root / "images" / image).write_bytes(bytes([index]) * size)
    (other.root / "images" / shared).hardlink_to(ledger.root / "images" / shared)
    ledger.assign(revision, "U1", "esp32-mini-1-n4", assigned)
    ledger.assign("e" * 32, "U1", "esp32-mini-1-n4", unused)
    run = ledger.enqueue_session(revision, "f" * 64, "U1", {"id": "power-on", "end_ns": 100}, "start", "hosted")
    ledger.claim("hosted")
    ledger.finish(run["id"], "pass", [], "engine", serial=b"s" * 100)
    monkeypatch.setattr(accounting, "_reconcile_firmware", lambda *args: pytest.fail("reconciled"))
    used = ledger.retained_bytes() + other.retained_usage()[0]
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", used)
    account = accounting._FirmwareAccount(Connection(), SimpleNamespace(_project=lambda name: tmp_path / name),
                                          SimpleNamespace(user_id="user"), owner_id="owner", revision=revision, name="one")
    with sqlite3.connect(ledger.path) as db:
        before = list(db.iterdump())
    account.estimate_bytes(100, size)  # The unused image and the record make just enough room.
    with pytest.raises(Conflict) as error:
        account.estimate_bytes(101, size)
    assert (error.value.code, error.value.shortfall_bytes, error.value.image_bytes) == ("storage-full", size + 101, size)
    with sqlite3.connect(ledger.path) as db:
        assert list(db.iterdump()) == before
    assert {path.name for path in (ledger.root / "images").iterdir()} == {assigned, shared, unused}


def test_upload_estimate_reads_an_old_ledger_as_it_is(tmp_path, monkeypatch):
    import sqlite3
    from types import SimpleNamespace

    from tracecad.firmware.ledger import Ledger, Reader
    from tracecad.firmware.refusals import Conflict
    from tracecad.identity import accounting

    class Connection:
        def execute(self, query, params):
            rows = [{"slug": "one"}] if "SELECT slug FROM projects" in query else []
            return SimpleNamespace(fetchall=lambda: rows)

    revision, event = "a" * 32, '{"kind":"reset"}'
    ledger = Ledger(tmp_path / "one" / "firmware-lab")
    ledger.assign(revision, "U1", "esp32-mini-1-n4", "b" * 64)
    run = ledger.enqueue_session(revision, "f" * 64, "U1", {"id": "power-on"}, "start", "hosted")
    ledger.claim("hosted")
    ledger.finish(run["id"], "pass", [], "engine")
    with sqlite3.connect(ledger.path) as db:
        db.execute("INSERT INTO events VALUES (?, 1, ?)", (run["id"], event))
        for table in ("work", "serial", "serial_parts", "marks"):
            db.execute(f"DROP TABLE {table}")
        for column in ("trace_bytes", "finished", "submitted", "circuit_sha256"):
            db.execute(f"ALTER TABLE runs DROP COLUMN {column}")
    db.close()
    before = ledger.path.read_bytes()
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", Reader(ledger.root).retained_usage()[0])
    account = accounting._FirmwareAccount(Connection(), SimpleNamespace(_project=lambda name: tmp_path / name),
                                          SimpleNamespace(user_id="user"), owner_id="owner", revision=revision, name="one")
    account.estimate_bytes(len(event), 0)
    with pytest.raises(Conflict, match="storage budget"):
        account.estimate_bytes(len(event) + 1, 0)
    assert ledger.path.read_bytes() == before


def test_images_without_a_ledger_are_reclaimable_and_no_ledger_is_created(tmp_path):
    from tracecad.firmware.ledger import Reader

    image = tmp_path / "images" / ("b" * 64)
    image.parent.mkdir()
    image.write_bytes(b"firmware")
    reader, stat = Reader(tmp_path), image.stat()
    assert reader.reclaimable_bytes("a" * 32) == len(b"firmware")
    assert reader.reclaimable_bytes("a" * 32, {(stat.st_dev, stat.st_ino)}) == 0
    (tmp_path / "elsewhere").hardlink_to(image)
    assert reader.reclaimable_bytes("a" * 32) == 0
    assert not reader.path.exists()


@pytest.mark.parametrize("has_lock_file", [True, False])
def test_upload_estimate_ignores_runs_that_never_came_to_be(firmware_projects, account, monkeypatch, has_lock_file):
    import fcntl

    from tracecad.firmware.refusals import Conflict
    from tracecad.firmware.service import ledger_for
    from tracecad.identity import accounting
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now

    with bind(account):
        ledger = ledger_for(firmware_projects, "project")
    with connect(account.db, write=True) as conn:
        conn.execute(
            """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id, submitted_at, status)
               VALUES ('lost', 'firmware:qualification', 'lost', 'project-id', 'user', %s, 'queued')""", (now(),),
        )
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", ledger.retained_bytes() + 100)
    lock_path = ledger.root / ".publish.lock"
    if has_lock_file:
        lock_path.touch()
    with bind(account), accounting.firmware_estimate(firmware_projects, "project", "a" * 32) as (_, estimate):
        estimate.estimate_bytes(100, 0)
        assert lock_path.exists() is has_lock_file
        with lock_path.open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with pytest.raises(Conflict) as refusal:
                estimate.estimate_bytes(100, 0)
        assert refusal.value.shortfall_bytes == accounting.RUN_RESERVE_BYTES
        estimate.estimate_bytes(100, 0)
    with connect(account.db) as conn:
        assert conn.execute("SELECT status FROM job_usage").fetchone()["status"] == "queued"


def test_upload_estimate_checks_access_and_writes_nothing(firmware_projects, account):
    import psycopg

    from tracecad.identity.accounting import firmware_estimate
    from tracecad.identity.context import Principal, bind

    editor = Principal(db=account.db, user_id="editor", site_role="member", source="mcp")
    with bind(editor):
        with pytest.raises(FileNotFoundError), firmware_estimate(firmware_projects, "project", "a" * 32):
            pass
        with firmware_estimate(firmware_projects, "second", "a" * 32) as (_, estimate):
            assert estimate.runnable_projects() == []
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                estimate.conn.execute("DELETE FROM job_usage")
    with bind(account), firmware_estimate(firmware_projects, "second", "a" * 32) as (_, estimate):
        assert estimate.runnable_projects() == ["project"]


def test_transfer_accounting_does_not_migrate_other_ledgers(tmp_path, monkeypatch):
    import sqlite3
    from types import SimpleNamespace

    from tracecad.firmware.ledger import Ledger
    from tracecad.firmware.refusals import Conflict
    from tracecad.identity import accounting

    class Connection:
        def execute(self, query, params):
            rows = ([{"slug": "destination"}, {"slug": "source"}, {"slug": "missing"}]
                    if "SELECT slug FROM projects" in query else [])
            return SimpleNamespace(fetchall=lambda: rows)

    source = Ledger(tmp_path / "source" / "firmware-lab")
    with sqlite3.connect(source.path) as db:
        db.execute("ALTER TABLE uploads DROP COLUMN source_project_id")
    before = source.path.read_bytes()
    account = accounting._FirmwareAccount(
        Connection(), SimpleNamespace(_project=lambda name: tmp_path / name),
        SimpleNamespace(user_id="user"), owner_id="owner", name="destination",
    )
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", 0)
    monkeypatch.setattr(accounting, "_reconcile_firmware", lambda *args: pytest.fail("reconciled"))
    assert not (tmp_path / "destination").exists()
    assert source.path.read_bytes() == before
    destination = Ledger(tmp_path / "destination" / "firmware-lab")
    with pytest.raises(Conflict, match="storage"):
        account.admit_bytes(destination, 1, preserve_source=True)
    assert source.path.read_bytes() == before
    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize("committed", [False, True])
def test_firmware_admission_pg_exit_after_commit(monkeypatch, tmp_path, caplog, committed):
    from contextlib import contextmanager
    from types import SimpleNamespace

    import psycopg

    from tracecad.identity import accounting
    from tracecad.identity.scoped_store import ScopedStore

    class Connection:
        def execute(self, query, params):
            return SimpleNamespace(fetchone=lambda: {"owner_id": "owner"})

    @contextmanager
    def connect(*args, **kwargs):
        yield Connection()
        raise psycopg.Error("commit failed")

    @contextmanager
    def firmware_write(*args):
        yield {}

    store = ScopedStore(SimpleNamespace(root=tmp_path, firmware_write=firmware_write))
    monkeypatch.setattr(accounting, "current", lambda: SimpleNamespace(db="db", user_id="user"))
    monkeypatch.setattr(accounting, "connect", connect)
    monkeypatch.setattr(accounting, "lock_firmware", lambda *args: None)
    monkeypatch.setattr(accounting, "project_access", lambda *args, **kwargs: ("id", None))
    monkeypatch.setattr(accounting, "_write_owner_list", lambda *args: None)
    if committed:
        with accounting.firmware_admission(store, "project", "revision", "write") as (_, admission):
            admission.mark_committed("transfer")
        assert "project" in caplog.text and "transfer" in caplog.text
    else:
        with pytest.raises(psycopg.Error), accounting.firmware_admission(store, "project", "revision", "write"):
            pass


def test_firmware_storage_owner_and_editor(firmware_projects, account):
    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.accounting import firmware_storage
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect

    with bind(account):
        ledger = ledger_for(firmware_projects, "second")
        Lab(firmware_projects, "hosted").scenario("second", "a" * 32, "U1", {"id": "functional", "end_ns": 100})
        owner = firmware_storage(firmware_projects)
        assert owner["used_bytes"] == ledger.retained_bytes()
        assert owner["reserved_bytes"] == 0
        assert owner["available_bytes"] == max(0, owner["limit_bytes"] - owner["used_bytes"])
        assert owner["records"] == []
    editor = Principal(db=account.db, user_id="editor", site_role="member", source="web")
    with bind(editor):
        shared = firmware_storage(firmware_projects, "second")
        assert shared == {key: owner[key] for key in ("used_bytes", "reserved_bytes", "available_bytes", "limit_bytes")}
        with pytest.raises(PermissionError):
            firmware_storage(firmware_projects, "second", ids=[])
        with pytest.raises(ValueError):
            firmware_storage(firmware_projects, ids=[])
    with connect(account.db, write=True) as conn:
        conn.execute("UPDATE project_members SET role='viewer' WHERE user_id='editor'")
    with bind(editor):
        assert firmware_storage(firmware_projects, "second") == shared
        with pytest.raises(PermissionError):
            firmware_storage(firmware_projects, "second", ids=[])


def test_firmware_storage_counts_unpublished_reserve(firmware_projects, account):
    import fcntl

    from tracecad.firmware.service import ledger_for
    from tracecad.identity.accounting import RUN_RESERVE_BYTES, firmware_storage
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now

    with bind(account):
        ledger = ledger_for(firmware_projects, "project")
        with connect(account.db, write=True) as conn:
            conn.execute(
                """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id, submitted_at, status)
                   VALUES ('fresh', 'firmware:qualification', 'fresh', 'project-id', 'user', %s, 'queued')""", (now(),),
            )
        with (ledger.root / ".publish.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            assert firmware_storage(firmware_projects)["reserved_bytes"] == RUN_RESERVE_BYTES


def test_firmware_storage_clears_only_selected_records(firmware_projects, account, monkeypatch):
    from test_ledger_disposal import make_run

    from tracecad.firmware.service import ledger_for
    from tracecad.identity.accounting import RUN_RESERVE_BYTES, firmware_storage
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    with bind(account):
        ledger = ledger_for(firmware_projects, "second")
        run_id = make_run(ledger, "experiment", "pass", trace_bytes=10, serial=b"x" * 8192)
        protected = make_run(ledger, "qualification", "pass")
        make_run(ledger, "live", "queued")
        before = firmware_storage(firmware_projects, "second", scenario_id="case")
        assert before["reserved_bytes"] == RUN_RESERVE_BYTES
        assert before["estimate_bytes"] == 8202
        assert before["records"][0]["id"] == run_id
        with pytest.raises(ValueError):
            firmware_storage(firmware_projects, "second", ids=[run_id, protected])
        assert ledger.get(run_id)["id"] == run_id
        monkeypatch.setattr("tracecad.firmware.ledger.LONG_SERIAL_BYTES", 1)
        after = firmware_storage(firmware_projects, "second", ids=[run_id])
        assert after["records"] == []
        assert after["freed_bytes"] == before["used_bytes"] - after["used_bytes"]
        assert after["reserved_bytes"] == before["reserved_bytes"]
        with connect(account.db) as conn:
            assert conn.execute("SELECT count(*) AS n FROM audit_events WHERE action='firmware.storage.clear'").fetchone()["n"] == 1


def test_firmware_storage_archived_owner_can_clear_only_disposable_records(firmware_projects, account):
    from test_ledger_disposal import make_run

    from tracecad.firmware.service import ledger_for
    from tracecad.identity.accounting import firmware_storage
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect
    from tracecad.identity.policy import project_access

    with bind(account):
        ledger = ledger_for(firmware_projects, "second")
        disposable = make_run(ledger, "experiment", "pass", serial=b"x" * 8192)
        active = make_run(ledger, "live", "running")
        protected = make_run(ledger, "qualification", "pass")
        with connect(account.db, write=True) as conn:
            conn.execute("UPDATE projects SET state='archived' WHERE id='second-id'")
        before = firmware_storage(firmware_projects)
        assert [row["id"] for row in before["records"]] == [disposable]
        with pytest.raises(FileNotFoundError):
            firmware_storage(firmware_projects, "second")
        with connect(account.db) as conn, pytest.raises(FileNotFoundError):
            project_access(conn, "second", account.user_id, "read")
        with pytest.raises(ValueError):
            firmware_storage(firmware_projects, "second", ids=[disposable, active])
        with pytest.raises(ValueError):
            firmware_storage(firmware_projects, "second", ids=[disposable, protected])
    editor = Principal(db=account.db, user_id="editor", site_role="member", source="web")
    with bind(editor):
        assert firmware_storage(firmware_projects)["records"] == []
        with pytest.raises(FileNotFoundError):
            firmware_storage(firmware_projects, "second")
        with pytest.raises(FileNotFoundError):
            firmware_storage(firmware_projects, "second", ids=[disposable])
    with bind(account):
        after = firmware_storage(firmware_projects, "second", ids=[disposable])
        assert after["records"] == []
        assert after["used_bytes"] == before["used_bytes"] - after["freed_bytes"]
        assert ledger.get(active)["id"] == active
        assert ledger.get(protected)["id"] == protected
        with connect(account.db) as conn:
            assert conn.execute("SELECT state FROM projects WHERE id='second-id'").fetchone()["state"] == "archived"


def test_firmware_storage_rechecks_archived_state_before_clear(firmware_projects, account, monkeypatch):
    from test_ledger_disposal import make_run

    from tracecad.firmware.service import ledger_for
    from tracecad.identity import accounting
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    with bind(account):
        ledger = ledger_for(firmware_projects, "second")
        run_id = make_run(ledger, "experiment", "pass")
        with connect(account.db, write=True) as conn:
            conn.execute("UPDATE projects SET state='archived' WHERE id='second-id'")
        original = accounting._storage_access
        calls = 0

        def access(conn, *args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                conn.execute("UPDATE projects SET state='provisioning' WHERE id='second-id'")
            return original(conn, *args, **kwargs)

        monkeypatch.setattr(accounting, "_storage_access", access)
        with pytest.raises(FileNotFoundError):
            accounting.firmware_storage(firmware_projects, "second", ids=[run_id])
        assert ledger.get(run_id)["id"] == run_id


def test_firmware_storage_failure_after_deletion_preserves_charges_and_intent(firmware_projects, account, monkeypatch):
    from test_ledger_disposal import make_run

    from tracecad.firmware.service import ledger_for
    from tracecad.identity import accounting
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now

    with bind(account):
        ledger = ledger_for(firmware_projects, "second")
        run_id = make_run(ledger, "experiment", "pass")
        with ledger._db() as db:
            db.execute("UPDATE runs SET claimed=100, finished=104 WHERE id=?", (run_id,))
        with connect(account.db, write=True) as conn:
            conn.execute(
                """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id, submitted_at, status)
                   VALUES ('usage', 'firmware:experiment', %s, 'second-id', 'user', %s, 'running')""",
                (run_id, now()),
            )
        def fail(*args, **kwargs):
            raise RuntimeError("totals failed")

        monkeypatch.setattr(accounting, "_firmware_totals", fail)
        with pytest.raises(RuntimeError, match="totals failed"):
            accounting.firmware_storage(firmware_projects, "second", ids=[run_id])
        with connect(account.db) as conn:
            row = conn.execute("SELECT status, duration_ms FROM job_usage WHERE id='usage'").fetchone()
            assert row == {"status": "ready", "duration_ms": 4000}
            event = conn.execute(
                "SELECT metadata_json FROM audit_events WHERE action='firmware.storage.clear.intent'"
            ).fetchone()
            assert event["metadata_json"]["ids"] == [run_id]
            assert conn.execute(
                "SELECT count(*) AS n FROM audit_events WHERE action='firmware.storage.clear'"
            ).fetchone()["n"] == 1
        with pytest.raises(KeyError):
            ledger.get(run_id)
        with pytest.raises(ValueError, match="missing or protected"):
            accounting.firmware_storage(firmware_projects, "second", ids=[run_id])
        with connect(account.db) as conn:
            assert conn.execute("SELECT duration_ms FROM job_usage WHERE id='usage'").fetchone()["duration_ms"] == 4000


def test_firmware_storage_refuses_unsettled_usage(firmware_projects, account, monkeypatch):
    from test_ledger_disposal import make_run

    from tracecad.firmware.service import ledger_for
    from tracecad.identity import accounting
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now

    with bind(account):
        ledger = ledger_for(firmware_projects, "second")
        run_id = make_run(ledger, "experiment", "pass")
        with connect(account.db, write=True) as conn:
            conn.execute(
                """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id, submitted_at, status)
                   VALUES ('usage', 'firmware:experiment', %s, 'second-id', 'user', %s, 'running')""",
                (run_id, now()),
            )
        monkeypatch.setattr(accounting, "_reconcile_firmware", lambda *args: None)
        with pytest.raises(RuntimeError, match="usage is not settled"):
            accounting.firmware_storage(firmware_projects, "second", ids=[run_id])
        assert ledger.get(run_id)["id"] == run_id
        with connect(account.db) as conn:
            assert conn.execute(
                "SELECT count(*) AS n FROM audit_events WHERE action LIKE 'firmware.storage.clear%%'"
            ).fetchone()["n"] == 0


def test_firmware_budget_reserves_unmetered_pending_run(firmware_projects, account, monkeypatch):
    import base64

    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.accounting import RUN_RESERVE_BYTES
    from tracecad.identity.context import bind

    lab = Lab(firmware_projects, "hosted")
    revision = "a" * 32
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    with bind(account):
        lab.register("project", revision, "U1", flash)
        lab.scenario("project", revision, "U1", {"id": "functional", "end_ns": 100})
        first = ledger_for(firmware_projects, "project")
        second = ledger_for(firmware_projects, "second")
        first.enqueue(revision, "c" * 64, "U1", "functional", "qualification", "local")
        budget = first.retained_bytes() + second.retained_bytes() + RUN_RESERVE_BYTES // 2
        monkeypatch.setattr("tracecad.identity.accounting.FIRMWARE_BUDGET_BYTES", budget)
        with pytest.raises(RuntimeError, match="firmware storage budget reached"):
            lab.scenario("second", revision, "U1", {"id": "functional", "end_ns": 100})


def test_firmware_pending_limit_is_atomic_and_per_user(firmware_projects, account):
    import base64

    from tracecad.firmware.service import Lab
    from tracecad.identity.context import Principal, bind

    lab = Lab(firmware_projects, "hosted")
    revision = "a" * 32
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    with bind(account):
        for name in ("project", "second"):
            lab.register(name, revision, "U1", flash)
            lab.scenario(name, revision, "U1", {"id": "functional", "end_ns": 100})
        for _ in range(3):
            lab.run("project", revision, "U1", "functional")
    barrier = threading.Barrier(2)
    outcomes = []

    def run(name):
        with bind(account):
            barrier.wait()
            try:
                lab.run(name, revision, "U1", "functional")
                outcomes.append("admitted")
            except RuntimeError as error:
                outcomes.append(str(error))

    threads = [threading.Thread(target=run, args=(name,)) for name in ("project", "second")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
        assert not thread.is_alive()
    assert sorted(outcomes) == ["admitted", "too many pending firmware runs"]
    editor = Principal(db=account.db, user_id="editor", site_role="member", source="web")
    with bind(editor):
        assert lab.run("second", revision, "U1", "functional")["status"] == "queued"


def test_firmware_record_failure_creates_no_run(firmware_projects, account, monkeypatch):
    import base64

    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.context import bind

    lab = Lab(firmware_projects, "hosted")
    revision = "a" * 32
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    with bind(account):
        lab.register("project", revision, "U1", flash)
        lab.scenario("project", revision, "U1", {"id": "functional", "end_ns": 100})
        def fail(*args, **kwargs):
            raise RuntimeError("audit unavailable")
        monkeypatch.setattr("tracecad.identity.accounting.audit", fail)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            lab.run("project", revision, "U1", "functional")
        assert not ledger_for(firmware_projects, "project").recent(revision)


def test_firmware_exception_ignores_exhausted_budget(firmware_projects, account, monkeypatch):
    import base64
    from dataclasses import replace

    from tracecad.firmware.service import Lab
    from tracecad.identity.context import bind

    lab = Lab(firmware_projects, "hosted")
    revision = "a" * 32
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    with bind(replace(account, session_id="interactive")):
        lab.register("project", revision, "U1", flash)
        lab.scenario("project", revision, "U1", {"id": "functional", "end_ns": 100})
        # Qualification reads the design through inspect.
        monkeypatch.setattr(firmware_projects, "inspect", lambda name, revision=None: {
            "design": firmware_projects._store.design, "revision": revision or "a" * 32,
        })
        fingerprint = lab.qualification("project")["fingerprint"]
        monkeypatch.setattr("tracecad.identity.accounting.FIRMWARE_BUDGET_BYTES", 0)
        assert lab.exception("project", revision, "U1", "functional", "risk",
                             "accepted", fingerprint, "owner")["status"] == "exception"


def test_firmware_save_and_job_lock_order(tmp_path, account):
    from dataclasses import replace

    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from tracecad.cli import example
    from tracecad.identity.accounting import firmware_admission, submit_job
    from tracecad.identity.context import bind
    from tracecad.identity.scoped_store import ScopedStore
    from tracecad.store import Store

    options = conninfo_to_dict(account.db).get("options", "")
    account = replace(account, db=make_conninfo(account.db, options=f"{options} -cstatement_timeout=3000"))
    raw = Store(tmp_path)
    design = example("garage-controller")
    design["name"] = "project"
    revision = raw.save(design, None)["revision"]
    store = ScopedStore(raw)
    barrier = threading.Barrier(3)
    errors = []

    def run(operation):
        with bind(account):
            barrier.wait()
            try:
                operation()
            except RuntimeError as error:
                if "revision conflict" not in str(error):
                    errors.append(str(error))
            except Exception as error:  # noqa: BLE001 - report errors from worker threads
                errors.append(str(error))

    def firmware():
        with firmware_admission(store, "project", revision, "run") as (_, admission):
            admission.prepare_run("qualification")

    def job():
        with submit_job(store, "project", {"id": "job-test", "kind": "checks"}):
            pass

    threads = [threading.Thread(target=run, args=(operation,)) for operation in
               (firmware, job, lambda: store.save(design, revision))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(8)
        assert not thread.is_alive()
    assert not errors


def test_firmware_admin_reconciles_other_ledgers_when_one_is_corrupt(firmware_projects, account):
    import base64

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.accounting import install
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    lab = Lab(firmware_projects, "hosted")
    revision = "a" * 32
    flash = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    with bind(account):
        for name in ("project", "second"):
            lab.register(name, revision, "U1", flash)
            lab.scenario(name, revision, "U1", {"id": "functional", "end_ns": 100})
        first = lab.run("project", revision, "U1", "functional")
        second = lab.run("second", revision, "U1", "functional")
        ledger = ledger_for(firmware_projects, "project")
        ledger.claim("hosted")
        ledger.finish(first["id"], "unknown", [], "test")
        ledger_for(firmware_projects, "second").path.write_bytes(b"not a database")
        app = FastAPI()
        install(app, firmware_projects._store)
        with TestClient(app) as client:
            assert client.get("/api/admin/usage").status_code == 200
    with connect(account.db) as conn:
        statuses = {row["job_id"]: row["status"] for row in conn.execute(
            "SELECT job_id, status FROM job_usage"
        ).fetchall()}
    assert statuses[first["id"]] == "ready"
    assert statuses[second["id"]] == "queued"


def test_firmware_admission_fails_closed_for_unreadable_owner_ledger(firmware_projects, account):
    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.context import bind

    lab = Lab(firmware_projects, "hosted")
    with bind(account):
        ledger_for(firmware_projects, "second").path.write_bytes(b"not a database")
        with pytest.raises(RuntimeError, match="firmware storage"):
            lab.scenario("project", "a" * 32, "U1", {"id": "functional", "end_ns": 100})


def test_firmware_admission_fails_closed_for_unreadable_current_ledger(firmware_projects, account):
    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.context import bind

    lab = Lab(firmware_projects, "hosted")
    with bind(account):
        ledger_for(firmware_projects, "project").path.write_bytes(b"not a database")
        with pytest.raises(RuntimeError, match="firmware storage"):
            lab.scenario("project", "a" * 32, "U1", {"id": "functional", "end_ns": 100})


def test_firmware_experiment_refusal_preserves_source_and_image(firmware_projects, account, monkeypatch):
    import base64

    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.context import bind

    lab = Lab(firmware_projects, "hosted")
    revision = "a" * 32

    def encode(value):
        return base64.b64encode(value * (4 * 1024 * 1024)).decode()

    with bind(account):
        original = lab.register("project", revision, "U1", encode(b"a"))
        lab.scenario("project", revision, "U1", {"id": "functional", "end_ns": 100})
        first = lab.run("project", revision, "U1", "functional")
        ledger = ledger_for(firmware_projects, "project")
        ledger.claim("hosted")
        ledger.finish(first["id"], "unknown", [], "test")
        source = lab.run("project", revision, "U1", "functional", "experiment", first["id"])
        ledger.claim("hosted")
        ledger.finish(source["id"], "unknown", [], "test")
        lab.register("project", revision, "U1", encode(b"b"))
        monkeypatch.setattr("tracecad.identity.accounting.FIRMWARE_BUDGET_BYTES", 0)
        with pytest.raises(RuntimeError, match="firmware storage budget"):
            lab.run("project", revision, "U1", "functional", "experiment", source["id"])
        assert ledger.get(source["id"])["id"] == source["id"]
        assert (ledger.root / "images" / original["image"]).is_file()


def prepare_firmware(lab, account):
    import base64

    from tracecad.identity.context import bind

    revision = "a" * 32
    with bind(account):
        lab.register("project", revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
        lab.scenario("project", revision, "U1", {"id": "functional", "end_ns": 100})
    return revision


def test_firmware_commit_failure_creates_no_run(firmware_projects, account, monkeypatch):
    from contextlib import contextmanager

    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity import accounting
    from tracecad.identity.context import bind

    lab = Lab(firmware_projects, "hosted")
    revision = prepare_firmware(lab, account)
    original = accounting.connect

    class BrokenCommit:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, *args, **kwargs):
            return self.conn.execute(*args, **kwargs)

        def commit(self):
            raise RuntimeError("commit unavailable")

    @contextmanager
    def connect(*args, **kwargs):
        with original(*args, **kwargs) as conn:
            yield BrokenCommit(conn)

    monkeypatch.setattr(accounting, "connect", connect)
    with bind(account), pytest.raises(RuntimeError, match="commit unavailable"):
        lab.run("project", revision, "U1", "functional")
    with bind(account):
        assert not ledger_for(firmware_projects, "project").recent(revision)


def test_firmware_enqueue_failure_marks_usage_failed(firmware_projects, account, monkeypatch):
    from tracecad.firmware.ledger import Ledger
    from tracecad.firmware.service import Lab
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    lab = Lab(firmware_projects, "hosted")
    revision = prepare_firmware(lab, account)

    def fail(*args, **kwargs):
        raise ValueError("enqueue failed")

    monkeypatch.setattr(Ledger, "enqueue", fail)
    with bind(account), pytest.raises(ValueError, match="enqueue failed"):
        lab.run("project", revision, "U1", "functional")
    with connect(account.db) as conn:
        row = conn.execute("SELECT status FROM job_usage WHERE job_kind='firmware:qualification'").fetchone()
    assert row is not None and row["status"] == "failed"


def test_firmware_usage_exists_before_worker_can_claim(firmware_projects, account, monkeypatch):
    from tracecad.firmware.ledger import Ledger
    from tracecad.firmware.service import Lab
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    lab = Lab(firmware_projects, "hosted")
    revision = prepare_firmware(lab, account)
    original = Ledger.enqueue

    def enqueue(ledger, *args, **kwargs):
        run = original(ledger, *args, **kwargs)
        with connect(account.db) as conn:
            row = conn.execute("SELECT status FROM job_usage WHERE job_id=%s", (run["id"],)).fetchone()
        assert row is not None and row["status"] == "queued"
        assert ledger.claim("hosted")["id"] == run["id"]
        return run

    monkeypatch.setattr(Ledger, "enqueue", enqueue)
    with bind(account):
        lab.run("project", revision, "U1", "functional")


def test_firmware_reconcile_fails_missing_runs_regardless_of_age(firmware_projects, account):
    from tracecad.identity.accounting import _reconcile_firmware
    from tracecad.identity.db import connect, now

    with connect(account.db, write=True) as conn:
        for name, submitted in (("fresh", now()), ("old", now() - 61)):
            conn.execute(
                """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id, submitted_at, status)
                   VALUES (%s, 'firmware:qualification', %s, 'project-id', 'user', %s, 'queued')""",
                (name, name, submitted),
            )
        _reconcile_firmware(conn, firmware_projects._store)
        rows = conn.execute("SELECT id,status FROM job_usage ORDER BY id").fetchall()
    assert {row["id"]: row["status"] for row in rows} == {"fresh": "failed", "old": "failed"}


def test_committed_unpublished_firmware_run_reserves_owner_bytes(firmware_projects, account, monkeypatch):
    import fcntl

    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.accounting import RUN_RESERVE_BYTES
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now

    lab = Lab(firmware_projects, "hosted")
    with bind(account):
        first = ledger_for(firmware_projects, "project")
        second = ledger_for(firmware_projects, "second")
        budget = first.retained_bytes() + second.retained_bytes() + RUN_RESERVE_BYTES // 2
        monkeypatch.setattr("tracecad.identity.accounting.FIRMWARE_BUDGET_BYTES", budget)
        with connect(account.db, write=True) as conn:
            conn.execute(
                """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id, submitted_at, status)
                   VALUES ('fresh', 'firmware:qualification', 'fresh', 'project-id', 'user', %s, 'queued')""",
                (now(),),
            )
        with (first.root / ".publish.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with pytest.raises(RuntimeError, match="firmware storage budget"):
                lab.scenario("second", "a" * 32, "U1", {"id": "functional", "end_ns": 100})


def test_admin_releases_usage_rows_before_measuring_storage(firmware_projects, account, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from tracecad.identity import accounting
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now

    with connect(account.db, write=True) as conn:
        conn.execute(
            """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id, submitted_at, status)
               VALUES ('old', 'firmware:qualification', 'old', 'project-id', 'user', %s, 'queued')""",
            (now() - 61,),
        )
    measuring, proceed = threading.Event(), threading.Event()
    original = accounting._files_size

    def measure(path):
        measuring.set()
        assert proceed.wait(5)
        return original(path)

    monkeypatch.setattr(accounting, "_files_size", measure)
    app = FastAPI()
    accounting.install(app, firmware_projects._store)
    errors = []

    def request():
        try:
            with bind(account), TestClient(app) as client:
                assert client.get("/api/admin/usage").status_code == 200
        except Exception as error:  # noqa: BLE001 - report errors from the worker
            errors.append(error)

    with connect(account.db, write=True) as conn:
        conn.execute("SELECT id FROM projects WHERE id='project-id' FOR UPDATE")
        thread = threading.Thread(target=request)
        thread.start()
        try:
            assert measuring.wait(5)
            conn.execute("SELECT id FROM job_usage WHERE id='old' FOR UPDATE NOWAIT")
        finally:
            proceed.set()
    thread.join(5)
    assert not thread.is_alive()
    assert not errors


def test_simulation_finish_locks_project_before_usage(account, monkeypatch):
    from contextlib import contextmanager

    from tracecad.identity import accounting
    from tracecad.identity.context import bind

    original = accounting.connect

    class TrackedConnection:
        def __init__(self, conn):
            self.conn = conn
            self.project_locked = False

        def execute(self, query, *args, **kwargs):
            if "FROM projects" in query and "FOR UPDATE" in query:
                self.project_locked = True
            if "WHERE job_kind = %s AND job_id = %s" in query:
                assert self.project_locked, "usage update occurred before project lock"
            return self.conn.execute(query, *args, **kwargs)

    @contextmanager
    def connect(*args, **kwargs):
        with original(*args, **kwargs) as conn:
            yield TrackedConnection(conn)

    monkeypatch.setattr(accounting, "connect", connect)
    with bind(account):
        accounting.run_simulation("project", "test", dict)


def test_firmware_admission_rejects_changed_owner(firmware_projects, account, monkeypatch):
    from contextlib import contextmanager

    from tracecad.identity import accounting
    from tracecad.identity.context import bind

    original = accounting.connect

    class ChangedOwner:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, query, *args, **kwargs):
            if query == "SELECT owner_id FROM projects WHERE id = %s":
                return self.conn.execute("SELECT 'changed-owner' AS owner_id")
            return self.conn.execute(query, *args, **kwargs)

    @contextmanager
    def connect(*args, **kwargs):
        with original(*args, **kwargs) as conn:
            yield ChangedOwner(conn)

    monkeypatch.setattr(accounting, "connect", connect)
    with (bind(account), pytest.raises(RuntimeError, match="project owner changed; retry"),
          accounting.firmware_admission(firmware_projects, "project", "a" * 32, "write")):
        pass


def test_firmware_admission_waits_for_transfer_and_rejects_stale_owner(firmware_projects, account, monkeypatch):
    import time
    from contextlib import contextmanager
    from dataclasses import replace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from tracecad.identity import accounting, projects
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now

    with connect(account.db, write=True) as conn:
        conn.execute(
            """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
               VALUES ('project-id', 'editor', 'editor', 'user', %s, %s)""", (now(), now()),
        )
    owner_read, resume_admission = threading.Event(), threading.Event()
    transfer_updated, commit_transfer = threading.Event(), threading.Event()
    admission_done = threading.Event()
    errors, admission_errors, backend_pid = [], [], []
    original_accounting, original_projects = accounting.connect, projects.connect

    class AdmissionConnection:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, query, *args, **kwargs):
            result = self.conn.execute(query, *args, **kwargs)
            if query == "SELECT owner_id FROM projects WHERE slug = %s":
                backend_pid.append(self.conn.info.backend_pid)
                owner_read.set()
                assert resume_admission.wait(5)
            return result

    class TransferConnection:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, query, *args, **kwargs):
            result = self.conn.execute(query, *args, **kwargs)
            if query.startswith("UPDATE projects SET owner_id"):
                transfer_updated.set()
                assert commit_transfer.wait(5)
            return result

    @contextmanager
    def admission_connect(*args, **kwargs):
        with original_accounting(*args, **kwargs) as conn:
            yield AdmissionConnection(conn)

    @contextmanager
    def transfer_connect(*args, **kwargs):
        with original_projects(*args, **kwargs) as conn:
            yield TransferConnection(conn)

    monkeypatch.setattr(accounting, "connect", admission_connect)
    monkeypatch.setattr(projects, "connect", transfer_connect)
    monkeypatch.setattr(projects.notifications, "queue_project_transferred", lambda *args, **kwargs: "skipped")
    app = FastAPI()
    projects.install(app, firmware_projects)

    def admission():
        try:
            with bind(account), accounting.firmware_admission(firmware_projects, "project", "a" * 32, "write"):
                admission_errors.append("admitted")
        except Exception as error:  # noqa: BLE001 - report worker outcome
            admission_errors.append(error)
        finally:
            admission_done.set()

    def transfer():
        try:
            with bind(replace(account, session_id="interactive")), TestClient(app) as client:
                response = client.post("/api/projects/project/transfer", json={"user_id": "editor"})
                assert response.status_code == 200
        except Exception as error:  # noqa: BLE001 - report worker failure
            errors.append(error)

    admission_thread = threading.Thread(target=admission)
    transfer_thread = threading.Thread(target=transfer)
    admission_thread.start()
    try:
        assert owner_read.wait(5)
        transfer_thread.start()
        assert transfer_updated.wait(5)
        resume_admission.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with connect(account.db) as conn:
                waiting = conn.execute(
                    "SELECT wait_event_type, wait_event FROM pg_stat_activity WHERE pid=%s", (backend_pid[0],),
                ).fetchone()
            if waiting and waiting["wait_event_type"] == "Lock" and waiting["wait_event"] == "advisory":
                break
            time.sleep(0.01)
        else:
            pytest.fail("admission did not wait on the transfer advisory lock")
        assert not admission_done.is_set()
    finally:
        resume_admission.set()
        commit_transfer.set()
        admission_thread.join(10)
        if transfer_thread.ident is not None:
            transfer_thread.join(10)
    assert not admission_thread.is_alive() and not transfer_thread.is_alive()
    assert not errors
    assert len(admission_errors) == 1
    assert isinstance(admission_errors[0], RuntimeError)
    assert str(admission_errors[0]) == "project owner changed; retry"


def test_paused_publisher_keeps_old_missing_usage_queued(firmware_projects, account, monkeypatch):
    from tracecad.firmware.ledger import Ledger
    from tracecad.firmware.service import Lab
    from tracecad.identity.accounting import _reconcile_firmware
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now

    lab = Lab(firmware_projects, "hosted")
    revision = prepare_firmware(lab, account)
    entered, resume = threading.Event(), threading.Event()
    original = Ledger.enqueue
    errors = []

    def paused(ledger, *args, **kwargs):
        entered.set()
        assert resume.wait(5)
        return original(ledger, *args, **kwargs)

    def publish():
        try:
            with bind(account):
                lab.run("project", revision, "U1", "functional")
        except Exception as error:  # noqa: BLE001 - report worker failure
            errors.append(error)

    monkeypatch.setattr(Ledger, "enqueue", paused)
    thread = threading.Thread(target=publish)
    thread.start()
    try:
        assert entered.wait(5)
        with connect(account.db, write=True) as conn:
            conn.execute("UPDATE job_usage SET submitted_at=%s WHERE job_kind LIKE 'firmware:%%'", (now() - 1000,))
            _reconcile_firmware(conn, firmware_projects._store)
            assert conn.execute("SELECT status FROM job_usage").fetchone()["status"] == "queued"
    finally:
        resume.set()
        thread.join(5)
    assert not thread.is_alive()
    assert not errors


def test_reconcile_fails_fresh_missing_run_when_publish_lock_is_free(firmware_projects, account):
    from tracecad.identity.accounting import _reconcile_firmware
    from tracecad.identity.db import connect, now

    with connect(account.db, write=True) as conn:
        conn.execute(
            """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id, submitted_at, status)
               VALUES ('fresh', 'firmware:qualification', 'fresh', 'project-id', 'user', %s, 'queued')""", (now(),),
        )
        _reconcile_firmware(conn, firmware_projects._store)
        assert conn.execute("SELECT status FROM job_usage").fetchone()["status"] == "failed"
    assert not (firmware_projects._store._project("project") / "firmware-lab" / "ledger.sqlite3").exists()


def test_reconcile_fails_missing_run_after_publisher_dies(firmware_projects, account):
    import multiprocessing

    from tracecad.identity.accounting import _reconcile_firmware
    from tracecad.identity.db import connect, now

    ready = multiprocessing.Event()
    root = firmware_projects._store._project("project") / "firmware-lab"
    process = multiprocessing.Process(target=_exit_holding_publish_lock, args=(root, ready))
    process.start()
    try:
        assert ready.wait(5)
        process.join(5)
        assert process.exitcode == 0
        with connect(account.db, write=True) as conn:
            conn.execute(
                """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id, submitted_at, status)
                   VALUES ('dead', 'firmware:qualification', 'dead', 'project-id', 'user', %s, 'queued')""", (now(),),
            )
            _reconcile_firmware(conn, firmware_projects._store)
            assert conn.execute("SELECT status FROM job_usage").fetchone()["status"] == "failed"
    finally:
        if process.is_alive():
            process.terminate()
        process.join(5)


def test_reconcile_checks_ledger_again_under_publish_lock(firmware_projects, account, monkeypatch):
    from tracecad.firmware.ledger import Ledger
    from tracecad.firmware.service import ledger_for
    from tracecad.identity.accounting import _reconcile_firmware
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now

    with bind(account):
        ledger = ledger_for(firmware_projects, "project")
        ledger.assign("a" * 32, "U1", "esp32-mini-1-n4", "b" * 64)
        ledger.save_scenario("a" * 32, "U1", {"id": "functional"})
        run = ledger.enqueue("a" * 32, "c" * 64, "U1", "functional", "qualification", "hosted")
        ledger.claim("hosted")
        ledger.finish(run["id"], "unknown", [], "test")
    original = Ledger.usage
    calls = []

    def usage(instance, run_id):
        calls.append(run_id)
        if len(calls) == 1:
            raise KeyError("run not found")
        return original(instance, run_id)

    monkeypatch.setattr(Ledger, "usage", usage)
    with connect(account.db, write=True) as conn:
        conn.execute(
            """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id, submitted_at, status)
               VALUES ('old', 'firmware:qualification', %s, 'project-id', 'user', %s, 'queued')""",
            (run["id"], now() - 1000),
        )
        _reconcile_firmware(conn, firmware_projects._store)
        assert conn.execute("SELECT status FROM job_usage").fetchone()["status"] == "ready"
    assert len(calls) == 2


def test_reconcile_marks_missing_usage_while_publish_lock_is_held(firmware_projects, account):
    import fcntl

    from tracecad.identity.accounting import _reconcile_firmware
    from tracecad.identity.db import connect, now

    class CheckedConnection:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, query, *args, **kwargs):
            if "UPDATE job_usage SET status" in query:
                root = firmware_projects._store._project("project") / "firmware-lab"
                with (root / ".publish.lock").open("a+b") as lock, pytest.raises(BlockingIOError):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self.conn.execute(query, *args, **kwargs)

    with connect(account.db, write=True) as conn:
        conn.execute(
            """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id, submitted_at, status)
               VALUES ('fresh', 'firmware:qualification', 'fresh', 'project-id', 'user', %s, 'queued')""", (now(),),
        )
        _reconcile_firmware(CheckedConnection(conn), firmware_projects._store)


@pytest.mark.parametrize("problem", ["invalid scenario", "missing image"])
def test_invalid_run_does_not_reclaim_data(firmware_projects, account, monkeypatch, problem):
    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.accounting import RUN_RESERVE_BYTES
    from tracecad.identity.context import bind

    lab = Lab(firmware_projects, "hosted")
    revision = prepare_firmware(lab, account)
    with bind(account):
        ledger = ledger_for(firmware_projects, "project")
        if problem == "invalid scenario":
            ledger.save_scenario(revision, "U1", {"id": "functional", "end_ns": 0})
        else:
            image = ledger.snapshot(revision)["assignments"]["U1"]["image"]
            (ledger.root / "images" / image).unlink()
        orphan = ledger.root / "images" / ("e" * 64)
        orphan.write_bytes(b"orphan")
        budget = ledger.retained_bytes() + RUN_RESERVE_BYTES - 1
        monkeypatch.setattr("tracecad.identity.accounting.FIRMWARE_BUDGET_BYTES", budget)
        with pytest.raises(ValueError):
            lab.run("project", revision, "U1", "functional")
        assert orphan.read_bytes() == b"orphan"


def test_partial_reclaim_refuses_admission(firmware_projects, account, monkeypatch):
    from pathlib import Path

    from tracecad.firmware.models import Scenario
    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.identity.context import bind

    lab = Lab(firmware_projects, "hosted")
    revision = prepare_firmware(lab, account)
    scenario = {"id": "new", "end_ns": 100}
    data = Scenario.model_validate(scenario).model_dump(mode="json", exclude_none=True)
    incoming = len(json.dumps(data, allow_nan=False).encode()) + 16 * 1024
    with bind(account):
        ledger = ledger_for(firmware_projects, "project")
        for name in ("d" * 64, "e" * 64):
            (ledger.root / "images" / name).write_bytes(b"x" * 50000)
        budget = ledger.retained_bytes() + incoming - 90000
        monkeypatch.setattr("tracecad.identity.accounting.FIRMWARE_BUDGET_BYTES", budget)
        original = Path.unlink
        calls = []

        def unlink(path, *args, **kwargs):
            calls.append(path)
            if len(calls) == 2:
                raise OSError("disk error")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", unlink)
        with pytest.raises(RuntimeError, match="firmware storage budget reached"):
            lab.scenario("project", revision, "U1", scenario)
        assert len(calls) == 2
