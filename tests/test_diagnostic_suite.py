import json
import sqlite3
import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from tracecad.sim import diagnostic_suite as suites
from tracecad.store import SOURCE_FILES, RevisionConflict, Store


def make_revision(store, design, expected=None):
    def populate(path):
        (path / "design.json").write_text(json.dumps(design))
        for filename in SOURCE_FILES[1:]:
            (path / filename).write_text(filename)
        return []

    return store._publish("demo", expected, populate)["revision"]


def design():
    return {"name": "demo", "components": [{"ref": "R1", "value": "1k", "pins": {"1": "OUT", "2": "GND"}}],
            "simulation_spec": {"version": 1, "ground": "GND",
                                "bindings": {"R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}},
                                "testbenches": [{"id": "release", "analysis": "op"}],
                                "requirements": {"release-req": "release"}}}


def bench(name):
    return {"id": name, "analysis": "op", "probes": [{"id": "out", "kind": "voltage", "net": "OUT"}]}


def test_timeline_copy_restore_and_tamper(tmp_path):
    store = Store(tmp_path)
    first = make_revision(store, design())
    second_design = design()
    second_design["simulation_spec"]["testbenches"].append(bench("collision"))
    second = make_revision(store, second_design, first)
    root = store.diagnostic_suites_dir("demo")
    assert suites.current(store, "demo", first)["digest"] is None
    assert suites.history(store, "demo", first) == []
    assert not root.exists()
    source_dir = store.source("demo", first)
    design_bytes = (source_dir / "design.json").read_bytes()
    head_bytes = (root.parent / "head.json").read_bytes()
    saved = suites.apply(store, "demo", first, {"testbenches": [bench("keep"), bench("collision")]})
    with pytest.raises(RevisionConflict):
        suites.apply(store, "demo", first, {})
    updated = suites.apply(store, "demo", first, {"testbenches": [bench("keep")]}, saved["digest"])
    restored = suites.restore(store, "demo", first, saved["digest"], updated["digest"])
    assert [row["digest"] for row in suites.history(store, "demo", first)] == [
        restored["digest"], updated["digest"], saved["digest"]]
    assert restored["spec"] == saved["spec"]
    copied = suites.copy_from(store, "demo", second, first)
    assert copied["copied"] == ["keep"]
    assert [item["id"] for item in copied["skipped"]] == ["collision"]
    assert suites.current(store, "demo", first)["digest"] == restored["digest"]
    assert (source_dir / "design.json").read_bytes() == design_bytes
    assert (root.parent / "head.json").read_bytes() == head_bytes
    path = root / "snapshots" / f'{saved["digest"]}.json'
    path.chmod(0o644)
    path.write_text("changed")
    with pytest.raises(ValueError, match="snapshot has changed"):
        suites.get_snapshot(store, "demo", saved["digest"])


def test_release_collisions_and_unknown_net(tmp_path):
    store = Store(tmp_path)
    revision = make_revision(store, design())
    with pytest.raises(ValueError, match="collides"):
        suites.apply(store, "demo", revision, {"testbenches": [bench("release")]})
    with pytest.raises(ValueError, match="collides"):
        suites.apply(store, "demo", revision, {"requirements": {"release-req": "x"}})
    invalid = bench("bad")
    invalid["probes"][0]["net"] = "MISSING"
    with pytest.raises(ValueError, match="unknown bench net"):
        suites.apply(store, "demo", revision, {"testbenches": [invalid]})


def test_diagnostic_case_budget_and_exploratory_corners(tmp_path):
    store = Store(tmp_path)
    revision = make_revision(store, design())
    with pytest.raises(ValueError, match="budget"):
        suites.apply(store, "demo", revision, {"testbenches": [bench(f"b{i}") for i in range(33)]})
    exploratory = bench("exploratory")
    exploratory["corners"] = [
        {"id": "override", "parameters": {"R1": {"value": 2000.0}}},
        {"id": "variation", "variations": {"R1": {"tolerance_pct": 5.0}}},
    ]
    assert suites.apply(store, "demo", revision, {"testbenches": [exploratory]})["digest"]


def test_scoped_store_authorizes_and_audits(monkeypatch, tmp_path):
    from tracecad.identity import policy, scoped_store

    raw = Store(tmp_path)
    revision = make_revision(raw, design())
    scoped = scoped_store.ScopedStore(raw)
    calls = []
    principal = SimpleNamespace(db="db", user_id="user", source="web")

    class Connection:
        def execute(self, query, args):
            calls.append((query, args))

    @contextmanager
    def connect(db, *, write):
        assert (db, write) == ("db", True)
        yield Connection()

    monkeypatch.setattr(scoped_store, "require", lambda: principal)
    monkeypatch.setattr(scoped_store, "connect", connect)
    monkeypatch.setattr(policy, "authorize", lambda name, role: calls.append((name, role)))
    monkeypatch.setattr(scoped_store, "project_access",
                        lambda conn, name, user, role, lock: (calls.append((name, role, lock)) or ("project", None)))
    assert suites.current(scoped, "demo", revision)["digest"] is None
    suites.apply(scoped, "demo", revision, {})
    assert ("demo", "read") in calls
    assert ("demo", "write", True) in calls
    audit_call = calls[-1]
    assert "project.diagnostic_suite.save" in audit_call[0]
    assert audit_call[1][3] == revision
    assert not scoped._pending_diagnostic(raw.diagnostic_suites_dir("demo"))
    with sqlite3.connect(raw.diagnostic_suites_dir("demo") / "index.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM audit_receipts").fetchone()[0] == 0
    calls.clear()
    scoped.diagnostic_suites_dir("demo")
    scoped.diagnostic_suites_dir("demo")
    assert calls == [("demo", "read"), ("demo", "read")]
    monkeypatch.setattr(policy, "authorize", lambda *_: (_ for _ in ()).throw(PermissionError("denied")))
    with pytest.raises(PermissionError):
        suites.current(scoped, "demo", revision)
    monkeypatch.setattr(scoped_store, "project_access",
                        lambda *args, **kwargs: (_ for _ in ()).throw(PermissionError("denied")))
    with pytest.raises(PermissionError):
        suites.apply(scoped, "demo", revision, {})


def test_reading_existing_index_creates_no_sidecars(tmp_path):
    store = Store(tmp_path)
    revision = make_revision(store, design())
    saved = suites.apply(store, "demo", revision, {"testbenches": [bench("one")]})
    root = store.diagnostic_suites_dir("demo")
    before = set(root.rglob("*"))
    assert not any(path.name.endswith(("-wal", "-shm", "-journal")) for path in before)
    suites.current(store, "demo", revision)
    suites.history(store, "demo", revision)
    suites.get_snapshot(store, "demo", saved["digest"])
    assert set(root.rglob("*")) == before


def test_initial_index_is_published_with_complete_schema(tmp_path, monkeypatch):
    store = Store(tmp_path)
    revision = make_revision(store, design())
    replace = suites.os.replace
    ready, release = threading.Event(), threading.Event()
    errors = []

    def inspect_before_publish(source, destination):
        if str(destination).endswith("index.sqlite3"):
            with sqlite3.connect(source) as db:
                assert db.execute("SELECT * FROM heads").fetchall() == []
            ready.set()
            assert release.wait(5)
        replace(source, destination)

    def write():
        try:
            suites.apply(store, "demo", revision, {})
        except Exception as error:  # noqa: BLE001 - report failures from the writer thread
            errors.append(error)

    monkeypatch.setattr(suites.os, "replace", inspect_before_publish)
    thread = threading.Thread(target=write)
    thread.start()
    try:
        assert ready.wait(5)
        assert suites.current(store, "demo", revision)["digest"] is None
        assert suites.history(store, "demo", revision) == []
    finally:
        release.set()
        thread.join(10)
    assert not thread.is_alive() and not errors


def test_reading_legacy_wal_index_without_sidecars(tmp_path):
    store = Store(tmp_path)
    revision = make_revision(store, design())
    saved = suites.apply(store, "demo", revision, {})
    root = store.diagnostic_suites_dir("demo")
    with sqlite3.connect(root / "index.sqlite3") as db:
        db.execute("PRAGMA journal_mode=WAL")
    before = set(root.rglob("*"))
    assert not any(path.name.endswith(("-wal", "-shm")) for path in before)
    assert suites.current(store, "demo", revision)["digest"] == saved["digest"]
    assert suites.history(store, "demo", revision)
    suites.get_snapshot(store, "demo", saved["digest"])
    assert set(root.rglob("*")) == before


def test_incompatible_firmware_and_digital_setup_are_rejected(tmp_path):
    store = Store(tmp_path)
    firmware_design = design()
    firmware_design["simulation_spec"]["firmware"] = {
        "target": "example", "image_sha256": "a" * 64, "pins": {"P1": "OUT"},
        "voltage_v": 3.3, "events": [{"pin": "P1", "time_s": 0.0, "level": 0}],
    }
    first = make_revision(store, firmware_design)
    with pytest.raises(ValueError, match="firmware replay requires"):
        suites.apply(store, "demo", first, {"testbenches": [bench("bad")]})
    digital_design = design()
    digital_design["simulation_spec"]["bindings"]["R1"]["model"] = "digital"
    second = make_revision(store, digital_design, first)
    with pytest.raises(ValueError, match="DIGITAL_BINDING"):
        suites.apply(store, "demo", second, {"testbenches": [bench("bad")]})


def test_history_checks_blob_and_index_links(tmp_path):
    store = Store(tmp_path)
    revision = make_revision(store, design())
    first = suites.apply(store, "demo", revision, {"testbenches": [bench("one")]})
    second = suites.apply(store, "demo", revision, {}, first["digest"])
    root = store.diagnostic_suites_dir("demo")
    with sqlite3.connect(root / "index.sqlite3") as db:
        db.execute("UPDATE snapshots SET parent_digest=? WHERE digest=?", (second["digest"], first["digest"]))
    with pytest.raises(ValueError, match="history.*cycle"):
        suites.history(store, "demo", revision)
    with sqlite3.connect(root / "index.sqlite3") as db:
        db.execute("UPDATE snapshots SET parent_digest=NULL WHERE digest=?", (first["digest"],))
    path = root / "snapshots" / f'{first["digest"]}.json'
    path.chmod(0o644)
    path.write_text("tampered")
    with pytest.raises(ValueError, match="snapshot has changed"):
        suites.history(store, "demo", revision)


def test_fault_applicability_and_copy_forward(tmp_path):
    from test_device_photomos import _relay

    store = Store(tmp_path)
    source_design = _relay({"id": "drive", "net": "DRIVE", "kind": "dc", "value": 3.3})
    source_design["name"] = "demo"
    first = make_revision(store, source_design)
    target_design = json.loads(json.dumps(source_design))
    target_design["components"][0] = {"ref": "K1", "value": "1k", "pins": {"1": "LED", "2": "GND"}}
    target_design["simulation_spec"]["bindings"]["K1"] = {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}
    second = make_revision(store, target_design, first)
    fault = {"id": "fault", "analysis": "op", "corners": [{"id": "failed", "faults": {"K1": "led_open"}}]}
    suites.apply(store, "demo", first, {"testbenches": [fault]})
    with pytest.raises(ValueError, match="FAULT"):
        suites.apply(store, "demo", second, {"testbenches": [fault]})
    result = suites.copy_from(store, "demo", second, first)
    assert result["copied"] == []
    assert result["skipped"][0]["id"] == "fault"
    assert "FAULT" in result["skipped"][0]["reason"]


def test_scoped_commit_failure_after_save_is_reported_as_success(monkeypatch, tmp_path, caplog):
    import psycopg

    from tracecad.identity import policy, scoped_store

    raw = Store(tmp_path)
    revision = make_revision(raw, design())
    principal = SimpleNamespace(db="db", user_id="user", source="web")
    events = {}
    failing = [True]
    transactions = []
    locks = []

    class Connection:
        def __init__(self):
            self.pending = {}

        def execute(self, query, args):
            assert "ON CONFLICT (id) DO NOTHING" in query
            self.pending[args[0]] = args

    @contextmanager
    def connect(*args, **kwargs):
        transactions.append(kwargs.get("write"))
        conn = Connection()
        yield conn
        if failing[0]:
            raise psycopg.OperationalError("commit failed")
        events.update(conn.pending)

    monkeypatch.setattr(scoped_store, "require", lambda: principal)
    monkeypatch.setattr(scoped_store, "connect", connect)
    def access(*args, **kwargs):
        locks.append(kwargs["lock"])
        return "project", None

    monkeypatch.setattr(scoped_store, "project_access", access)
    monkeypatch.setattr(policy, "authorize", lambda *args: None)
    scoped = scoped_store.ScopedStore(raw)
    saved = suites.apply(scoped, "demo", revision, {})
    assert suites.current(raw, "demo", revision)["digest"] == saved["digest"]
    assert "Diagnostic suite identity transaction" in caplog.text
    assert "user" in caplog.text and revision in caplog.text
    assert not events
    assert len(scoped._pending_diagnostic(raw.diagnostic_suites_dir("demo"))) == 1
    failing[0] = False
    assert suites.current(scoped, "demo", revision)["digest"] == saved["digest"]
    assert len(events) == 1
    assert next(iter(events.values()))[1:4] == ("user", "project", revision)
    assert not scoped._pending_diagnostic(raw.diagnostic_suites_dir("demo"))
    with sqlite3.connect(raw.diagnostic_suites_dir("demo") / "index.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM audit_receipts").fetchone()[0] == 0
    transactions.clear()
    locks.clear()
    scoped.diagnostic_suites_dir("demo")
    scoped.diagnostic_suites_dir("demo")
    assert len(events) == 1
    assert transactions == [] and locks == []

    make_pending = suites._pending_receipt

    def interrupted(root, receipt, selected):
        make_pending(root, receipt, selected)
        raise RuntimeError("interrupted before SQLite commit")

    monkeypatch.setattr(suites, "_pending_receipt", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        suites.apply(scoped, "demo", revision, {}, saved["digest"])
    assert len(scoped._pending_diagnostic(raw.diagnostic_suites_dir("demo"))) == 1
    scoped.diagnostic_suites_dir("demo")
    assert len(events) == 1
    assert not scoped._pending_diagnostic(raw.diagnostic_suites_dir("demo"))
