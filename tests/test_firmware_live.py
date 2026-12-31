import base64
import sqlite3

import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.firmware.ledger import Reader
from tracecad.firmware.live import LiveStore
from tracecad.firmware.models import LONGEST_NS
from tracecad.firmware.qualification import digest
from tracecad.firmware.service import Lab, ledger_for
from tracecad.store import Store

NAME = "garage-controller"
BASE = f"/api/projects/{NAME}/firmware"
FLASH = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()


@pytest.fixture
def setup(tmp_path):
    design = example(NAME)
    store = Store(tmp_path)
    revision = store.save(design, None)["revision"]
    client = TestClient(create_app(store, None), base_url="http://localhost")
    return store, design, revision, client


def register(client, revision):
    response = client.post(f"{BASE}/register", json={"expected": revision, "ref": "U1", "flash_b64": FLASH})
    assert response.status_code == 200


def live(client, revision):
    return client.post(f"{BASE}/live", json={"expected": revision, "ref": "U1"})


def stop(client, run_id):
    return client.post(f"{BASE}/stop", json={"run_id": run_id})


def stop_by(ledger, run_id):
    return Reader(ledger.root).followed(run_id)["work"]["stop_by"]


def test_live_checks_and_lifecycle(setup):
    store, _, revision, client = setup
    missing = live(client, revision)
    assert missing.status_code == 400 and missing.json()["code"] == "no-firmware"
    register(client, revision)
    stale = live(client, "0" * 32)
    assert stale.status_code == 409 and stale.json()["code"] == "revision-conflict"
    lab = Lab(store, "local")
    before = lab.qualification(NAME)
    response = live(client, revision)
    assert response.status_code == 200
    run = response.json()
    assert (run["kind"], run["status"], run["scenario"]["id"], run["scenario"]["end_ns"]) == (
        "live", "queued", "live", LONGEST_NS,
    )
    assert run["scenario"]["pulls"] == {"0": 1}
    ledger = ledger_for(store, NAME)
    state = LiveStore.existing(ledger.root)
    assert state.session(run["id"])["ended"] is None
    duplicate = live(client, revision)
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "already-on"
    start = client.post(f"{BASE}/start", json={"expected": revision, "ref": "U1"})
    assert start.status_code == 200
    assert ledger.claim("local")["id"] == run["id"]
    duplicate = live(client, revision)
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "already-on"
    assert stop(client, run["id"]).json() == {"stopping": True}
    assert stop_by(ledger, run["id"])
    ledger.finish(run["id"], "unknown", [], "")
    assert live(client, revision).status_code == 200
    assert lab.qualification(NAME) == before


def test_stop_queued_finished_other_missing_and_old_revision(setup):
    store, design, revision, client = setup
    register(client, revision)
    run = live(client, revision).json()
    ledger = ledger_for(store, NAME)
    assert stop(client, run["id"]).json() == {"stopping": False}
    assert ledger.get(run["id"])["status"] == "unknown"
    assert ledger.get(run["id"])["checks"] == [{"kind": "session", "status": "unknown", "detail": "stopped"}]
    assert stop_by(ledger, run["id"])
    assert ledger.claim("local") is None
    finished = live(client, revision).json()
    assert ledger.claim("local")["id"] == finished["id"]
    ledger.finish(finished["id"], "unknown", [], "")
    assert stop(client, finished["id"]).json() == {"stopping": False}
    start = client.post(f"{BASE}/start", json={"expected": revision, "ref": "U1"}).json()
    assert stop(client, start["id"]).json() == {"stopping": False}
    assert ledger.get(start["id"])["status"] == "unknown"
    assert stop(client, "0" * 32).status_code == 404
    old = live(client, revision).json()
    store.save({**design, "width": design["width"] + 1}, revision)
    assert stop(client, old["id"]).json() == {"stopping": False}
    assert stop_by(ledger, old["id"])


def test_ledger_active_returns_oldest_queued_and_running(setup):
    store, _, revision, client = setup
    register(client, revision)
    ledger = ledger_for(store, NAME)
    design = store.inspect(NAME)["design"]
    scenario = {"id": "test", "end_ns": 100}
    first = ledger.enqueue_session(revision, digest(design), "U1", scenario, "live", "local")
    start = ledger.enqueue_session(revision, digest(design), "U1", scenario, "start", "local")
    ledger.save_scenario(revision, "U1", scenario)
    ledger.enqueue(revision, digest(design), "U1", "test", "qualification", "local")
    second = ledger.enqueue_session(revision, digest(design), "U1", scenario, "live", "local")
    assert ledger.claim("local")["id"] == first["id"]
    assert [row["id"] for row in ledger.active("live")] == [first["id"], second["id"]]
    assert [row["id"] for row in ledger.active("start")] == [start["id"]]
    ledger.finish(first["id"], "unknown", [], "")
    assert [row["id"] for row in ledger.active("live")] == [second["id"]]


def test_live_without_traced_button(tmp_path):
    design = example(NAME)
    component = next(item for item in design["components"] if item["ref"] == "U1")
    component["mcu"] = {
        "target": "esp32-mini-1-n4", "pads": {"32": "11"},
        "source": "https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf",
    }
    store = Store(tmp_path)
    revision = store.save(design, None)["revision"]
    client = TestClient(create_app(store, None), base_url="http://localhost")
    register(client, revision)
    response = live(client, revision)
    assert response.status_code == 200
    assert response.json()["scenario"]["pulls"] == {}


def test_analog_injection_refused_for_experiment(setup):
    store, _, revision, client = setup
    register(client, revision)
    target = {"expected": revision, "ref": "U1"}
    response = client.post(f"{BASE}/scenario", json={**target, "scenario": {"id": "test", "end_ns": 100}})
    assert response.status_code == 200
    response = client.post(f"{BASE}/run", json={**target, "scenario_id": "test", "kind": "experiment"})
    assert response.status_code == 200
    run_id = response.json()["id"]
    ledger = ledger_for(store, NAME)
    assert ledger.claim("local")["id"] == run_id
    response = client.post(f"{BASE}/inject", json={"expected": revision, "run_id": run_id, "gpio": 32, "mv": 1000})
    assert response.status_code == 409 and response.json()["code"] == "not-injectable"
    assert ledger.commands(run_id) == []


def test_live_store_failure_does_not_publish_run(setup, monkeypatch):
    store, _, revision, client = setup
    register(client, revision)
    def fail(*_args):
        raise RuntimeError("session store unavailable")
    monkeypatch.setattr(LiveStore, "create", fail)
    assert live(client, revision).status_code == 409
    assert ledger_for(store, NAME).active("live") == []


def test_refused_live_does_not_prune_existing_sessions(setup):
    store, design, revision, client = setup
    register(client, revision)
    ledger = ledger_for(store, NAME)
    state = LiveStore(ledger.root)
    old = [f"{number:032x}" for number in range(20)]
    for run_id in old:
        state.create(run_id)
        state.end(run_id, "stopped")
    scenario = {"id": "pending", "end_ns": 100}
    for _ in range(8):
        ledger.enqueue_session(revision, digest(design), "U1", scenario, "start", "local")
    for _ in range(3):
        response = live(client, revision)
        assert response.status_code == 400 and response.json()["code"] == "queue-full"
    assert all(state.session(run_id)["ended"] for run_id in old)
    claimed = ledger.claim("local")
    ledger.finish(claimed["id"], "unknown", [], "")
    accepted = live(client, revision)
    assert accepted.status_code == 200
    assert state.session(old[0]) is None
    assert sum(state.session(run_id) is not None for run_id in old) == 19
    assert state.session(accepted.json()["id"]) is not None
    with sqlite3.connect(state.path) as db:
        assert db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 20


def test_prune_failure_does_not_refuse_admitted_run(setup, monkeypatch, caplog):
    store, _, revision, client = setup
    register(client, revision)

    def fail(*_args):
        raise sqlite3.OperationalError("private detail")

    monkeypatch.setattr(LiveStore, "prune", fail)
    response = live(client, revision)
    assert response.status_code == 200
    assert response.json()["status"] == "queued"
    assert ledger_for(store, NAME).get(response.json()["id"])["status"] == "queued"
    assert len(caplog.records) == 1
    assert "OperationalError" in caplog.text and "private detail" not in caplog.text


def test_discard_failure_does_not_hide_queue_refusal(setup, monkeypatch):
    store, design, revision, client = setup
    register(client, revision)
    ledger = ledger_for(store, NAME)
    for _ in range(8):
        ledger.enqueue_session(revision, digest(design), "U1", {"id": "pending", "end_ns": 100}, "start", "local")

    calls = []

    def fail(*_args):
        calls.append(True)
        raise sqlite3.OperationalError("private detail")

    monkeypatch.setattr(LiveStore, "discard", fail, raising=False)
    response = live(client, revision)
    assert response.status_code == 400 and response.json()["code"] == "queue-full"
    assert calls == [True]


def test_hosted_live_permissions(identity_db, tmp_path, monkeypatch):
    from tracecad.firmware import presence
    from tracecad.identity.auth import bootstrap

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    monkeypatch.setattr(presence, "available", lambda *_args: True)
    password = "synthetic test passphrase"
    bootstrap(identity_db, "owner@example.org", password, "Owner")
    store = Store(tmp_path)
    app = create_app(store, None, identity_db=identity_db)
    clients = {role: TestClient(app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
               for role in ("owner", "viewer", "editor", "stranger")}
    owner = clients["owner"]
    assert owner.post("/api/auth/login", json={"email": "owner@example.org", "password": password}).status_code == 200
    for role in ("viewer", "editor", "stranger"):
        email = f"{role}@example.org"
        invite = owner.post("/api/admin/invitations", json={"email": email}).json()
        assert clients[role].post("/api/auth/accept", json={
            "token": invite["token"], "password": password, "display_name": role,
        }).status_code == 200
        assert clients[role].post("/api/auth/login", json={"email": email, "password": password}).status_code == 200
    design = example(NAME)
    component = next(item for item in design["components"] if item["ref"] == "U1")
    component["mcu"] = {
        "target": "esp32-mini-1-n4", "pads": {"32": "11"},
        "source": "https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf",
    }
    response = owner.post("/api/snapshots", json={"design": design, "expected": None})
    assert response.status_code == 200
    revision = response.json()["revision"]
    for role in ("viewer", "editor"):
        assert owner.post(f"/api/projects/{NAME}/members",
                          json={"email": f"{role}@example.org", "role": role}).status_code == 200
    register(owner, revision)
    from tracecad.identity.db import connect

    def fail_create(*_args):
        raise RuntimeError("session store unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(LiveStore, "create", fail_create)
        assert live(owner, revision).status_code == 409
    assert ledger_for(store, NAME).active("live") == []
    with connect(identity_db) as conn:
        row = conn.execute("SELECT status FROM job_usage WHERE job_kind='firmware:live'").fetchone()
    assert row["status"] == "failed"
    run = live(owner, revision).json()
    assert live(clients["viewer"], revision).status_code == 403
    assert stop(clients["viewer"], run["id"]).status_code == 403
    assert live(clients["stranger"], revision).status_code == 404
    assert stop(clients["stranger"], run["id"]).status_code == 404
    ledger = ledger_for(store, NAME)
    state = LiveStore.existing(ledger.root)
    ledger.claim("hosted")
    state.begin(run["id"])
    for value in ({"level": 1}, {"mv": 1000}):
        payload = {"expected": revision, "run_id": run["id"], "gpio": 32, **value}
        for role, status in (("viewer", 403), ("stranger", 404), ("editor", 200), ("owner", 200)):
            response = clients[role].post(f"{BASE}/inject", json=payload)
            assert response.status_code == status, response.text
            if status == 200:
                assert response.json() == {"queued": True}
                assert ledger.commands(run["id"]) == [{"gpio": 32, **value}]
                ledger.acknowledge(run["id"], 32, **value)
    before = state.session(run["id"])["last_poll"]
    view_path = f"{BASE}/runs/{run['id']}/live"
    viewer = clients["viewer"].get(view_path)
    assert viewer.status_code == 200
    assert viewer.json()["serial"] is None and viewer.json()["serial_allowed"] is False
    assert viewer.json()["injectable"] == []
    assert viewer.json()["injectable_analog"] == []
    assert state.session(run["id"])["last_poll"] == before
    assert owner.get(view_path).status_code == 200
    assert state.session(run["id"])["last_poll"] > before
    assert clients["stranger"].get(view_path).status_code == 404
    response = stop(clients["editor"], run["id"])
    assert response.status_code == 200 and response.json() == {"stopping": True}
    ledger.finish(run["id"], "unknown", [], "")
    queued = live(owner, revision).json()
    target = {"expected": revision, "ref": "U1"}
    for _ in range(3):
        assert owner.post(f"{BASE}/start", json=target).status_code == 200
    assert owner.post(f"{BASE}/start", json=target).status_code == 409
    assert stop(owner, queued["id"]).json() == {"stopping": False}
    assert owner.post(f"{BASE}/start", json=target).status_code == 200
