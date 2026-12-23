import base64
import struct

from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.store import Store


def firmware_design():
    design = example("garage-controller")
    component = next(item for item in design["components"] if item["ref"] == "U1")
    component["mcu"] = {
        "target": "esp32-mini-1-n4", "pads": {"32": "11"},
        "source": "https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf",
    }
    return design


def test_local_firmware_access_and_exception_refusal(tmp_path):
    store = Store(tmp_path)
    revision = store.save(example("garage-controller"), None)["revision"]
    client = TestClient(create_app(store, None), base_url="http://localhost")
    base = "/api/projects/garage-controller/firmware"
    response = client.get(f"{base}/capabilities")
    assert response.status_code == 200
    assert response.json()["origin"] == "local"
    assert response.json()["revision"] == revision
    assert client.get(f"{base}/qualification").json()["can_review"] is False
    assert client.post(f"{base}/exception", json={}).status_code == 403


def test_missing_run_returns_not_found_for_all_run_operations(tmp_path):
    store = Store(tmp_path)
    revision = store.save(firmware_design(), None)["revision"]
    client = TestClient(create_app(store, None), base_url="http://localhost")
    base = "/api/projects/garage-controller/firmware"
    missing = "0" * 32
    responses = [
        client.get(f"{base}/runs/{missing}"),
        client.get(f"{base}/runs/{missing}/trace"),
        client.post(f"{base}/inject", json={"expected": revision, "run_id": missing, "gpio": 32, "level": 1}),
        client.post(f"{base}/run", json={"expected": revision, "ref": "U1", "scenario_id": "pulses",
                                        "kind": "experiment", "source_run": missing}),
    ]
    for response in responses:
        assert response.status_code == 404
        assert response.json() == {"detail": "Not found"}


def test_real_project_firmware_workflow(tmp_path, monkeypatch):
    from tracecad.firmware import presence

    monkeypatch.setattr(presence, "available", lambda root, origin: True)
    store = Store(tmp_path)
    revision = store.save(firmware_design(), None)["revision"]
    client = TestClient(create_app(store, "secret"), base_url="http://localhost",
                        headers={"Authorization": "Bearer secret"})
    base = "/api/projects/garage-controller/firmware"
    target = {"expected": revision, "ref": "U1"}
    encoded = lambda data: base64.b64encode(data).decode()
    partition = struct.pack("<2sBBII16sI", b"\xaa\x50", 0, 0, 0x10000, 0x10000, b"factory", 0)
    build = {**target, "bootloader_b64": encoded(b"boot"), "partitions_b64": encoded(partition),
             "firmware_b64": encoded(b"\xe9app")}
    response = client.post(f"{base}/build", json=build)
    assert response.status_code == 200, response.text
    image = response.json()["image"]
    register = client.post(f"{base}/register", json={**target, "flash_b64": encoded(b"x" * (4 * 1024 * 1024))})
    assert register.status_code == 200
    assert register.json()["image"] != image
    assert client.get(f"{base}/capabilities").json()["origin"] == "hosted"
    scenario = {"id": "pulses", "end_ns": 100, "checks": [{"kind": "level", "gpio": 32}]}
    assert client.post(f"{base}/scenario", json={**target, "scenario": scenario}).status_code == 200
    result = client.post(f"{base}/run", json={**target, "scenario_id": "pulses"})
    assert result.status_code == 200, result.text
    run_id = result.json()["id"]
    assert client.get(f"{base}/runs/{run_id}").json()["id"] == run_id
    assert client.get(f"{base}/runs/{run_id}/trace").json()["events"] == []
    assert client.get(f"{base}/runs/{run_id}/trace?limit=513").status_code == 400
    assert client.post(f"{base}/inject", json={"expected": revision, "run_id": run_id,
                                               "gpio": 32, "level": True}).status_code == 400
    assert client.post(f"{base}/run", json={**target, "scenario_id": "pulses", "actor": "forged"}).status_code == 400
    stale = client.post(f"{base}/scenario", json={**target, "expected": "0" * 32, "scenario": scenario})
    assert stale.status_code == 409
    assert "revision" not in stale.text
    assert client.post(f"{base}/exception", json={}).status_code == 403


def test_declared_unsupported_mcu_has_exception_eligible_coverage(tmp_path):
    store = Store(tmp_path)
    design = example("garage-controller")
    component = next(item for item in design["components"] if item["ref"] == "U1")
    component["mpn"] = "STM32F103C8T6"
    component["mcu"] = {"target": "other-mcu", "pads": {"32": "11"}, "required": ["functional"],
                        "source": "https://example.com/mcu"}
    revision = store.save(design, None)["revision"]
    client = TestClient(create_app(store, None), base_url="http://localhost")
    base = "/api/projects/garage-controller/firmware"
    assigned = client.post(f"{base}/register", json={"expected": revision, "ref": "U1",
                                                     "flash_b64": base64.b64encode(b"binary").decode()})
    assert assigned.status_code == 200, assigned.text
    row = next(row for row in client.get(f"{base}/qualification").json()["rows"] if row["ref"] == "U1")
    assert row["status"] == "unsupported"
    assert row["can_except"] is True
    assert client.post(f"{base}/exception", json={}).status_code == 403


def test_owner_exception_requires_session_and_owner_access(identity_db, tmp_path, monkeypatch):
    from tracecad.identity.auth import bootstrap

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    password = "synthetic test passphrase"
    owner_id = bootstrap(identity_db, "owner@example.org", password, "Owner")
    store = Store(tmp_path)
    app = create_app(store, None, identity_db=identity_db)
    headers = {"X-Trace-Request": "1"}
    owner = TestClient(app, base_url="http://localhost", headers=headers)
    editor = TestClient(app, base_url="http://localhost", headers=headers)
    assert owner.post("/api/auth/login", json={"email": "owner@example.org", "password": password}).status_code == 200
    invite = owner.post("/api/admin/invitations", json={"email": "editor@example.org"}).json()
    assert editor.post("/api/auth/accept", json={
        "token": invite["token"], "password": password, "display_name": "Editor"
    }).status_code == 200
    assert editor.post("/api/auth/login", json={
        "email": "editor@example.org", "password": password
    }).status_code == 200
    design = example("garage-controller")
    component = next(item for item in design["components"] if item["ref"] == "U1")
    component["mpn"] = "STM32F103C8T6"
    component["mcu"] = {"target": "other-mcu", "pads": {"32": "11"}, "required": ["functional"],
                        "source": "https://example.com/mcu"}
    saved = owner.post("/api/snapshots", json={"design": design, "expected": None})
    assert saved.status_code == 200, saved.text
    revision = saved.json()["revision"]
    base = "/api/projects/garage-controller/firmware"
    assert owner.post("/api/projects/garage-controller/members",
                      json={"email": "editor@example.org", "role": "editor"}).status_code == 200
    assigned = owner.post(f"{base}/register", json={"expected": revision, "ref": "U1",
                                                    "flash_b64": base64.b64encode(b"binary").decode()})
    assert assigned.status_code == 200, assigned.text
    qualification = owner.get(f"{base}/qualification").json()
    assert qualification["can_review"] is True
    row = next(row for row in qualification["rows"] if row["ref"] == "U1")
    assert row["can_except"]
    payload = {"expected": revision, "ref": "U1", "scenario": row["scenario"], "kind": "risk",
               "reason": "verified by owner", "fingerprint": qualification["fingerprint"]}
    assert editor.get(f"{base}/qualification").json()["can_review"] is False
    assert editor.post(f"{base}/exception", json=payload).status_code == 403
    token = owner.post("/api/auth/tokens", json={"name": "agent"}).json()["token"]
    agent = TestClient(app, base_url="http://localhost", headers={"Authorization": f"Bearer {token}"})
    assert agent.get(f"{base}/qualification").json()["can_review"] is False
    assert agent.post(f"{base}/exception", json=payload).status_code == 403
    stale = owner.post(f"{base}/exception", json={**payload, "expected": "0" * 32})
    assert stale.status_code == 409
    accepted = owner.post(f"{base}/exception", json=payload)
    assert accepted.status_code == 200, accepted.text
    assert next(row for row in accepted.json()["rows"] if row["ref"] == "U1")["exception"]["actor"] == owner_id
