import base64
import struct

import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.firmware.refusals import Conflict, Refusal
from tracecad.firmware.service import Lab
from tracecad.store import Store


@pytest.fixture
def design():
    result = example("garage-controller")
    component = next(item for item in result["components"] if item["ref"] == "U1")
    component["mcu"] = {
        "target": "esp32-mini-1-n4", "pads": {"32": "11"},
        "source": "https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf",
    }
    return result


@pytest.fixture
def store(tmp_path, design):
    result = Store(tmp_path)
    result.save(design, None)
    return result


@pytest.mark.parametrize(("error", "status", "body"), [
    (Refusal("demo", "Demo sentence."), 400, {"detail": "Demo sentence.", "code": "demo"}),
    (Conflict("demo", "Demo sentence."), 409, {"detail": "Demo sentence.", "code": "demo"}),
    (ValueError("secret detail"), 400, {"detail": "Invalid request"}),
    (RuntimeError("secret detail"), 409, {"detail": "Request could not be completed"}),
])
def test_capabilities_errors(store, monkeypatch, error, status, body):
    def fail(*_args):
        raise error

    monkeypatch.setattr(Lab, "capabilities", fail)
    client = TestClient(create_app(store, None), base_url="http://localhost")
    response = client.get("/api/projects/garage-controller/firmware/capabilities")
    assert response.status_code == status
    assert response.json() == body


def test_stale_register_reports_revision_conflict(store):
    client = TestClient(create_app(store, None), base_url="http://localhost")
    response = client.post("/api/projects/garage-controller/firmware/register", json={
        "expected": "0" * 32, "ref": "U1", "flash_b64": "AA==",
    })
    assert response.status_code == 409
    assert response.json() == {
        "detail": "The design changed. Nothing was saved.", "code": "revision-conflict",
    }


def test_stale_snapshot_keeps_generic_conflict(store, design):
    client = TestClient(create_app(store, "t"), base_url="http://localhost",
                        headers={"Authorization": "Bearer t"})
    response = client.post("/api/snapshots", json={"design": design, "expected": "0" * 32})
    assert response.status_code == 409
    assert response.json() == {"detail": "Request could not be completed"}


def test_refusal_types_and_messages():
    refusal = Refusal("demo", "Demo sentence.")
    conflict = Conflict("demo", "Demo sentence.")
    assert isinstance(refusal, ValueError)
    assert isinstance(conflict, RuntimeError)
    assert str(refusal) == str(conflict) == "Demo sentence."


def encoded(data):
    return base64.b64encode(data).decode()


@pytest.fixture
def local_client(store):
    revision = store.inspect("garage-controller")["revision"]
    return TestClient(create_app(store, None), base_url="http://localhost"), revision


@pytest.mark.parametrize(("flash", "ref", "code", "message"), [
    (encoded(b"x" * 1000), "U1", "flash-size", "Flash image must be exactly 4 MiB for esp32-mini-1-n4"),
    ("!!!!", "U1", "image-invalid", "invalid base64 image"),
    (encoded(b"x"), "U9", "no-mcu", "MCU not found or ambiguous"),
])
def test_register_refusals(local_client, flash, ref, code, message):
    client, revision = local_client
    response = client.post("/api/projects/garage-controller/firmware/register", json={
        "expected": revision, "ref": ref, "flash_b64": flash,
    })
    assert response.status_code == 400
    assert response.json() == {"code": code, "detail": message}


def partition(kind):
    return struct.pack("<2sBBII16sI", b"\xaa\x50", kind, 0, 0x10000, 0x10000, b"entry", 0) + b"\xff" * 32


@pytest.mark.parametrize(("table", "application", "code", "message"), [
    (bytes(32), b"\xe9" * 10, "build-partition-table",
     "The partition table is not valid for this module's flash size."),
    (partition(0), b"\x00" * 10, "build-firmware-magic",
     "The application file is not an ESP32 application image."),
    (partition(1), b"\xe9" * 10, "build-no-app-partition",
     "The partition table has no application partition."),
])
def test_build_refusals(local_client, table, application, code, message):
    client, revision = local_client
    response = client.post("/api/projects/garage-controller/firmware/build", json={
        "expected": revision, "ref": "U1", "bootloader_b64": encoded(b"boot"),
        "partitions_b64": encoded(table), "firmware_b64": encoded(application),
    })
    assert response.status_code == 400
    assert response.json() == {"code": code, "detail": message}


def test_run_missing_assignment_and_scenario(local_client):
    client, revision = local_client
    base = "/api/projects/garage-controller/firmware"
    target = {"expected": revision, "ref": "U1"}
    response = client.post(f"{base}/run", json={**target, "scenario_id": "unknown"})
    assert response.status_code == 400
    assert response.json()["code"] == "no-firmware"
    assert client.post(f"{base}/register", json={**target, "flash_b64": encoded(b"x" * (4 * 1024 * 1024))}).status_code == 200
    response = client.post(f"{base}/run", json={**target, "scenario_id": "unknown"})
    assert response.status_code == 400
    assert response.json()["code"] == "no-scenario"


def test_image_archive_full(local_client, monkeypatch):
    from tracecad.firmware import service

    monkeypatch.setattr(service, "MAX_IMAGES", 1)
    client, revision = local_client
    path = "/api/projects/garage-controller/firmware/register"
    target = {"expected": revision, "ref": "U1"}
    assert client.post(path, json={**target, "flash_b64": encoded(b"x" * (4 * 1024 * 1024))}).status_code == 200
    response = client.post(path, json={**target, "flash_b64": encoded(b"y" * (4 * 1024 * 1024))})
    assert response.status_code == 400
    assert response.json() == {"code": "archive-full", "detail": "image archive capacity reached"}


def test_lab_refusal_is_value_error(store):
    revision = store.inspect("garage-controller")["revision"]
    with pytest.raises(Refusal) as error:
        Lab(store, "local").register("garage-controller", revision, "U1", encoded(b"x"))
    assert isinstance(error.value, ValueError)
    assert str(error.value) == "Flash image must be exactly 4 MiB for esp32-mini-1-n4"


@pytest.fixture
def hosted_client(identity_db, tmp_path, monkeypatch, design):
    from tracecad.firmware import presence
    from tracecad.identity.auth import bootstrap

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    monkeypatch.setattr(presence, "available", lambda root, origin: True)
    password = "synthetic test passphrase"
    bootstrap(identity_db, "owner@example.org", password, "Owner")
    client = TestClient(create_app(Store(tmp_path), None, identity_db=identity_db), base_url="http://localhost",
                        headers={"X-Trace-Request": "1"})
    assert client.post("/api/auth/login", json={"email": "owner@example.org", "password": password}).status_code == 200
    response = client.post("/api/snapshots", json={"design": design, "expected": None})
    assert response.status_code == 200
    return client, response.json()["revision"]


def test_hosted_storage_budget_conflict(hosted_client, monkeypatch):
    from tracecad.identity import accounting

    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", 0)
    client, revision = hosted_client
    response = client.post("/api/projects/garage-controller/firmware/register", json={
        "expected": revision, "ref": "U1", "flash_b64": encoded(b"x" * (4 * 1024 * 1024)),
    })
    assert response.status_code == 409
    assert response.json() == {"code": "storage-full", "detail": "firmware storage budget reached"}


def test_hosted_pending_run_conflict(hosted_client):
    client, revision = hosted_client
    base = "/api/projects/garage-controller/firmware"
    target = {"expected": revision, "ref": "U1"}
    assert client.post(f"{base}/register", json={**target, "flash_b64": encoded(b"x" * (4 * 1024 * 1024))}).status_code == 200
    assert client.post(f"{base}/scenario", json={**target, "scenario": {"id": "functional", "end_ns": 100}}).status_code == 200
    for _ in range(2):
        assert client.post(f"{base}/run", json={**target, "scenario_id": "functional"}).status_code == 200
    response = client.post(f"{base}/run", json={**target, "scenario_id": "functional"})
    assert response.status_code == 409
    assert response.json() == {"code": "too-many-runs", "detail": "too many pending firmware runs"}
