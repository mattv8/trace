import base64
import struct
import threading

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.store import Store


@pytest.mark.parametrize("operation", ["build", "register"])
def test_image_body_limit_rejects_before_json_parsing(tmp_path, monkeypatch, operation):
    from tracecad.firmware import routes

    client = TestClient(create_app(Store(tmp_path), None), base_url="http://localhost")
    def unexpected(_body):
        pytest.fail("oversized body was parsed")
    monkeypatch.setattr(routes.json, "loads", unexpected)
    response = client.post(f"/api/projects/test/firmware/{operation}",
                           content=b" " * (routes.MAX_IMAGE_BODY + 1))
    assert response.status_code == 413


@pytest.mark.parametrize(("error", "status"), [(PermissionError, 403), (FileNotFoundError, 404)])
@pytest.mark.parametrize("operation", ["build", "register"])
def test_identity_upload_authorizes_before_reading(tmp_path, monkeypatch, error, status, operation):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    from tracecad.firmware import routes

    app = FastAPI()
    async def denied(_request, _error):
        return JSONResponse({}, status_code=status)
    app.add_exception_handler(error, denied)
    routes.install(app, Store(tmp_path), "hosted", hosted_identity=True)
    monkeypatch.setattr(routes, "current", lambda: object())
    def authorize(_name, capability):
        assert capability == "write"
        raise error()
    monkeypatch.setattr(routes, "authorize", authorize)
    async def unread(*_args):
        pytest.fail("unauthorized body was read")
    monkeypatch.setattr(routes, "_read_body", unread)
    response = TestClient(app).post(f"/api/projects/test/firmware/{operation}", content=b"not read")
    assert response.status_code == status


def test_partial_upload_does_not_hold_processing_slot(tmp_path, monkeypatch):
    from tracecad.firmware.service import Lab

    barrier = threading.Barrier(2, timeout=3)
    lock = threading.Lock()
    calls = 0
    def register(*_args, **_kwargs):
        nonlocal calls
        with lock:
            calls += 1
            first_pair = calls <= 2
        if first_pair:
            barrier.wait()
        return {"ok": True}
    monkeypatch.setattr(Lab, "register", register)
    app = create_app(Store(tmp_path), None)
    body = b'{"expected":"' + b"a" * 32 + b'","ref":"U1","flash_b64":"eA=="}'

    async def exercise():
        started, finish = anyio.Event(), anyio.Event()

        async def chunks():
            yield body[:len(body) // 2]
            started.set()
            await finish.wait()
            yield body[len(body) // 2:]

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            async def slow():
                assert (await client.post("/api/projects/test/firmware/register", content=chunks())).status_code == 200

            async with anyio.create_task_group() as group:
                group.start_soon(slow)
                await started.wait()
                with anyio.fail_after(5):
                    responses = []
                    async def upload():
                        responses.append(await client.post("/api/projects/test/firmware/register", content=body))
                    async with anyio.create_task_group() as uploads:
                        uploads.start_soon(upload)
                        uploads.start_soon(upload)
                    assert [response.status_code for response in responses] == [200, 200]
                finish.set()

    anyio.run(exercise)


def test_failed_uploads_release_processing_slots(tmp_path, monkeypatch):
    from tracecad.firmware.service import Lab

    monkeypatch.setattr(Lab, "register", lambda *_args, **_kwargs: {"ok": True})
    client = TestClient(create_app(Store(tmp_path), None), base_url="http://localhost")
    path = "/api/projects/test/firmware/register"
    for _ in range(3):
        assert client.post(path, content=b"{").status_code == 400
    response = client.post(path, json={"expected": "a" * 32, "ref": "U1", "flash_b64": "eA=="})
    assert response.status_code == 200


def test_upload_parse_clears_raw_body():
    from tracecad.firmware.routes import Register, _parse_payload

    body = bytearray(b'{"expected":"' + b"a" * 32 + b'","ref":"U1","flash_b64":"eA=="}')
    assert _parse_payload(body, Register)["flash_b64"] == "eA=="
    assert not body


def test_upload_inflight_limit_and_recovery(tmp_path, monkeypatch):
    from tracecad.firmware import routes
    from tracecad.firmware.service import Lab

    monkeypatch.setattr(Lab, "register", lambda *_args, **_kwargs: {"ok": True})
    app = create_app(Store(tmp_path), None)
    body = b'{"expected":"' + b"a" * 32 + b'","ref":"U1","flash_b64":"eA=="}'

    async def exercise():
        arrived = [anyio.Event() for _ in range(16)]
        release = [anyio.Event() for _ in range(16)]
        done = anyio.Event()
        reads = 0
        original = routes._read_body
        async def held(request, maximum):
            nonlocal reads
            index = reads
            reads += 1
            if index < 16:
                arrived[index].set()
                await release[index].wait()
            return await original(request, maximum)
        monkeypatch.setattr(routes, "_read_body", held)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            async def upload(index):
                response = await client.post("/api/projects/test/firmware/register", content=body)
                assert response.status_code == 200
                if index == 0:
                    done.set()
            async with anyio.create_task_group() as group:
                for index in range(16):
                    group.start_soon(upload, index)
                with anyio.fail_after(5):
                    for event in arrived:
                        await event.wait()
                    response = await client.post("/api/projects/test/firmware/register", content=body)
                    assert response.status_code == 429
                    assert response.json()["detail"] == "Too many uploads; try again."
                    assert reads == 16
                    release[0].set()
                    await done.wait()
                    assert (await client.post("/api/projects/test/firmware/register", content=body)).status_code == 200
                    for event in release[1:]:
                        event.set()
    anyio.run(exercise)


@pytest.mark.parametrize("method", ["PUT", "POST"])
def test_binary_upload_without_a_ticket_is_refused_before_reading(tmp_path, monkeypatch, method):
    from tracecad.firmware import routes

    async def unread(*_args):
        pytest.fail("body without a ticket was read")
    monkeypatch.setattr(routes, "_read_body", unread)
    client = TestClient(create_app(Store(tmp_path), None), base_url="http://localhost")
    path = f"/api/projects/test/firmware/uploads/{'a' * 32}"
    assert client.request(method, path, content=b"x").status_code == 401
    assert client.request(method, path, content=b"x", headers={"X-Trace-Upload-Ticket": "x"}).status_code == 401
    assert client.get(path).status_code == 405


def test_disconnected_upload_releases_inflight_place(tmp_path, monkeypatch):
    from starlette.requests import ClientDisconnect

    from tracecad.firmware import routes

    client = TestClient(create_app(Store(tmp_path), None), base_url="http://localhost")
    async def disconnected(*_args):
        raise ClientDisconnect()
    original = routes._read_body
    monkeypatch.setattr(routes, "_read_body", disconnected)
    for _ in range(17):
        with pytest.raises(ClientDisconnect):
            client.post("/api/projects/test/firmware/register", content=b"")
    monkeypatch.setattr(routes, "_read_body", original)
    assert client.post("/api/projects/test/firmware/register", content=b"{").status_code == 400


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
        client.get(f"{base}/runs/{missing}/serial"),
        client.post(f"{base}/inject", json={"expected": revision, "run_id": missing, "gpio": 32, "level": 1}),
        client.post(f"{base}/run", json={"expected": revision, "ref": "U1", "scenario_id": "pulses",
                                        "kind": "experiment", "source_run": missing}),
    ]
    for response in responses:
        assert response.status_code == 404
        assert response.json() == {"detail": "Not found"}


def test_real_project_firmware_workflow(tmp_path, monkeypatch):
    from tracecad.firmware import presence
    from tracecad.firmware.service import ledger_for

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
    ledger = ledger_for(store, "garage-controller")
    ledger.claim("hosted")
    ledger.finish(run_id, "pass", [], "engine", serial=b"private marker")
    assert client.get(f"{base}/runs/{run_id}").json()["id"] == run_id
    assert client.get(f"{base}/runs/{run_id}/trace").json()["events"] == []
    assert client.get(f"{base}/runs/{run_id}/serial").json() == {
        "text": "private marker", "bytes": 14, "truncated": False,
    }
    local = TestClient(create_app(store, None), base_url="http://localhost")
    assert local.get(f"{base}/runs/{run_id}/serial").json()["text"] == "private marker"
    other = example("led-circuit")
    store.save(other, None)
    assert local.get(f"/api/projects/led-circuit/firmware/runs/{run_id}/serial").status_code == 404
    for path in ("capabilities", "qualification", f"runs/{run_id}", f"runs/{run_id}/trace"):
        assert "private marker" not in client.get(f"{base}/{path}").text
    assert client.get(f"{base}/runs/{run_id}/trace?limit=513").status_code == 400
    assert client.post(f"{base}/inject", json={"expected": revision, "run_id": run_id,
                                               "gpio": 32, "level": True}).status_code == 400
    assert client.post(f"{base}/run", json={**target, "scenario_id": "pulses", "actor": "forged"}).status_code == 400
    stale = client.post(f"{base}/scenario", json={**target, "expected": "0" * 32, "scenario": scenario})
    assert stale.status_code == 409
    assert stale.json() == {"detail": "The design changed. Nothing was saved.", "code": "revision-conflict"}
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
    stale = owner.post(f"{base}/exception", json={**payload, "expected": "0" * 32})
    assert stale.status_code == 409
    accepted = owner.post(f"{base}/exception", json=payload)
    assert accepted.status_code == 200, accepted.text
    assert next(row for row in accepted.json()["rows"] if row["ref"] == "U1")["exception"]["actor"] == owner_id


def test_serial_identity_http_and_mcp_permissions(identity_db, tmp_path, monkeypatch):
    from test_firmware_mcp import call

    from tracecad.firmware.qualification import digest
    from tracecad.firmware.service import ledger_for
    from tracecad.identity.auth import bootstrap
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect
    from tracecad.identity.scoped_store import ScopedStore
    from tracecad.mcp_server import create_server

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    password = "synthetic test passphrase"
    bootstrap(identity_db, "owner@example.org", password, "Owner")
    store = Store(tmp_path)
    app = create_app(store, None, identity_db=identity_db)
    clients = {role: TestClient(app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
               for role in ("owner", "editor", "viewer", "stranger")}
    assert clients["owner"].post("/api/auth/login", json={
        "email": "owner@example.org", "password": password,
    }).status_code == 200
    for role in ("editor", "viewer", "stranger"):
        email = f"{role}@example.org"
        invite = clients["owner"].post("/api/admin/invitations", json={"email": email}).json()
        assert clients[role].post("/api/auth/accept", json={
            "token": invite["token"], "password": password, "display_name": role,
        }).status_code == 200
        assert clients[role].post("/api/auth/login", json={
            "email": email, "password": password,
        }).status_code == 200
    design = firmware_design()
    saved = clients["owner"].post("/api/snapshots", json={"design": design, "expected": None})
    assert saved.status_code == 200
    revision, design = saved.json()["revision"], saved.json()["design"]
    for role in ("editor", "viewer"):
        assert clients["owner"].post("/api/projects/garage-controller/members",
                                     json={"email": f"{role}@example.org", "role": role}).status_code == 200
    ledger = ledger_for(store, "garage-controller")
    ledger.assign(revision, "U1", "esp32-mini-1-n4", "b" * 64)
    ledger.save_scenario(revision, "U1", {"id": "functional", "end_ns": 100})
    run = ledger.enqueue(revision, digest(design), "U1", "functional", "qualification", "hosted")
    ledger.claim("hosted")
    ledger.finish(run["id"], "pass", [], "engine", serial=b"private marker")
    base = "/api/projects/garage-controller/firmware"
    serial_path = f"{base}/runs/{run['id']}/serial"
    trace_path = f"{base}/runs/{run['id']}/trace"
    for role in ("owner", "editor"):
        assert clients[role].get(serial_path).json() == {
            "text": "private marker", "bytes": 14, "truncated": False,
        }
    assert clients["viewer"].get(serial_path).status_code == 403
    assert clients["viewer"].get(trace_path).status_code == 200
    assert clients["stranger"].get(serial_path).status_code == clients["stranger"].get(trace_path).status_code == 404
    from tracecad.firmware.routes import MAX_IMAGE_BODY

    oversized = b"x" * (MAX_IMAGE_BODY + 1)
    for operation in ("register", "build"):
        assert clients["viewer"].post(f"{base}/{operation}", content=oversized).status_code == 403
        assert clients["stranger"].post(f"{base}/{operation}", content=oversized).status_code == 404
    assert clients["owner"].get(f"{base}/runs/{'0' * 32}/serial").status_code == 404
    assert clients["owner"].get(f"/api/projects/other/firmware/runs/{run['id']}/serial").status_code == 404
    for path in (f"{base}/capabilities", f"{base}/qualification", f"{base}/runs/{run['id']}", trace_path):
        assert "private marker" not in clients["owner"].get(path).text

    with connect(identity_db) as conn:
        ids = {row["email"].split("@")[0]: row["id"]
               for row in conn.execute("SELECT id, email FROM users").fetchall()}
    server = create_server(ScopedStore(store), hosted=True)
    for role in clients:
        with bind(Principal(identity_db, ids[role], "user", "token")):
            if role in ("owner", "editor"):
                assert call(server, "firmware_serial", name="garage-controller", run_id=run["id"])["text"] == (
                    "private marker"
                )
                with pytest.raises(Exception, match="run not found"):
                    call(server, "firmware_serial", name="garage-controller", run_id="0" * 32)
            else:
                message = "insufficient project permissions" if role == "viewer" else "garage-controller"
                with pytest.raises(Exception, match=message):
                    call(server, "firmware_serial", name="garage-controller", run_id=run["id"])
                if role == "stranger":
                    with pytest.raises(Exception, match="garage-controller"):
                        call(server, "firmware_trace", name="garage-controller", run_id=run["id"])
