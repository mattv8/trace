import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime

import psycopg
import pytest
from fastapi.testclient import TestClient

from tracecad.cli import example
from tracecad.store import Store


def test_relative_store_reads_after_write(tmp_path, monkeypatch):
    from tracecad import project_notes as notes

    monkeypatch.chdir(tmp_path)
    store = Store("relative")
    store.save(example("led-circuit"), None)
    notes.add(store, "led-circuit", "note", agent=True)
    assert notes.read(store, "led-circuit")["total"] == 1
    assert notes.summary(store, "led-circuit") == {"count": 1, "change": 1}


def test_first_uncommitted_note_is_invisible_and_uses_head(tmp_path, monkeypatch):
    from tracecad import project_notes as notes

    store = Store(tmp_path)
    first = store.save(example("led-circuit"), None)
    second = store.save(first["design"], first["revision"])
    entered, release = threading.Event(), threading.Event()
    original = notes._write
    result = []

    @contextmanager
    def paused(directory):
        with original(directory) as db:
            entered.set()
            assert release.wait(5)
            yield db

    def add():
        result.append(notes.add(store, "led-circuit", "note", agent=True))

    monkeypatch.setattr(notes, "_write", paused)
    monkeypatch.setattr(store, "inspect", lambda *args: pytest.fail("notes must not inspect the project"))
    thread = threading.Thread(target=add)
    thread.start()
    try:
        assert entered.wait(5)
        assert notes.read(store, "led-circuit") == {"total": 0, "notes": []}
        assert notes.summary(store, "led-circuit") == {"count": 0, "change": 0}
    finally:
        release.set()
        thread.join(10)
    assert result[0]["revision"] == second["revision"]
    assert notes.summary(store, "led-circuit") == {"count": 1, "change": 1}


@pytest.mark.parametrize("operation", ["add", "edit"])
def test_saved_note_survives_name_lookup_failure(identity_db, tmp_path, monkeypatch, operation):
    from test_project_acl import _user

    from tracecad import project_notes as notes
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.scoped_store import ScopedStore

    _user(identity_db, "owner")
    store = ScopedStore(Store(tmp_path))

    def unavailable(rows):
        raise psycopg.OperationalError("identity unavailable")

    with bind(Principal(identity_db, "owner", "member", "mcp", client="Test")):
        store.save(example("led-circuit"), None)
        first = notes.add(store, "led-circuit", "first", agent=True)
        with monkeypatch.context() as patch:
            patch.setattr(notes, "_names", unavailable)
            result = (notes.add(store, "led-circuit", "new", agent=True) if operation == "add"
                      else notes.edit(store, "led-circuit", first["id"], "edited", 1, agent=True))
        assert result["author"]["name"] is None
        assert notes.read(store, "led-circuit")["total"] == (2 if operation == "add" else 1)


@pytest.mark.parametrize("operation", ["add", "edit", "remove", "inside"])
def test_identity_transaction_end_failure(identity_db, tmp_path, monkeypatch, caplog, operation):
    from test_project_acl import _user

    from tracecad import project_notes as notes
    from tracecad.identity import scoped_store
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect
    from tracecad.identity.scoped_store import ScopedStore

    _user(identity_db, "owner")
    store = ScopedStore(Store(tmp_path))
    owner = Principal(identity_db, "owner", "member", "web")
    with bind(owner):
        store.save(example("led-circuit"), None)
        original = notes.add(store, "led-circuit", "original", agent=False)
        before = notes.read(store, "led-circuit")
    real_connect = scoped_store.connect
    original_write = notes._write

    @contextmanager
    def fail_at_end(*args, **kwargs):
        with real_connect(*args, **kwargs) as conn:
            yield conn
            raise psycopg.OperationalError("sensitive connection details")

    @contextmanager
    def fail_inside(directory):
        with original_write(directory) as db:
            yield db
            raise psycopg.OperationalError("notes transaction failed")

    with bind(owner), monkeypatch.context() as patch:
        patch.setattr(scoped_store, "connect", fail_at_end)
        if operation == "inside":
            patch.setattr(notes, "_write", fail_inside)
        if operation in {"remove", "inside"}:
            with pytest.raises(psycopg.OperationalError):
                if operation == "remove":
                    notes.remove(store, "led-circuit", original["id"], 1, agent=False)
                else:
                    notes.add(store, "led-circuit", "new", agent=False)
        elif operation == "add":
            result = notes.add(store, "led-circuit", "new", agent=False)
        else:
            result = notes.edit(store, "led-circuit", original["id"], "edited", 1, agent=False)

    with bind(owner):
        actual = notes.read(store, "led-circuit")
    if operation == "add":
        assert actual["total"] == 2
        assert sum(note["id"] == result["id"] and note["version"] == 1 for note in actual["notes"]) == 1
    elif operation == "edit":
        assert actual["total"] == 1
        assert actual["notes"][0]["id"] == result["id"] == original["id"]
        assert actual["notes"][0]["version"] == result["version"] == 2
    elif operation == "inside":
        assert actual == before
    else:
        assert actual["total"] == 0
        with connect(identity_db) as conn:
            assert conn.execute("SELECT id FROM audit_events WHERE action='project.note.remove'").fetchall() == []
    if operation in {"add", "edit"}:
        assert "led-circuit" in caplog.text and "OperationalError" in caplog.text
        assert "sensitive connection details" not in caplog.text


@pytest.mark.parametrize("operation", ["add", "edit", "remove"])
def test_note_write_waits_for_project_lock(identity_db, tmp_path, monkeypatch, operation):
    from test_project_acl import _user

    from tracecad import project_notes as notes
    from tracecad.identity import scoped_store
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect, now
    from tracecad.identity.scoped_store import ScopedStore

    for user in ("owner", "editor"):
        _user(identity_db, user)
    store = ScopedStore(Store(tmp_path))
    with bind(Principal(identity_db, "owner", "member", "web")):
        store.save(example("led-circuit"), None)
        note = notes.add(store, "led-circuit", "initial", agent=False)
        before = notes.read(store, "led-circuit"), notes.summary(store, "led-circuit")
    with connect(identity_db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug='led-circuit'").fetchone()["id"]
        conn.execute("INSERT INTO project_members (project_id,user_id,role,granted_by,created_at,updated_at) "
                     "VALUES (%s,'editor','editor','owner',%s,%s)", (project_id, now(), now()))
    entered = threading.Event()
    backend = []
    real_connect = scoped_store.connect

    class Observed:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, query, *args):
            if "FOR UPDATE" in query:
                backend.append(self.conn.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"])
                entered.set()
            return self.conn.execute(query, *args)

    @contextmanager
    def observed(*args, **kwargs):
        with real_connect(*args, **kwargs) as conn:
            yield Observed(conn)

    monkeypatch.setattr(scoped_store, "connect", observed)
    outcome = []

    def change():
        with bind(Principal(identity_db, "editor", "member", "web")):
            try:
                if operation == "add":
                    notes.add(store, "led-circuit", "new", agent=False)
                elif operation == "edit":
                    notes.edit(store, "led-circuit", note["id"], "new", 1, agent=False)
                else:
                    notes.remove(store, "led-circuit", note["id"], 1, agent=False)
                outcome.append("allowed")
            except (FileNotFoundError, PermissionError):
                outcome.append("denied")

    with connect(identity_db, write=True) as conn:
        conn.execute("SELECT id FROM projects WHERE id=%s FOR UPDATE", (project_id,))
        if operation == "edit":
            conn.execute("UPDATE projects SET state='archived' WHERE id=%s", (project_id,))
        else:
            conn.execute("DELETE FROM project_members WHERE project_id=%s AND user_id='editor'", (project_id,))
        thread = threading.Thread(target=change)
        thread.start()
        waited = entered.wait(2)
        if waited:
            deadline = time.monotonic() + 5
            with connect(identity_db) as observer:
                while time.monotonic() < deadline:
                    if observer.execute("SELECT cardinality(pg_blocking_pids(%s)) AS count",
                                        (backend[0],)).fetchone()["count"]:
                        break
                else:
                    pytest.fail("note write did not wait for the project row")
    thread.join(10)
    assert waited
    assert outcome == ["denied"]
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE projects SET state='active' WHERE id=%s", (project_id,))
        events = conn.execute("SELECT id FROM audit_events WHERE action='project.note.remove'").fetchall()
    with bind(Principal(identity_db, "owner", "member", "web")):
        assert (notes.read(store, "led-circuit"), notes.summary(store, "led-circuit")) == before
    assert events == []


@pytest.mark.parametrize("operation", ["add", "edit", "remove"])
def test_note_transaction_holds_project_lock(identity_db, tmp_path, monkeypatch, operation):
    from test_project_acl import _user

    from tracecad import project_notes as notes
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect
    from tracecad.identity.scoped_store import ScopedStore

    _user(identity_db, "owner")
    store = ScopedStore(Store(tmp_path))
    owner = Principal(identity_db, "owner", "member", "web")
    with bind(owner):
        store.save(example("led-circuit"), None)
        note = notes.add(store, "led-circuit", "original", agent=False)
    entered, release = threading.Event(), threading.Event()
    original = notes._write
    outcome = []

    @contextmanager
    def paused(directory):
        with original(directory) as db:
            yield db
            entered.set()
            assert release.wait(10)

    def change():
        with bind(owner):
            if operation == "add":
                notes.add(store, "led-circuit", "new", agent=False)
            elif operation == "edit":
                notes.edit(store, "led-circuit", note["id"], "new", 1, agent=False)
            else:
                notes.remove(store, "led-circuit", note["id"], 1, agent=False)
        outcome.append("ok")

    monkeypatch.setattr(notes, "_write", paused)
    thread = threading.Thread(target=change)
    thread.start()
    try:
        assert entered.wait(10)
        with pytest.raises(psycopg.errors.LockNotAvailable), connect(identity_db, write=True) as conn:
            conn.execute("SELECT id FROM projects WHERE slug='led-circuit' FOR UPDATE NOWAIT")
    finally:
        release.set()
        thread.join(10)
    assert outcome == ["ok"]


def test_timestamp_includes_zero_microseconds(monkeypatch):
    from tracecad import project_notes

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 23, 12, 0, 0, tzinfo=UTC)

    monkeypatch.setattr(project_notes, "datetime", FixedDatetime)
    assert project_notes._timestamp() == "2026-12-23T12:00:00.000000Z"


def test_notes_lifecycle_does_not_change_project(tmp_path):
    from tracecad import project_notes

    store = Store(tmp_path)
    project = store.save(example("led-circuit"), None)
    name = project["name"]
    assert project_notes.summary(store, name) == {"count": 0, "change": 0}
    note = project_notes.add(store, name, " hello\r\nworld ", agent=True)
    assert note["text"] == "hello\nworld"
    assert note["revision"] == project["revision"]
    assert note["author"] == {"kind": "agent", "client": None, "name": None, "mine": True}
    assert project_notes.read(store, name) == {"total": 1, "notes": [note]}
    edited = project_notes.edit(store, name, note["id"], "updated", 1, agent=False)
    assert edited["version"] == 2
    assert edited["editor"]["kind"] == "person"
    assert project_notes.summary(store, name) == {"count": 1, "change": 2}
    assert project_notes.remove(store, name, note["id"], 2, agent=False) == {"removed": note["id"]}
    assert project_notes.summary(store, name) == {"count": 0, "change": 3}
    current = store.inspect(name)
    assert current["revision"] == project["revision"]
    assert current["history"] == project["history"]
    next_project = store.save(project["design"], project["revision"])
    next_note = project_notes.add(store, name, "next", agent=True)
    assert next_note["revision"] == next_project["revision"]


def test_notes_refusals_preserve_state(tmp_path):
    from tracecad import project_notes
    from tracecad.firmware.refusals import Conflict, Refusal

    store = Store(tmp_path)
    store.save(example("led-circuit"), None)
    note = project_notes.add(store, "led-circuit", "hello", agent=False)
    before = project_notes.read(store, "led-circuit"), project_notes.summary(store, "led-circuit")
    with pytest.raises(Refusal, match="Write some text first"):
        project_notes.add(store, "led-circuit", "  ", agent=False)
    with pytest.raises(Refusal, match="8,000"):
        project_notes.add(store, "led-circuit", "x" * 8001, agent=False)
    with pytest.raises(Conflict):
        project_notes.edit(store, "led-circuit", note["id"], "new", 2, agent=False)
    with pytest.raises(Conflict):
        project_notes.remove(store, "led-circuit", note["id"], 2, agent=False)
    with pytest.raises(PermissionError) as forbidden:
        project_notes.remove(store, "led-circuit", note["id"], 1, agent=True)
    assert str(forbidden.value) == "Agents can't change notes that people wrote."
    with pytest.raises(PermissionError) as forbidden:
        project_notes.edit(store, "led-circuit", note["id"], "no", 1, agent=True)
    assert str(forbidden.value) == "Agents can't change notes that people wrote."
    assert (project_notes.read(store, "led-circuit"), project_notes.summary(store, "led-circuit")) == before


def test_search_limit_editor_and_boundaries(tmp_path):
    from tracecad import project_notes as notes
    from tracecad.firmware.refusals import Refusal

    store = Store(tmp_path)
    store.save(example("led-circuit"), None)
    person = notes.add(store, "led-circuit", "Straße", agent=False)
    agent = notes.add(store, "led-circuit", "x" * 8000, agent=True)
    assert notes.read(store, "led-circuit", search="STRASSE")["notes"] == [person]
    assert notes.read(store, "led-circuit", limit=1) == {"total": 2, "notes": [agent]}
    with pytest.raises(ValueError):
        notes.read(store, "led-circuit", limit=0)
    with pytest.raises(ValueError):
        notes.add(store, "led-circuit", "\x00", agent=True)
    for bad_id in ("BAD", "a" * 32):
        with pytest.raises(FileNotFoundError, match="note not found"):
            notes.remove(store, "led-circuit", bad_id, 1, agent=False)
    edited = notes.edit(store, "led-circuit", agent["id"], "person", 1, agent=False)
    assert edited["editor"]["kind"] == "person"
    edited = notes.edit(store, "led-circuit", agent["id"], "agent", 2, agent=True)
    assert edited["editor"] is None
    for _ in range(498):
        notes.add(store, "led-circuit", "x", agent=True)
    before = notes.summary(store, "led-circuit")
    with pytest.raises(Refusal, match="500 notes"):
        notes.add(store, "led-circuit", "x", agent=True)
    assert notes.summary(store, "led-circuit") == before == {"count": 500, "change": 502}
    from tracecad.api import create_app

    with TestClient(create_app(store, None), base_url="http://localhost") as client:
        response = client.post("/api/projects/led-circuit/notes", json={"text": "x"})
        assert response.status_code == 400
        assert response.json() == {"code": "notes-full",
                                   "detail": "This project has 500 notes, the most it can keep. Remove some first."}


def test_concurrent_writes_and_uncommitted_file(tmp_path):
    from tracecad import project_notes as notes

    store = Store(tmp_path)
    store.save(example("led-circuit"), None)
    directory = store.notes_dir("led-circuit")
    directory.mkdir()
    with sqlite3.connect(directory / "notes.sqlite3"):
        assert notes.read(store, "led-circuit") == {"total": 0, "notes": []}
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda index: notes.add(store, "led-circuit", str(index), agent=True), range(24)))
    assert notes.summary(store, "led-circuit") == {"count": 24, "change": 24}


def test_http_routes_and_damaged_database(tmp_path, caplog):
    from tracecad.api import create_app

    store = Store(tmp_path)
    project = store.save(example("led-circuit"), None)
    with TestClient(create_app(store, None), base_url="http://localhost", raise_server_exceptions=False) as client:
        base = "/api/projects/led-circuit"
        assert client.get(base).json()["project_notes"] == {"count": 0, "change": 0}
        note = client.post(base + "/notes", json={"text": "hi"}).json()
        assert client.get(base + "/notes").json()["notes"] == [note]
        assert client.get(base + "/revisions/" + project["revision"]).json()["project_notes"]["count"] == 1
        assert client.post(base + "/notes", json={"text": "", "extra": True}).status_code == 400
        empty = client.post(base + "/notes", json={"text": ""})
        assert empty.status_code == 400
        assert empty.json() == {"code": "note-empty", "detail": "Write some text first."}
        long = client.post(base + "/notes", json={"text": "x" * 8001})
        assert long.status_code == 400
        assert long.json() == {"code": "note-too-long", "detail": "A note can have at most 8,000 characters."}
        assert client.post(base + "/notes", content=b"x" * 100001).status_code == 413
        astral = client.post(base + "/notes", json={"text": "😀" * 8000})
        assert astral.status_code == 200
        assert client.delete(base + "/notes/" + astral.json()["id"] + "?version=1").status_code == 200
        path = base + "/notes/" + note["id"]
        assert client.post(path, json={"text": "updated", "version": 1}).json()["version"] == 2
        stale = client.post(path, json={"text": "old", "version": 1})
        assert stale.status_code == 409
        assert stale.json() == {"code": "note-changed", "detail": "The note changed. Nothing was saved."}
        assert client.delete(path).status_code == 400
        stale = client.delete(path + "?version=1")
        assert stale.status_code == 409
        assert stale.json() == {"code": "note-changed", "detail": "The note changed. Nothing was removed."}
        assert client.delete(path + "?version=2").json() == {"removed": note["id"]}
        missing = client.delete(path + "?version=2")
        assert missing.status_code == 404
        assert missing.json() == {"detail": "Not found"}
        (store.notes_dir("led-circuit") / "notes.sqlite3").write_bytes(b"damaged")
        assert client.get(base).status_code == 200
        assert "led-circuit" in caplog.text and "DatabaseError" in caplog.text
        assert client.get(base + "/notes").status_code == 500


def test_account_permissions_names_and_audit(identity_db, tmp_path):
    from tracecad import project_notes as notes
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect, now
    from tracecad.identity.scoped_store import ScopedStore

    with connect(identity_db, write=True) as conn:
        for user in ("owner", "editor", "viewer", "outsider"):
            conn.execute(
                "INSERT INTO users (id,email,email_normalized,display_name,password_hash,site_role,status,created_at,"
                "updated_at) VALUES (%s,%s,%s,%s,'hash','member','active',%s,%s)",
                (user, f"{user}@example.com", f"{user}@example.com", user.title(), now(), now()),
            )
    store = ScopedStore(Store(tmp_path))
    with bind(Principal(identity_db, "owner", "member", "web")):
        store.save(example("led-circuit"), None)
        person = notes.add(store, "led-circuit", "person", agent=False)
    with connect(identity_db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug='led-circuit'").fetchone()["id"]
        for role in ("editor", "viewer"):
            conn.execute("INSERT INTO project_members (project_id,user_id,role,granted_by,created_at,updated_at) "
                         "VALUES (%s,%s,%s,'owner',%s,%s)", (project_id, role, role, now(), now()))
    with bind(Principal(identity_db, "editor", "member", "mcp", client="OpenCode")):
        agent = notes.add(store, "led-circuit", "agent", agent=True)
        assert agent["author"] == {"kind": "agent", "client": "OpenCode", "name": "Editor", "mine": True}
        assert notes.read(store, "led-circuit", search="opencode")["total"] == 1
        assert notes.read(store, "led-circuit", search="owner")["total"] == 1
        with pytest.raises(PermissionError):
            notes.remove(store, "led-circuit", person["id"], 1, agent=True)
        with pytest.raises(PermissionError):
            notes.edit(store, "led-circuit", person["id"], "no", 1, agent=True)
    with bind(Principal(identity_db, "editor", "member", "api", client="Token")):
        with pytest.raises(PermissionError):
            notes.remove(store, "led-circuit", person["id"], 1, agent=True)
        agent = notes.edit(store, "led-circuit", agent["id"], "changed", 1, agent=True)
        assert agent["editor"]["client"] == "Token"
    with bind(Principal(identity_db, "viewer", "member", "web")):
        assert notes.read(store, "led-circuit")["total"] == 2
        with pytest.raises(PermissionError):
            notes.add(store, "led-circuit", "no", agent=False)
        with pytest.raises(PermissionError):
            notes.remove(store, "led-circuit", agent["id"], 2, agent=False)
        with pytest.raises(PermissionError):
            notes.edit(store, "led-circuit", agent["id"], "no", 2, agent=False)
    with bind(Principal(identity_db, "outsider", "member", "web")), pytest.raises(FileNotFoundError):
        notes.read(store, "led-circuit")
    with bind(Principal(identity_db, "editor", "member", "web")):
        notes.edit(store, "led-circuit", person["id"], "yes", 1, agent=False)
        path = store.notes_dir("led-circuit") / "notes.sqlite3"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TRIGGER fail_removal AFTER DELETE ON notes "
                       "BEGIN SELECT RAISE(ABORT, 'failed notes transaction'); END")
        before = notes.summary(store, "led-circuit")
        with pytest.raises(sqlite3.IntegrityError):
            notes.remove(store, "led-circuit", agent["id"], 2, agent=False)
        assert notes.summary(store, "led-circuit") == before
        with sqlite3.connect(path) as db:
            db.execute("DROP TRIGGER fail_removal")
        notes.remove(store, "led-circuit", agent["id"], 2, agent=False)
    with connect(identity_db) as conn:
        events = conn.execute("SELECT target_id, source FROM audit_events WHERE action='project.note.remove'").fetchall()
    assert events == [{"target_id": agent["id"], "source": "web"}]
    with bind(Principal(identity_db, "editor", "member", "web")):
        assert notes.remove(store, "led-circuit", person["id"], 2, agent=False) == {"removed": person["id"]}


def test_authentication_records_agent_client(identity_db, monkeypatch):
    from starlette.requests import Request

    from tracecad.identity import auth, oauth
    from tracecad.identity.db import connect, now

    monkeypatch.setenv("TRACE_PUBLIC_URL", "https://trace.example")
    user = auth.bootstrap(identity_db, "user@example.com", "secure password", "User")
    timestamp = now()
    with connect(identity_db, write=True) as conn:
        conn.execute("INSERT INTO sessions VALUES (%s,%s,%s,%s,%s,%s,NULL)",
                     ("session", user, auth.digest("cookie"), timestamp, timestamp, timestamp + 100))
        conn.execute("INSERT INTO api_tokens VALUES (%s,%s,%s,%s,%s,%s,NULL,NULL,NULL)",
                     ("token", user, "Token Name", "prefix", auth.digest("bearer"), timestamp))
        conn.execute("INSERT INTO oauth_clients VALUES (%s,%s,%s,%s)", ("client", "App Name", "[]", timestamp))
        conn.execute("INSERT INTO oauth_grants VALUES (%s,%s,%s,%s,%s,%s,NULL)",
                     ("grant", user, "client", "https://trace.example/mcp", "", timestamp))
        conn.execute("INSERT INTO oauth_access_tokens VALUES (%s,%s,%s,%s,%s)",
                     ("access", "grant", auth.digest("oauth"), timestamp, timestamp + 100))

    def request(path, headers):
        return Request({"type": "http", "method": "GET", "path": path, "headers": headers})

    assert auth.authenticate(identity_db, request("/api/projects", [(b"cookie", b"trace_session=cookie")])).client is None
    assert auth.authenticate(identity_db, request("/api/projects", [(b"authorization", b"Bearer bearer")])).client == "Token Name"
    assert oauth.authenticate(identity_db, request("/mcp", [(b"authorization", b"Bearer oauth")])).client == "App Name"
