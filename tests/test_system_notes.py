import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from tracecad import project_notes, system_notes
from tracecad.api import create_app
from tracecad.cli import example
from tracecad.firmware.refusals import Conflict, Refusal
from tracecad.identity.scoped_store import ScopedStore
from tracecad.store import Store
from tracecad.system_notes_guide import (
    ADD_PARTS_PROMPT,
    FOR_AGENTS,
    SETUP_PROMPT,
    TOPICS,
)


def test_read_fetches_only_the_current_text(tmp_path, monkeypatch):
    store = Store(tmp_path)
    system_notes.save(store, "first", 0, agent=False)
    system_notes.save(store, "second", 1, agent=False)
    statements = []
    original = system_notes._read

    @contextmanager
    def traced(directory):
        with original(directory) as db:
            db.set_trace_callback(statements.append)
            yield db

    monkeypatch.setattr(system_notes, "_read", traced)
    assert system_notes.read(store)["text"] == "second"
    selects = [sql.lower() for sql in statements if sql.lower().startswith("select")]
    assert selects
    assert all("*" not in sql and ("text" not in sql or "where version" in sql) for sql in selects)


def test_system_notes_lifecycle(tmp_path):
    store = Store(tmp_path)
    project = store.save(example("led-circuit"), None)
    project_notes.add(store, "led-circuit", "project note", agent=False)
    before_project_notes = project_notes.read(store, "led-circuit")
    assert system_notes.read(store)["version"] == 0
    first = system_notes.save(store, "  Diodes: 1N4148  ", 0, agent=False)
    assert first["text"] == "Diodes: 1N4148"
    second = system_notes.edit(store, [{"find": "1N4148", "replace": "1N5819"}], 1, agent=True)
    assert second["version"] == 2
    assert system_notes.read_version(store, 1)["text"] == "Diodes: 1N4148"
    with pytest.raises(Conflict):
        system_notes.save(store, "stale", 1, agent=False)
    assert [row["writer"]["kind"] for row in second["versions"]] == ["agent", "person"]
    assert [row["version"] for row in second["versions"]] == [2, 1]
    restored = system_notes.save(store, system_notes.read_version(store, 1)["text"], 2, agent=False)
    assert restored["version"] == 3 and restored["text"] == first["text"]
    cleared = system_notes.save(store, "", 3, agent=False)
    assert cleared["version"] == 4 and len(cleared["versions"]) == 4
    assert "next_step" in system_notes.for_agents(store)
    current = store.inspect("led-circuit")
    assert current["revision"] == project["revision"] and current["history"] == project["history"]
    assert project_notes.read(store, "led-circuit") == before_project_notes


def test_scoped_store_requires_principal(tmp_path):
    store = ScopedStore(Store(tmp_path))
    with pytest.raises(PermissionError):
        system_notes.read(store)
    with pytest.raises(PermissionError):
        system_notes.save(store, "diodes", 0, agent=False)


def test_concurrent_saves_and_history(tmp_path):
    store = Store(tmp_path)
    directory = store.system_notes_dir()
    directory.mkdir(parents=True)
    with sqlite3.connect(directory / "notes.sqlite3"):
        assert system_notes.read(store)["version"] == 0

    def save(index):
        try:
            return system_notes.save(store, str(index), 0, agent=True)["version"]
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(save, range(8))).count(1) == 1
    for version in range(1, 52):
        system_notes.save(store, f"version {version}", version, agent=False)
    state = system_notes.read(store)
    assert state["version"] == 52
    assert len(state["versions"]) == 50
    with pytest.raises(FileNotFoundError):
        system_notes.read_version(store, 2)
    assert system_notes.save(store, state["text"], 52, agent=False) == state


def test_edits_are_atomic(tmp_path):
    store = Store(tmp_path)
    original = system_notes.save(store, "diode, diode, resistor", 0, agent=False)
    for edits, number, count in [
        ([{"find": "resistor", "replace": "capacitor"}, {"find": "missing", "replace": ""}], 2, 0),
        ([{"find": "diode", "replace": ""}], 1, 2),
        ([{"find": "", "replace": ""}], 1, 0),
    ]:
        with pytest.raises(Refusal) as refused:
            system_notes.edit(store, edits, 1, agent=True)
        assert refused.value.code == "system-notes-edit"
        reason = ("is not in the notes." if count == 0 else
                  "is in the notes more than once. Include more of the text around it.")
        assert str(refused.value) == f"Nothing was saved. The text to find in edit {number} {reason}"
        assert system_notes.read(store) == original
    with pytest.raises(ValueError, match="each edit needs find and replace"):
        system_notes.edit(store, [{"find": "resistor"}], 1, agent=True)
    assert system_notes.read(store) == original
    changed = system_notes.edit(store, [
        {"find": "resistor", "replace": "capacitor"},
        {"find": "capacitor", "replace": "inductor"},
    ], 1, agent=True)
    assert changed["text"] == "diode, diode, inductor"


def test_http_validation_and_versions(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store, None), base_url="http://localhost") as client:
        assert client.get("/api/system-notes").json()["guide"]["topics"]
        text = "😀" * 32_000
        response = client.post("/api/system-notes", json={"text": text, "version": 0})
        assert response.status_code == 200
        assert response.json()["text"] == text
        conflict = client.post("/api/system-notes", json={"text": "x", "version": 0})
        assert conflict.status_code == 409
        assert conflict.json() == {"code": "system-notes-changed",
                                   "detail": "The system notes changed since you read them. Nothing was saved. Read them again first."}
        too_long = client.post("/api/system-notes", json={"text": text + "😀", "version": 1})
        assert too_long.status_code == 400
        assert too_long.json()["code"] == "system-notes-too-long"
        for payload in ({"text": "\x00", "version": 1},
                        {"text": "x", "version": True}, {"text": "x", "version": 1, "extra": 1}):
            assert client.post("/api/system-notes", json=payload).status_code == 400
        assert client.post("/api/system-notes", content=b'{"text":"\\ud800","version":1}').status_code == 400
        assert client.post("/api/system-notes", content=b"x" * 390_001).status_code == 413
        for version in ("0", "abc", "9" * 19):
            assert client.get(f"/api/system-notes/versions/{version}").status_code == 404
        assert client.get("/api/system-notes/versions/1").json()["text"] == text
        assert client.get("/api/system-notes").json()["version"] == 1


def test_guide_asks_for_no_amounts():
    assert "Don't count anything" in SETUP_PROMPT
    assert "Don't count anything" in ADD_PARTS_PROMPT
    assert "No counts needed" in TOPICS[0]["hint"]
    assert "never how many" in FOR_AGENTS["writing"]
    assert "don't ask for amounts" in FOR_AGENTS["writing"]


def test_shared_token(tmp_path):
    with TestClient(create_app(Store(tmp_path), "shared"), base_url="http://localhost") as client:
        assert client.get("/api/system-notes").status_code == 401
        assert client.get("/api/system-notes", headers={"Authorization": "Bearer shared"}).status_code == 200
        assert client.get("/api/system-notes", headers={"Authorization": "Bearer shared",
                                                       "X-Trace-Account": "other"}).status_code == 200
        headers = {"Authorization": "Bearer shared", "X-Trace-Account": "other"}
        assert client.post("/api/system-notes", headers=headers, json={"text": "diodes", "version": 0}).status_code == 200
        assert client.get("/api/system-notes/versions/1", headers=headers).status_code == 200


def test_edit_limits_and_overlapping_matches(tmp_path, monkeypatch):
    store = Store(tmp_path)
    initial = system_notes.save(store, "AAA", 0, agent=False)
    with pytest.raises(Refusal, match="more than once") as overlap:
        system_notes.edit(store, [{"find": "AA", "replace": "x"}], 1, agent=True)
    assert overlap.value.code == "system-notes-edit"
    with monkeypatch.context() as patch:
        patch.setattr(system_notes, "_write", lambda *args: pytest.fail("transaction should not start"))
        with pytest.raises(Refusal, match="at most 100 edits") as too_many:
            system_notes.edit(store, [{"find": "A", "replace": "B"}] * 101, 1, agent=True)
        assert too_many.value.code == "system-notes-edit"
        assert str(too_many.value) == "Nothing was saved. Send at most 100 edits at a time."
    with pytest.raises(Refusal, match="32,000") as too_long:
        system_notes.edit(store, [{"find": "AAA", "replace": "x" * 32001},
                                  {"find": "x", "replace": ""}], 1, agent=True)
    assert too_long.value.code == "system-notes-too-long"
    assert str(too_long.value) == "System notes can have at most 32,000 characters."
    assert system_notes.read(store) == initial


def test_summary_offers_only_while_empty_and_survives_damage(tmp_path, caplog):
    from tracecad.system_notes_guide import OFFER

    store = Store(tmp_path)
    assert system_notes.summary(store) == {"version": 0, "next_step": OFFER}
    system_notes.save(store, "diodes", 0, agent=False)
    assert system_notes.summary(store) == {"version": 1}
    (store.system_notes_dir() / "notes.sqlite3").write_bytes(b"damaged")
    assert system_notes.summary(store) == {"version": 0}
    assert "DatabaseError" in caplog.text


def test_failed_first_write_leaves_no_notes(tmp_path, monkeypatch):
    store = Store(tmp_path)
    with monkeypatch.context() as patch:
        def fail():
            raise RuntimeError("interrupted")
        patch.setattr(system_notes, "_timestamp", fail)
        with pytest.raises(RuntimeError, match="interrupted"):
            system_notes.save(store, "first", 0, agent=False)
    assert system_notes.read(store)["version"] == 0
    assert system_notes.save(store, "first", 0, agent=False)["version"] == 1
