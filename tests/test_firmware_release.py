import asyncio
import hashlib
import json
import threading
import time
from contextlib import contextmanager

import pytest

from tracecad.fabrication import target_of
from tracecad.firmware.qualification import digest, evaluate, record_exception
from tracecad.firmware.service import ledger_for
from tracecad.jobs import REQUIRED_STEPS, Jobs
from tracecad.manufacturing import SUBMISSION
from tracecad.store import Store


class ReleaseStore(Store):
    def __init__(self, root, design):
        super().__init__(root)
        self.design = design
        self.revision = "a" * 32

    def inspect(self, name, revision=None):
        return {"revision": self.revision if revision is None else revision, "design": self.design}

    def job_dir(self, name, job_id):
        return self.root / "jobs" / name / job_id

    def evidence_dir(self, name):
        return self.root / "evidence" / name

    @contextmanager
    def release_read(self, name, revision):
        with self._lock(name):
            if self.revision != revision:
                raise RuntimeError("revision conflict")
            yield self.design

    @contextmanager
    def firmware_write(self, name, revision, capability):
        with self.release_read(name, revision) as design:
            yield design


@pytest.fixture
def release(tmp_path):
    design = {"name": "board", "components": [
        {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "signal"},
         "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "source": "https://example.com/mcu"}}
    ]}
    store = ReleaseStore(tmp_path, design)
    ledger = ledger_for(store, "project")
    rev = store.revision
    ledger.assign(rev, "U1", "esp32-mini-1-n4", "b" * 64)
    ledger.save_scenario(rev, "U1", {"id": "functional", "end_ns": 100, "checks": [{"kind": "level"}]})
    run = ledger.enqueue(rev, digest(design), "U1", "functional", "qualification", "local")
    ledger.claim("local")
    ledger.finish(run["id"], "pass", [{"status": "pass"}], "engine")
    snapshot = ledger.snapshot(rev)
    evaluation = evaluate(design, rev, snapshot)
    binding = {"revision": rev, "design_sha256": digest(design),
               "evaluation": evaluation, "snapshot": {"runs": snapshot["runs"]}}
    jobs = Jobs(store)
    job_id = "c" * 32
    folder = store.job_dir("project", job_id)
    (folder / "files").mkdir(parents=True)
    (folder / "files" / SUBMISSION).write_bytes(b"approved")
    gate = {"job_id": job_id, "status": "eligible", "revision": rev,
            "steps": [{"id": key, "status": "pass", "revision": rev} for key in REQUIRED_STEPS],
            "blockers": [], "submission_files": [SUBMISSION],
            "submission_sha256": hashlib.sha256(b"approved").hexdigest(),
            "firmware": evaluation, "firmware_binding": binding, "fabrication": target_of(design)}
    job = {"id": job_id, "revision": rev, "kind": "manufacturing", "status": "ready",
           "created_at": "2026-01-01", "files": [SUBMISSION], "gate": gate}
    (folder / "job.json").write_text(json.dumps(job))
    return store, ledger, jobs, job


@pytest.mark.parametrize("change", ["assignment", "run", "exception", "head", "attempt"])
def test_change_after_hash_refuses_archive(release, monkeypatch, change):
    import tracecad.jobs as module

    store, ledger, jobs, job = release
    rev = job["revision"]
    if change == "exception":
        with ledger._db() as db:
            db.execute("DELETE FROM run_transitions")
            db.execute("DELETE FROM runs")
        current = evaluate(store.design, rev, ledger.snapshot(rev))
        record_exception(ledger, store.design, rev, "U1", "functional", "hardware",
                         "first review", "owner", current["fingerprint"])
        snapshot = ledger.snapshot(rev)
        evaluation = evaluate(store.design, rev, snapshot)
        job["gate"]["firmware"] = evaluation
        job["gate"]["firmware_binding"] = {
            "revision": rev, "design_sha256": digest(store.design),
            "evaluation": evaluation, "snapshot": {"runs": snapshot["runs"]},
        }
        (store.job_dir("project", job["id"]) / "job.json").write_text(json.dumps(job))

    def mutate(handle):
        result = hashlib.sha256(handle.read()).hexdigest()
        if change == "assignment":
            ledger.assign(rev, "U1", "esp32-mini-1-n4", "d" * 64)
        elif change == "run":
            run = ledger.enqueue(rev, digest(store.design), "U1", "functional", "qualification", "local")
            ledger.claim("local")
            ledger.finish(run["id"], "fail", [{"status": "fail"}], "engine")
        elif change == "exception":
            current = evaluate(store.design, rev, ledger.snapshot(rev))
            record_exception(ledger, store.design, rev, "U1", "functional", "hardware",
                             "verified", "owner", current["fingerprint"])
        elif change == "head":
            store.revision = "e" * 32
        else:
            other = {**job, "id": "f" * 32, "created_at": "2026-01-02"}
            directory = store.job_dir("project", other["id"])
            directory.mkdir()
            (directory / "job.json").write_text(json.dumps(other))
        return result

    monkeypatch.setattr(module, "_hash_handle", mutate, raising=False)
    with pytest.raises(FileNotFoundError):
        jobs.open_submission("project", job["id"])


def test_open_handle_survives_file_replacement(release):
    store, _, jobs, job = release
    path = store.job_dir("project", job["id"]) / "files" / SUBMISSION
    with jobs.open_submission("project", job["id"]) as handle:
        replacement = path.with_suffix(".new")
        replacement.write_bytes(b"replacement")
        replacement.replace(path)
        assert handle.read() == b"approved"


def test_refusal_closes_open_archive(release, monkeypatch):
    import tracecad.jobs as module

    _, _, jobs, job = release
    handles = []

    def wrong_digest(handle):
        handles.append(handle)
        return "wrong"

    monkeypatch.setattr(module, "_hash_handle", wrong_digest)
    with pytest.raises(FileNotFoundError):
        jobs.open_submission("project", job["id"])
    assert handles[0].closed


@pytest.mark.parametrize("error", [RuntimeError("bug"), ValueError("bug")])
def test_release_programming_errors_propagate_and_close(release, monkeypatch, error):
    import tracecad.jobs as module

    store, _, jobs, job = release
    handles = []
    original = module._hash_handle

    def capture(handle):
        handles.append(handle)
        return original(handle)

    @contextmanager
    def fail(name, revision):
        raise error
        yield

    monkeypatch.setattr(module, "_hash_handle", capture)
    monkeypatch.setattr(store, "release_read", fail)
    with pytest.raises(type(error), match="bug"):
        jobs.open_submission("project", job["id"])
    assert handles[0].closed


def test_release_database_error_propagates_and_closes(release, monkeypatch):
    import psycopg

    import tracecad.jobs as module

    store, _, jobs, job = release
    handles = []
    original = module._hash_handle

    def capture(handle):
        handles.append(handle)
        return original(handle)

    @contextmanager
    def fail(name, revision):
        raise psycopg.OperationalError("database unavailable")
        yield

    monkeypatch.setattr(module, "_hash_handle", capture)
    monkeypatch.setattr(store, "release_read", fail)
    with pytest.raises(psycopg.OperationalError):
        jobs.open_submission("project", job["id"])
    assert handles[0].closed


def test_database_error_returns_503(release, monkeypatch):
    import psycopg
    from fastapi.testclient import TestClient

    from tracecad.api import create_app

    store, _, _, job = release

    @contextmanager
    def fail(name, revision):
        raise psycopg.OperationalError("database unavailable")
        yield

    monkeypatch.setattr(store, "release_read", fail)
    client = TestClient(create_app(store, None), base_url="http://localhost")
    response = client.get(f"/api/projects/project/jobs/{job['id']}/files/{SUBMISSION}")
    assert response.status_code == 503


def test_corrupt_revision_is_refused(release, monkeypatch):
    store, _, jobs, job = release

    def corrupt(*args):
        raise ValueError("revision source has changed")

    monkeypatch.setattr(store, "inspect", corrupt)
    with pytest.raises(FileNotFoundError):
        jobs.open_submission("project", job["id"])


@pytest.mark.parametrize("kind", ["symlink", "directory", "oversize"])
def test_refuses_nonregular_or_oversized_archive(release, monkeypatch, kind):
    import tracecad.jobs as module

    store, _, jobs, job = release
    path = store.job_dir("project", job["id"]) / "files" / SUBMISSION
    if kind == "symlink":
        path.unlink()
        path.symlink_to("/dev/null")
    elif kind == "directory":
        path.unlink()
        path.mkdir()
    else:
        monkeypatch.setattr(module, "MAX_FILE_BYTES", 7)
    with pytest.raises(FileNotFoundError):
        jobs.open_submission("project", job["id"])


def test_route_serves_open_handle_and_closes_it(release, monkeypatch):
    from fastapi.testclient import TestClient

    from tracecad.api import create_app

    store, _, _, job = release
    original = Jobs.open_submission
    handles = []

    def open_then_replace(self, name, job_id):
        handle = original(self, name, job_id)
        handles.append(handle)
        path = store.job_dir(name, job_id) / "files" / SUBMISSION
        replacement = path.with_suffix(".new")
        replacement.write_bytes(b"replacement")
        replacement.replace(path)
        return handle

    monkeypatch.setattr(Jobs, "open_submission", open_then_replace)
    client = TestClient(create_app(store, None), base_url="http://localhost")
    url = f"/api/projects/project/jobs/{job['id']}/files/{SUBMISSION}"
    response = client.get(url)
    assert response.status_code == 200
    assert response.content == b"approved"
    assert response.headers["content-length"] == "8"
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"] == f'attachment; filename="{SUBMISSION}"'
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert handles[0].closed
    assert client.get(url).status_code == 404


def test_route_closes_handle_on_disconnect(release, monkeypatch, tmp_path):
    from tracecad.api import create_app

    store, _, _, job = release
    path = tmp_path / "large.zip"
    path.write_bytes(b"x" * (1024 * 1024))
    handle = path.open("rb")
    monkeypatch.setattr(Jobs, "open_submission", lambda *args: handle)
    app = create_app(store, None)
    endpoint = next(route.endpoint for route in app.routes if getattr(route, "path", "").endswith("/files/{filename}"))
    response = endpoint("project", job["id"], SUBMISSION)

    async def request():
        sent = asyncio.Event()

        async def receive():
            await sent.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body":
                sent.set()
                await asyncio.sleep(0)

        await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)

    asyncio.run(request())
    assert handle.closed


def test_route_reads_chunks_off_event_loop(release, monkeypatch, tmp_path):
    from tracecad.api import create_app

    store, _, _, job = release
    path = tmp_path / "archive.zip"
    path.write_bytes(b"approved")
    handle = path.open("rb")
    threads = []

    class Tracked:
        def read(self, size):
            threads.append(threading.get_ident())
            return handle.read(size)

        def fileno(self):
            return handle.fileno()

        def close(self):
            handle.close()

    monkeypatch.setattr(Jobs, "open_submission", lambda *args: Tracked())
    app = create_app(store, None)
    endpoint = next(route.endpoint for route in app.routes if getattr(route, "path", "").endswith("/files/{filename}"))
    response = endpoint("project", job["id"], SUBMISSION)
    event_thread = threading.get_ident()

    async def request():
        async def receive():
            await asyncio.Event().wait()

        async def send(message):
            pass

        await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)

    asyncio.run(request())
    assert threads and all(thread != event_thread for thread in threads)
    assert handle.closed


def test_route_closes_handle_if_response_setup_fails(release, monkeypatch, tmp_path):
    from tracecad.api import create_app

    store, _, _, job = release
    path = tmp_path / "archive.zip"
    path.write_bytes(b"approved")
    handle = path.open("rb")
    monkeypatch.setattr(Jobs, "open_submission", lambda *args: handle)
    app = create_app(store, None)
    endpoint = next(route.endpoint for route in app.routes if getattr(route, "path", "").endswith("/files/{filename}"))

    def fail(_fd):
        raise OSError("stat failed")

    with monkeypatch.context() as patcher:
        patcher.setattr("tracecad.api.os.fstat", fail)
        with pytest.raises(OSError, match="stat failed"):
            endpoint("project", job["id"], SUBMISSION)
    assert handle.closed


def test_release_locks_block_firmware_and_ledger_writes(release, monkeypatch):
    store, ledger, jobs, job = release
    entered, release_lock = threading.Event(), threading.Event()
    finished = [threading.Event(), threading.Event()]
    original = ledger.__class__.frozen if hasattr(ledger.__class__, "frozen") else None

    @contextmanager
    def frozen(self, revision):
        with original(self, revision) as snapshot:
            entered.set()
            assert release_lock.wait(5)
            yield snapshot

    monkeypatch.setattr(ledger.__class__, "frozen", frozen, raising=False)
    result = []

    def download():
        with jobs.open_submission("project", job["id"]) as handle:
            result.append(handle.read())

    def write_project():
        with store.firmware_write("project", job["revision"], "write"):
            finished[0].set()

    def write_ledger():
        ledger.assign(job["revision"], "U1", "esp32-mini-1-n4", "d" * 64)
        finished[1].set()

    reader = threading.Thread(target=download)
    reader.start()
    try:
        assert entered.wait(5)
        writers = [threading.Thread(target=write_project), threading.Thread(target=write_ledger)]
        for writer in writers:
            writer.start()
        assert not finished[0].wait(0.1)
        assert not finished[1].wait(0.1)
    finally:
        release_lock.set()
        reader.join(5)
        for writer in locals().get("writers", []):
            writer.join(5)
    assert result == [b"approved"]
    assert all(event.is_set() for event in finished)


def test_hosted_viewer_download_and_outsider_denial(identity_db, tmp_path):
    from fastapi.testclient import TestClient
    from test_project_acl import _user

    from tracecad.api import create_app
    from tracecad.cli import example
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect, now
    from tracecad.identity.scoped_store import ScopedStore

    for user_id in ("owner", "viewer", "outsider"):
        _user(identity_db, user_id)
    raw = Store(tmp_path)
    scoped = ScopedStore(raw)
    with bind(Principal(identity_db, "owner", "member", "web")):
        project = scoped.save(example("led-circuit"), None)
    rev = project["revision"]
    design = project["design"]
    snapshot = ledger_for(raw, "led-circuit").snapshot(rev)
    evaluation = evaluate(design, rev, snapshot)
    binding = {"revision": rev, "design_sha256": digest(design),
               "evaluation": evaluation, "snapshot": {"runs": snapshot["runs"]}}
    job_id = "c" * 32
    folder = raw.job_dir("led-circuit", job_id)
    (folder / "files").mkdir(parents=True)
    (folder / "files" / SUBMISSION).write_bytes(b"approved")
    gate = {"job_id": job_id, "status": "eligible", "revision": rev,
            "steps": [{"id": key, "status": "pass", "revision": rev} for key in REQUIRED_STEPS],
            "blockers": [], "submission_files": [SUBMISSION],
            "submission_sha256": hashlib.sha256(b"approved").hexdigest(),
            "firmware": evaluation, "firmware_binding": binding, "fabrication": target_of(design)}
    job = {"id": job_id, "revision": rev, "kind": "manufacturing", "status": "ready",
           "created_at": "2026-01-01", "files": [SUBMISSION], "gate": gate}
    (folder / "job.json").write_text(json.dumps(job))
    with connect(identity_db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug = %s", ("led-circuit",)).fetchone()["id"]
        conn.execute(
            """INSERT INTO project_members (project_id,user_id,role,granted_by,created_at,updated_at)
               VALUES (%s,'viewer','viewer','owner',%s,%s)""", (project_id, now(), now()))
    client = TestClient(create_app(scoped, None), base_url="http://localhost")
    url = f"/api/projects/led-circuit/jobs/{job_id}/files/{SUBMISSION}"
    with bind(Principal(identity_db, "viewer", "member", "web")):
        response = client.get(url)
        assert response.status_code == 200
        assert response.content == b"approved"
    with bind(Principal(identity_db, "outsider", "member", "web")):
        assert client.get(url).status_code == 404


@pytest.mark.parametrize("operation", ["release", "firmware"])
def test_revoked_member_waiting_for_project_lock_is_denied(identity_db, tmp_path, monkeypatch, operation):
    from test_project_acl import _user

    from tracecad.cli import example
    from tracecad.identity import accounting, scoped_store
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect, now
    from tracecad.identity.scoped_store import ScopedStore

    for user_id in ("owner", "viewer"):
        _user(identity_db, user_id)
    store = ScopedStore(Store(tmp_path))
    with bind(Principal(identity_db, "owner", "member", "web")):
        project = store.save(example("led-circuit"), None)
    with connect(identity_db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug=%s", ("led-circuit",)).fetchone()["id"]
        conn.execute(
            """INSERT INTO project_members (project_id,user_id,role,granted_by,created_at,updated_at)
               VALUES (%s,'viewer','editor','owner',%s,%s)""", (project_id, now(), now()))

    entered = threading.Event()
    backend = []
    real_connect = scoped_store.connect

    class ObservedConnection:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, query, *args):
            if "FOR UPDATE" in query:
                backend.append(self.conn.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"])
                entered.set()
            return self.conn.execute(query, *args)

    @contextmanager
    def observed_connect(*args, **kwargs):
        with real_connect(*args, **kwargs) as conn:
            yield ObservedConnection(conn)

    monkeypatch.setattr(scoped_store, "connect", observed_connect)
    monkeypatch.setattr(accounting, "connect", observed_connect)
    result = []

    def download():
        with bind(Principal(identity_db, "viewer", "member", "web")):
            try:
                access = (store.release_read("led-circuit", project["revision"]) if operation == "release"
                          else store.firmware_write("led-circuit", project["revision"], "write"))
                with access:
                    result.append("allowed")
            except FileNotFoundError:
                result.append("denied")

    with connect(identity_db, write=True) as revoker:
        revoker.execute("SELECT id FROM projects WHERE id=%s FOR UPDATE", (project_id,))
        revoker.execute("DELETE FROM project_members WHERE project_id=%s AND user_id='viewer'", (project_id,))
        thread = threading.Thread(target=download)
        thread.start()
        assert entered.wait(5)
        deadline = time.monotonic() + 5
        with connect(identity_db) as observer:
            while time.monotonic() < deadline:
                if observer.execute("SELECT cardinality(pg_blocking_pids(%s)) AS count", (backend[0],)).fetchone()["count"]:
                    break
            else:
                pytest.fail("download did not wait on the project lock")
    thread.join(5)
    assert not thread.is_alive()
    assert result == ["denied"]
