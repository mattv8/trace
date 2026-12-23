import base64
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.firmware.refusals import Conflict
from tracecad.firmware.service import FirmwareUnavailable, Lab, ledger_for
from tracecad.store import Store

NAME = "garage-controller"
BASE = f"/api/projects/{NAME}/firmware"
ISO = r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z$"
FLASH = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()


@pytest.fixture
def setup(tmp_path):
    design = example(NAME)
    component = next(item for item in design["components"] if item["ref"] == "U1")
    component["mcu"] = {
        "target": "esp32-mini-1-n4", "pads": {"32": "11"},
        "source": "https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf",
    }
    store = Store(tmp_path)
    revision = store.save(design, None)["revision"]
    return store, design, revision, TestClient(create_app(store, None), base_url="http://localhost")


def register(client, revision):
    response = client.post(f"{BASE}/register", json={"expected": revision, "ref": "U1", "flash_b64": FLASH})
    assert response.status_code == 200, response.text
    return response.json()["image"]


def scenario(client, revision, data=None):
    response = client.post(f"{BASE}/scenario", json={
        "expected": revision, "ref": "U1", "scenario": data or {"id": "pulses", "end_ns": 100},
    })
    assert response.status_code == 200, response.text


def revise(store, design, revision):
    return store.save({**design, "width": design["width"] + 1}, revision)["revision"]


def reuse(client, expected, source):
    return client.post(f"{BASE}/reuse", json={"expected": expected, "ref": "U1", "from_revision": source})


def test_start_and_queue_limit(setup, monkeypatch):
    store, _, revision, client = setup
    target = {"expected": revision, "ref": "U1"}
    response = client.post(f"{BASE}/start", json=target)
    assert response.status_code == 400 and response.json()["code"] == "no-firmware"
    register(client, revision)
    first = client.post(f"{BASE}/start", json=target)
    assert first.status_code == 200
    run = first.json()
    assert (run["kind"], run["status"], run["scenario"]["id"], run["scenario"]["end_ns"]) == (
        "start", "queued", "power-on", 10_000_000_000,
    )
    assert run in client.get(f"{BASE}/capabilities").json()["runs"]
    assert ledger_for(store, NAME).snapshot(revision)["scenarios"] == {}
    stale = client.post(f"{BASE}/start", json={**target, "expected": "0" * 32})
    assert stale.status_code == 409 and stale.json()["code"] == "revision-conflict"
    monkeypatch.setattr("tracecad.firmware.presence.available", lambda *_args: False)
    with pytest.raises(FirmwareUnavailable):
        Lab(store, "hosted").start(NAME, revision, "U1")
    for _ in range(7):
        assert client.post(f"{BASE}/start", json=target).status_code == 200
    full = client.post(f"{BASE}/start", json=target)
    assert full.status_code == 400 and full.json()["code"] == "queue-full"


@pytest.fixture
def historical(setup):
    store, design, old, client = setup
    image = register(client, old)
    scenario(client, old)
    run = client.post(f"{BASE}/run", json={"expected": old, "ref": "U1", "scenario_id": "pulses"}).json()
    head = revise(store, design, old)
    return store, design, old, head, client, image, run


def test_history_and_reuse_preserve_evidence(historical):
    store, _, old, head, client, image, run = historical
    lab = Lab(store, "local")
    before = lab.qualification(NAME, old)
    history = client.get(f"{BASE}/history").json()
    assert history["revision"] == head and history["older"] == [run]
    assert re.fullmatch(ISO, history["times"][run["id"]]["submitted"])
    candidate = history["reusable"]["U1"]
    assert candidate["revision"] == old and candidate["image"] == image
    assert re.fullmatch(ISO, candidate["uploaded"])
    assert candidate["scenarios"] == ["pulses"]
    old_history = client.get(f"{BASE}/history", params={"revision": old}).json()
    assert old_history["reusable"] == {} and old_history["older"] == []
    response = reuse(client, head, old)
    assert response.status_code == 200
    assert response.json() == {"revision": head, "ref": "U1", "target": "esp32-mini-1-n4", "image": image,
                               "scenarios": ["pulses"], "skipped": []}
    caps = client.get(f"{BASE}/capabilities").json()
    assert caps["assignments"]["U1"]["image"] == image
    assert "pulses" in caps["scenarios"]["U1"]
    assert caps["uploads"]["U1"]["from_revision"] == old
    assert caps["runs"] == []
    assert client.post(f"{BASE}/start", json={"expected": head, "ref": "U1"}).status_code == 200
    assert lab.qualification(NAME, old) == before


@pytest.mark.parametrize("reason", ["head", "issues", "target", "image"])
def test_history_excludes_unusable_candidates(historical, monkeypatch, reason):
    store, _, old, head, client, image, _ = historical
    ledger = ledger_for(store, NAME)
    if reason == "head":
        register(client, head)
    elif reason == "issues":
        from tracecad.firmware import service

        original = service.inventory
        monkeypatch.setattr(service, "inventory",
                            lambda design: [{**row, "issues": ["issue"]} for row in original(design)])
    elif reason == "target":
        with sqlite3.connect(ledger.path) as db:
            db.execute("UPDATE assignments SET target='other' WHERE revision=?", (old,))
    else:
        (ledger.root / "images" / image).unlink()
    assert client.get(f"{BASE}/history").json()["reusable"] == {}


def test_history_only_considers_newest_assignment(historical):
    store, design, old, head, client, _, _ = historical
    image = register(client, head)
    newest = revise(store, {**design, "width": design["width"] + 1}, head)
    assert client.get(f"{BASE}/history").json()["reusable"]["U1"]["revision"] == head
    assert newest != old
    ledger = ledger_for(store, NAME)
    with sqlite3.connect(ledger.path) as db:
        db.execute("UPDATE assignments SET target='other' WHERE revision=?", (head,))
    assert client.get(f"{BASE}/history").json()["reusable"] == {}
    assert image


def test_reuse_skips_existing_invalid_and_full(historical, monkeypatch):
    from tracecad.firmware import service

    store, _, old, head, client, _, _ = historical
    ledger = ledger_for(store, NAME)
    ledger.save_scenario(old, "U1", {"id": "bad", "end_ns": 100, "inputs": [{"gpio": 33, "at_ns": 0, "level": 1}]})
    ledger.save_scenario(old, "U1", {"id": "later", "end_ns": 100})
    scenario(client, head)
    monkeypatch.setattr(service, "MAX_SCENARIOS", 1)
    response = reuse(client, head, old)
    assert response.status_code == 200
    assert response.json()["scenarios"] == []
    assert response.json()["skipped"] == [
        {"id": "bad", "code": "invalid"}, {"id": "later", "code": "full"}, {"id": "pulses", "code": "exists"},
    ]


@pytest.mark.parametrize("reason", ["already-assigned", "nothing-to-reuse", "target-changed", "image-gone"])
def test_reuse_refusals(historical, reason):
    store, _, old, head, client, image, _ = historical
    ledger = ledger_for(store, NAME)
    source = old
    if reason == "already-assigned":
        register(client, head)
    elif reason == "nothing-to-reuse":
        source = head
    elif reason == "target-changed":
        with sqlite3.connect(ledger.path) as db:
            db.execute("UPDATE assignments SET target='other' WHERE revision=?", (old,))
    else:
        (ledger.root / "images" / image).unlink()
    response = reuse(client, head, source)
    assert response.status_code == 400 and response.json()["code"] == reason


def test_reuse_admission_failure_writes_nothing(historical, monkeypatch):
    from tracecad.identity.accounting import _FirmwareAccount

    store, _, old, head, client, _, _ = historical
    def deny(*_args):
        raise Conflict("storage-full", "firmware storage budget reached")
    monkeypatch.setattr(_FirmwareAccount, "admit_bytes", deny)
    response = reuse(client, head, old)
    assert response.status_code == 409 and response.json()["code"] == "storage-full"
    snapshot = ledger_for(store, NAME).snapshot(head)
    assert snapshot["assignments"] == snapshot["scenarios"] == {}


def test_reuse_scenario_failure_rolls_back_every_write(historical):
    store, _, old, head, client, _, _ = historical
    ledger = ledger_for(store, NAME)
    ledger.save_scenario(old, "U1", {"id": "second", "end_ns": 100})
    with sqlite3.connect(ledger.path) as db:
        db.execute("""CREATE TRIGGER fail_second BEFORE INSERT ON scenarios
                      WHEN NEW.id='second' AND NEW.revision='""" + head + """'
                      BEGIN SELECT RAISE(ABORT, 'injected failure'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        reuse(client, head, old)
    snapshot = ledger.snapshot(head)
    assert snapshot["assignments"] == snapshot["scenarios"] == {}
    assert ledger.uploads_of(head) == {}
    with sqlite3.connect(ledger.path) as db:
        db.execute("DROP TRIGGER fail_second")
    assert reuse(client, head, old).status_code == 200


def test_history_does_not_load_snapshots(historical, monkeypatch):
    from tracecad.firmware.ledger import Ledger

    _, _, _, _, client, _, _ = historical
    def fail(*_args):
        pytest.fail("history loaded a snapshot")
    monkeypatch.setattr(Ledger, "snapshot", fail)
    assert client.get(f"{BASE}/history").json()["reusable"]["U1"]["scenarios"] == ["pulses"]


def test_scenario_and_reuse_share_validation(historical, monkeypatch):
    from tracecad.firmware import service

    _, _, old, head, client, _, _ = historical
    calls = []
    original = service._validate_scenario
    def validate(data, mcu):
        calls.append(data["id"])
        return original(data, mcu)
    monkeypatch.setattr(service, "_validate_scenario", validate)
    scenario(client, head, {"id": "new", "end_ns": 100})
    assert reuse(client, head, old).status_code == 200
    assert calls == ["new", "pulses"]


def test_hosted_history_permissions(identity_db, tmp_path, monkeypatch, setup):
    from tracecad.firmware import presence
    from tracecad.identity.auth import bootstrap

    _, design, _, _ = setup
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    monkeypatch.setattr(presence, "available", lambda *_args: True)
    password = "synthetic test passphrase"
    bootstrap(identity_db, "owner@example.org", password, "Owner")
    app = create_app(Store(tmp_path / "hosted"), None, identity_db=identity_db)
    clients = {name: TestClient(app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
               for name in ("owner", "viewer", "stranger")}
    owner = clients["owner"]
    assert owner.post("/api/auth/login", json={"email": "owner@example.org", "password": password}).status_code == 200
    for role in ("viewer", "stranger"):
        email = f"{role}@example.org"
        invite = owner.post("/api/admin/invitations", json={"email": email}).json()
        assert clients[role].post("/api/auth/accept", json={
            "token": invite["token"], "password": password, "display_name": role,
        }).status_code == 200
        assert clients[role].post("/api/auth/login", json={"email": email, "password": password}).status_code == 200
    saved = owner.post("/api/snapshots", json={"design": design, "expected": None})
    assert saved.status_code == 200
    revision = saved.json()["revision"]
    assert owner.post(f"/api/projects/{NAME}/members",
                      json={"email": "viewer@example.org", "role": "viewer"}).status_code == 200
    viewer = clients["viewer"]
    assert viewer.get(f"{BASE}/history").status_code == 200
    assert viewer.post(f"{BASE}/start", json={"expected": revision, "ref": "U1"}).status_code == 403
    assert viewer.post(f"{BASE}/reuse", json={"expected": revision, "ref": "U1",
                                               "from_revision": revision}).status_code == 403
    assert clients["stranger"].get(f"{BASE}/history").status_code == 404
    operations = {
        "start": {"expected": revision, "ref": "U1"},
        "live": {"expected": revision, "ref": "U1"},
        "reuse": {"expected": revision, "ref": "U1", "from_revision": revision},
        "run": {"expected": revision, "ref": "U1", "scenario_id": "pulses"},
        "scenario": {"expected": revision, "ref": "U1", "scenario": {"id": "pulses", "end_ns": 100}},
    }
    for operation, payload in operations.items():
        assert clients["stranger"].post(f"{BASE}/{operation}", json=payload).status_code == 404
        assert viewer.post(f"{BASE}/{operation}", json=payload).status_code == 403
