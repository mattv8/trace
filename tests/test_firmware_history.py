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


def test_cross_project_reuse_links_image_and_copies_scenarios(setup):
    import shutil

    store, design, source_revision, client = setup
    image = register(client, source_revision)
    for number in range(5):
        scenario(client, source_revision, {"id": f"scenario-{number}", "end_ns": 100})
    ledger = ledger_for(store, NAME)
    saved = ledger.snapshot(source_revision)["scenarios"]["U1"]["scenario-0"]["scenario"]
    ledger.save_scenario(source_revision, "U1", saved, title="Source")
    run = client.post(f"{BASE}/run", json={
        "expected": source_revision, "ref": "U1", "scenario_id": "scenario-0",
    })
    assert run.status_code == 200
    source_snapshot = ledger_for(store, NAME).snapshot(source_revision)
    destination = store.save({**design, "name": "firmware-destination"}, None)["revision"]
    response = client.post("/api/projects/firmware-destination/firmware/reuse", json={
        "expected": destination, "ref": "U1", "from_revision": source_revision,
        "from_project": NAME, "image": image,
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["image"] == image
    assert result["copied"] == [f"scenario-{number}" for number in range(5)]
    assert ledger_for(store, "firmware-destination").scenario_notes(destination)["U1"]["scenario-0"] == {
        "title": "Source",
    }
    assert result["additional_bytes"]["image_bytes"] == 0
    assert (ledger_for(store, NAME).root / "images" / image).stat().st_ino == (
        ledger_for(store, "firmware-destination").root / "images" / image
    ).stat().st_ino
    upload = client.get("/api/projects/firmware-destination/firmware/capabilities").json()["uploads"]["U1"]
    assert (upload["source_project"], upload["source_revision"], upload["source_ref"]) == (
        NAME, source_revision, "U1",
    )
    assert ledger_for(store, NAME).snapshot(source_revision) == source_snapshot
    shutil.rmtree(store.evidence_dir(NAME).parent)
    assert (ledger_for(store, "firmware-destination").root / "images" / image).read_bytes() == b"x" * (4 * 1024 * 1024)
    run = client.post("/api/projects/firmware-destination/firmware/run", json={
        "expected": destination, "ref": "U1", "scenario_id": "scenario-0",
    })
    assert run.status_code == 200, run.text


def test_cross_project_copy_fallback_is_charged(setup, monkeypatch):
    import errno

    store, design, source_revision, client = setup
    image = register(client, source_revision)
    destination = store.save({**design, "name": "firmware-destination"}, None)["revision"]

    def cross_device(*_args):
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr("tracecad.firmware.ledger.os.link", cross_device)
    response = client.post("/api/projects/firmware-destination/firmware/reuse", json={
        "expected": destination, "ref": "U1", "from_revision": source_revision, "from_project": NAME,
    })
    assert response.status_code == 200, response.text
    assert response.json()["additional_bytes"]["image_bytes"] == 4 * 1024 * 1024
    assert (ledger_for(store, "firmware-destination").root / "images" / image).read_bytes() == b"x" * (4 * 1024 * 1024)


def test_cross_project_image_assertion_does_not_mutate_destination(setup):
    store, design, source_revision, client = setup
    register(client, source_revision)
    destination = store.save({**design, "name": "firmware-destination"}, None)["revision"]
    response = client.post("/api/projects/firmware-destination/firmware/reuse", json={
        "expected": destination, "ref": "U1", "from_revision": source_revision,
        "from_project": NAME, "image": "0" * 64,
    })
    assert response.status_code == 400 and response.json()["code"] == "image-mismatch"
    snapshot = ledger_for(store, "firmware-destination").snapshot(destination)
    assert snapshot["assignments"] == snapshot["scenarios"] == {}


def test_cross_project_fallback_refusal_removes_copy(setup, monkeypatch):
    import errno

    from tracecad.identity.accounting import _FirmwareAccount

    store, design, source_revision, client = setup
    image = register(client, source_revision)
    destination = store.save({**design, "name": "firmware-destination"}, None)["revision"]
    admissions = []

    def admit(_self, _ledger, amount, **_kwargs):
        admissions.append(amount)
        error = Conflict("storage-full", "firmware storage budget reached")
        error.shortfall_bytes = 42
        error.image_bytes = 4 * 1024 * 1024
        raise error

    def cross_device(*_args):
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr(_FirmwareAccount, "admit_bytes", admit)
    monkeypatch.setattr("tracecad.firmware.ledger.os.link", cross_device)
    response = client.post("/api/projects/firmware-destination/firmware/reuse", json={
        "expected": destination, "ref": "U1", "from_revision": source_revision, "from_project": NAME,
    })
    assert response.status_code == 409
    assert response.json()["shortfall_bytes"] == 42
    assert response.json()["additional_bytes"]["image_bytes"] == 4 * 1024 * 1024
    assert len(admissions) == 1
    ledger = ledger_for(store, "firmware-destination")
    assert not (ledger.root / "images" / image).exists()
    assert ledger.snapshot(destination)["assignments"] == {}


def test_cross_project_skips_different_signal_mapping(setup, monkeypatch):
    from tracecad.firmware import service

    store, design, source_revision, client = setup
    register(client, source_revision)
    scenario(client, source_revision, {"id": "mapping", "end_ns": 100, "pulls": {"32": 1}})
    destination = store.save({**design, "name": "firmware-destination"}, None)["revision"]
    original = service._mcu

    def source_with_changed_net(board, ref):
        mcu = original(board, ref)
        if board["name"] == NAME:
            mcu = {**mcu, "pins": {**mcu["pins"], "32": "different-net"}}
        return mcu

    monkeypatch.setattr(service, "_mcu", source_with_changed_net)
    response = client.post("/api/projects/firmware-destination/firmware/reuse", json={
        "expected": destination, "ref": "U1", "from_revision": source_revision, "from_project": NAME,
    })
    assert response.status_code == 200, response.text
    assert response.json()["copied"] == []
    skipped = response.json()["skipped"]
    assert skipped[0]["code"] == "signal_mismatch"
    assert "GPIO32" in skipped[0]["detail"]


def test_signal_mismatch_detects_all_referenced_pin_kinds():
    from tracecad.firmware.service import _signal_mismatch

    scenario_data = {
        "inputs": [{"gpio": 1}], "analog": [{"gpio": 2}], "checks": [{"gpio": 3}],
        "feedback": [{"input": 4, "output": 5}], "pulls": {"6": 1},
    }
    source = {"pins": {str(pin): f"net-{pin}" for pin in range(1, 7)}}
    for pin in range(1, 7):
        destination = {"pins": {**source["pins"], str(pin): "different"}}
        assert f"GPIO{pin}" in _signal_mismatch(scenario_data, source, destination)
    assert _signal_mismatch(scenario_data, source, {"pins": {key: value.upper() for key, value in source["pins"].items()}})


def test_transfer_staging_fallback_is_outside_images(tmp_path, monkeypatch):
    import errno
    import hashlib

    from tracecad.firmware.ledger import stage_image_transfer

    data = b"firmware"
    source = tmp_path / "source"
    source.write_bytes(data)
    source.chmod(0o444)
    root = tmp_path / "destination"
    root.mkdir()

    def cross_device(*_args):
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr("tracecad.firmware.ledger.os.link", cross_device)
    staged, linked, present, _ = stage_image_transfer(root, source, hashlib.sha256(data).hexdigest(), len(data))
    assert staged.parent == root
    assert staged.read_bytes() == data
    assert staged.stat().st_mode & 0o222 == 0
    assert not linked and not present
    assert not (root / "images").exists()


def test_cross_project_provenance_uses_the_batched_readable_map():
    from tracecad.firmware import service

    upload = {"image": "a" * 64, "from_revision": "b" * 32, "source_project_id": "source-id",
              "source_project": "stale", "source_revision": "b" * 32, "source_ref": "U1"}
    readable = {"source-id": "readable-source"}
    visible = service._visible_upload({**upload}, readable)
    assert visible == {"image": "a" * 64, "from_revision": "b" * 32, "source_project": "readable-source",
                       "source_revision": "b" * 32, "source_ref": "U1"}
    redacted = service._visible_upload({**upload}, {})
    assert redacted == {"image": "a" * 64, "source_redacted": True}
    assert service._visible_upload({**upload}, None) == {"image": "a" * 64, "from_revision": "b" * 32,
                                                          "source_revision": "b" * 32, "source_ref": "U1",
                                                          "source_project": "stale"}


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
    ledger = ledger_for(store, NAME)
    saved = ledger.snapshot(old)["scenarios"]["U1"]["pulses"]["scenario"]
    ledger.save_scenario(old, "U1", saved, summary="Reused")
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
    assert caps["scenario_notes"]["U1"]["pulses"] == {"summary": "Reused"}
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


DESTINATION = "firmware-destination"
COPY_BYTES = 4 * 1024 * 1024
BASE_METADATA_BYTES = 16 * 1024


class Rows(list):
    def fetchall(self):
        return list(self)

    def fetchone(self):
        return self[0] if self else None


class AccountConn:
    """The few PostgreSQL answers firmware accounting needs for one owner and one source project."""

    def __init__(self, slugs, log=None):
        self.slugs = slugs
        self.log = [] if log is None else log

    def execute(self, sql, params=()):
        if "FOR UPDATE" in sql:
            self.log.append(("lock", params))
            return Rows([{"id": "source-id", "archived_at": None}])
        if sql.startswith("SELECT owner_id FROM projects WHERE"):
            return Rows([{"owner_id": "owner-id"}])
        if "FOR KEY SHARE" in sql:
            return Rows()
        if "FROM projects WHERE owner_id" in sql:
            return Rows([{"slug": slug} for slug in self.slugs])
        if "job_usage" in sql:
            return Rows()
        raise AssertionError(sql)


def _hosted_lab(store, monkeypatch, conn):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from tracecad.identity import accounting, policy

    account = accounting._FirmwareAccount(conn, store, SimpleNamespace(user_id="owner-user"),
                                          "destination-id", "owner-id", None, DESTINATION)

    @contextmanager
    def admission(_store, name, expected, capability):
        with store.firmware_write(name, expected, capability) as design:
            yield design, account

    monkeypatch.setattr(accounting, "firmware_admission", admission)
    monkeypatch.setattr(policy, "project_access", lambda *_args, **_kwargs: ("source-id", "editor"))
    return Lab(store, "hosted"), account


def _used_bytes(account, monkeypatch):
    """What the owner's firmware already occupies, from the real accounting, without reserving anything."""
    from tracecad.identity import accounting

    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", 0)
    with pytest.raises(Conflict) as error:
        account.admit_bytes(None, 0, preserve_source=True)
    return error.value.shortfall_bytes


def _destination_root(store):
    return store.evidence_dir(DESTINATION).parent / "firmware-lab"


def test_cross_project_budget_charges_each_byte_once(setup, monkeypatch):
    import errno

    from tracecad.identity import accounting

    def cross_device(*_args):
        raise OSError(errno.EXDEV, "cross-device link")

    store, design, source_revision, client = setup
    image = register(client, source_revision)
    destination = store.save({**design, "name": DESTINATION}, None)["revision"]
    ledger_for(store, DESTINATION)
    monkeypatch.setattr("tracecad.firmware.ledger.os.link", cross_device)
    lab, account = _hosted_lab(store, monkeypatch, AccountConn([NAME, DESTINATION]))
    total = COPY_BYTES + BASE_METADATA_BYTES
    source_before = ledger_for(store, NAME).snapshot(source_revision)

    used = _used_bytes(account, monkeypatch)
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", used + total - 100)
    with pytest.raises(Conflict) as refused:
        lab.reuse(DESTINATION, destination, "U1", source_revision, from_project=NAME, image=image)
    assert refused.value.shortfall_bytes == 100
    assert refused.value.additional_bytes == {
        "image_bytes": COPY_BYTES, "metadata_bytes": BASE_METADATA_BYTES, "total_bytes": total,
    }
    destination_snapshot = ledger_for(store, DESTINATION).snapshot(destination)
    assert destination_snapshot["assignments"] == destination_snapshot["scenarios"] == {}
    assert not (_destination_root(store) / "images" / image).exists()
    assert ledger_for(store, NAME).snapshot(source_revision) == source_before

    used = _used_bytes(account, monkeypatch)
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", used + total)
    result = lab.reuse(DESTINATION, destination, "U1", source_revision, from_project=NAME, image=image)
    assert result["additional_bytes"]["total_bytes"] == total
    assert ledger_for(store, DESTINATION).snapshot(destination)["assignments"]["U1"]["image"] == image


def test_same_project_cross_ref_skips_different_signal_mapping(setup):
    store, design, source_revision, client = setup
    register(client, source_revision)
    scenario(client, source_revision, {"id": "mapping", "end_ns": 100, "pulls": {"32": 1}})
    u1 = next(item for item in design["components"] if item["ref"] == "U1")
    u8 = {**u1, "ref": "U8", "x": u1["x"] + 10, "pins": {"11": "other-signal"}}
    head = store.save({**design, "components": [*design["components"], u8]}, source_revision)["revision"]
    response = client.post(f"{BASE}/reuse", json={
        "expected": head, "ref": "U8", "from_revision": source_revision, "from_ref": "U1",
    })
    assert response.status_code == 200, response.text
    assert response.json()["scenarios"] == []
    skipped = response.json()["skipped"]
    assert [item["code"] for item in skipped] == ["signal_mismatch"]
    assert "GPIO32" in skipped[0]["detail"]


@pytest.mark.parametrize("reason", ["stale-head", "missing-source"])
def test_refused_transfer_creates_no_destination_ledger(setup, reason):
    store, design, source_revision, client = setup
    register(client, source_revision)
    destination_design = {**design, "name": DESTINATION}
    stale = store.save(destination_design, None)["revision"]
    assert not _destination_root(store).exists()
    from_project = NAME
    if reason == "stale-head":
        revise(store, destination_design, stale)
        status, code = 409, "revision-conflict"
    else:
        from_project = "missing-source"
        status, code = 400, "source-unavailable"
    response = client.post(f"/api/projects/{DESTINATION}/firmware/reuse", json={
        "expected": stale, "ref": "U1", "from_revision": source_revision, "from_project": from_project,
    })
    assert response.status_code == status and response.json()["code"] == code
    assert not _destination_root(store).exists()


def test_cross_project_source_lock_precedes_reads_and_commit_survives_exit(setup, monkeypatch):
    from contextlib import contextmanager

    import psycopg

    from tracecad.firmware import service
    from tracecad.firmware.ledger import Ledger
    from tracecad.identity import accounting, policy
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.scoped_store import ScopedStore

    store, design, source_revision, client = setup
    image = register(client, source_revision)
    destination = store.save({**design, "name": DESTINATION}, None)["revision"]
    ledger_for(store, DESTINATION)
    events = []
    conn = AccountConn([NAME, DESTINATION], log=events)

    @contextmanager
    def connect(_dsn, *, write=False):
        yield conn
        if write:
            raise psycopg.OperationalError("connection dropped after commit")

    class RecordingReader(service.Reader):
        def snapshot(self, revision):
            events.append(("snapshot", revision))
            return super().snapshot(revision)

    original_adopt = Ledger.adopt
    original_commit = accounting._FirmwareAccount.mark_committed

    def adopt(self, *args, **kwargs):
        events.append("adopt")
        return original_adopt(self, *args, **kwargs)

    def mark_committed(self, detail=""):
        events.append("commit")
        original_commit(self, detail)

    monkeypatch.setattr(accounting, "connect", connect)
    monkeypatch.setattr(accounting, "lock_firmware", lambda *_args: None)
    monkeypatch.setattr(accounting, "_write_owner_list", lambda *_args: None)
    monkeypatch.setattr(accounting, "project_access", lambda *_args, **_kwargs: ("destination-id", "editor"))
    monkeypatch.setattr(policy, "project_access", lambda *_args, **_kwargs: ("source-id", "editor"))
    monkeypatch.setattr(policy, "authorize", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(service, "Reader", RecordingReader)
    monkeypatch.setattr(Ledger, "adopt", adopt)
    monkeypatch.setattr(accounting._FirmwareAccount, "mark_committed", mark_committed)

    with bind(Principal("unused", "owner-user", "member", "web")):
        result = Lab(ScopedStore(store), "hosted").reuse(
            DESTINATION, destination, "U1", source_revision, from_project=NAME, image=image,
        )
    assert result["image"] == image and result["copied"] == []
    lock = events.index(("lock", (NAME, "owner-id")))
    source_read = events.index(("snapshot", source_revision))
    adopted = events.index("adopt")
    assert lock < source_read < adopted
    assert events[adopted + 1] == "commit"
    assert ledger_for(store, DESTINATION).snapshot(destination)["assignments"]["U1"]["image"] == image


def test_same_project_reuse_does_not_reenter_scoped_inspect(setup, monkeypatch):
    from contextlib import contextmanager

    from tracecad.identity import accounting, policy
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.scoped_store import ScopedStore

    store, design, source_revision, client = setup
    register(client, source_revision)
    scenario(client, source_revision, {"id": "mapping", "end_ns": 100, "pulls": {"32": 1}})
    u1 = next(item for item in design["components"] if item["ref"] == "U1")
    u8 = {**u1, "ref": "U8", "x": u1["x"] + 10, "pins": {"11": "other-signal"}}
    head = store.save({**design, "components": [*design["components"], u8]}, source_revision)["revision"]
    conn = AccountConn([NAME])

    @contextmanager
    def connect(_dsn, *, write=False):
        yield conn

    def reentered(*_args, **_kwargs):
        raise AssertionError("ScopedStore.inspect re-entered under the admission lock")

    monkeypatch.setattr(accounting, "connect", connect)
    monkeypatch.setattr(accounting, "lock_firmware", lambda *_args: None)
    monkeypatch.setattr(accounting, "_write_owner_list", lambda *_args: None)
    monkeypatch.setattr(accounting, "project_access", lambda *_args, **_kwargs: ("project-id", "editor"))
    monkeypatch.setattr(policy, "authorize", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(ScopedStore, "inspect", reentered)
    from tracecad.firmware.service import Lab

    with bind(Principal("unused", "owner-user", "member", "web")):
        result = Lab(ScopedStore(store), "hosted").reuse(NAME, head, "U8", source_revision, from_ref="U1")
    assert result["scenarios"] == []
    assert [item["code"] for item in result["skipped"]] == ["signal_mismatch"]


def test_storage_full_on_fresh_destination_leaves_no_firmware_lab(setup, monkeypatch):
    import errno

    from tracecad.identity import accounting

    def cross_device(*_args):
        raise OSError(errno.EXDEV, "cross-device link")

    store, design, source_revision, client = setup
    image = register(client, source_revision)
    destination = store.save({**design, "name": DESTINATION}, None)["revision"]
    assert not _destination_root(store).exists()
    monkeypatch.setattr("tracecad.firmware.ledger.os.link", cross_device)
    lab, account = _hosted_lab(store, monkeypatch, AccountConn([NAME, DESTINATION]))
    used = _used_bytes(account, monkeypatch)
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", used + 1)
    with pytest.raises(Conflict) as refused:
        lab.reuse(DESTINATION, destination, "U1", source_revision, from_project=NAME, image=image)
    assert refused.value.code == "storage-full"
    assert refused.value.shortfall_bytes == refused.value.additional_bytes["total_bytes"] - 1
    assert not _destination_root(store).exists()
    assert not any(path.name.startswith(".firmware-stage-") for path in _destination_root(store).parent.iterdir())
    assert _used_bytes(account, monkeypatch) == used


def test_interrupted_publish_orphan_image_counts_against_quota(setup, monkeypatch):
    import shutil

    from tracecad.identity import accounting

    store, design, source_revision, client = setup
    image = register(client, source_revision)
    destination = store.save({**design, "name": DESTINATION}, None)["revision"]
    orphan_root = _destination_root(store)
    (orphan_root / "images").mkdir(parents=True)
    shutil.copyfile(ledger_for(store, NAME).root / "images" / image, orphan_root / "images" / image)
    assert not (orphan_root / "ledger.sqlite3").exists()
    lab, _ = _hosted_lab(store, monkeypatch, AccountConn([NAME, DESTINATION]))
    # What the owner really holds: the source ledger plus the orphan, counted without the accounting code under test.
    used = ledger_for(store, NAME).retained_bytes() + (orphan_root / "images" / image).stat().st_size

    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", used + 1)
    with pytest.raises(Conflict) as refused:
        lab.reuse(DESTINATION, destination, "U1", source_revision, from_project=NAME, image=image)
    assert refused.value.code == "storage-full"
    assert refused.value.additional_bytes["image_bytes"] == 0
    total = refused.value.additional_bytes["total_bytes"]
    assert refused.value.shortfall_bytes == total - 1
    assert not (orphan_root / "ledger.sqlite3").exists()

    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", used + total)
    result = lab.reuse(DESTINATION, destination, "U1", source_revision, from_project=NAME, image=image)
    assert result["additional_bytes"] == {"image_bytes": 0, "metadata_bytes": total, "total_bytes": total}
    assert ledger_for(store, DESTINATION).snapshot(destination)["assignments"]["U1"]["image"] == image


def test_unreadable_sibling_ledger_refuses_storage_unavailable(setup, monkeypatch):
    store, design, source_revision, client = setup
    image = register(client, source_revision)
    destination = store.save({**design, "name": DESTINATION}, None)["revision"]
    store.save({**design, "name": "sibling"}, None)
    sibling = ledger_for(store, "sibling")
    sibling.path.write_bytes(b"not a sqlite database" * 512)
    lab, _ = _hosted_lab(store, monkeypatch, AccountConn([NAME, DESTINATION, "sibling"]))
    with pytest.raises(Conflict) as refused:
        lab.reuse(DESTINATION, destination, "U1", source_revision, from_project=NAME, image=image)
    assert refused.value.code == "storage-unavailable"
    assert not (_destination_root(store) / "ledger.sqlite3").exists()
