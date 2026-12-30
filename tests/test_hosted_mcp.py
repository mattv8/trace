import base64
import hashlib
import json
import struct
from contextlib import contextmanager

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.fastmcp.exceptions import ToolError
from starlette.requests import Request
from starlette.responses import Response

from tracecad import system_notes
from tracecad.api import create_app
from tracecad.cli import example
from tracecad.firmware.service import ledger_for, read_image
from tracecad.hosted_mcp import FirmwareUploadLimit
from tracecad.identity import accounting, upload_tickets
from tracecad.identity.context import Principal, bind
from tracecad.identity.scoped_store import ScopedStore
from tracecad.identity.tool_policy import HOSTED_TOOLS, authorize_call
from tracecad.mcp_server import create_server
from tracecad.store import Store


def test_hosted_boundaries_and_readiness(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "https://trace.example")
    monkeypatch.setenv("TRACE_RELEASE", "abc")
    with TestClient(create_app(Store(tmp_path), "secret"), base_url="http://trace.example") as client:
        ready = client.get("/api/health/ready")
        assert ready.json() == {"status": "ready", "release": "abc"}
        assert ready.headers["cache-control"] == "no-store"
        assert client.post("/api/health/ready").status_code == 401
        for path in ("/mcp", "/mcp/", "/mcp/anything", "/api/health/ready/"):
            for method in ("GET", "POST", "OPTIONS"):
                assert client.request(method, path, follow_redirects=False).status_code == 401
        headers = {"Authorization": "Bearer secret", "Origin": "https://evil.example"}
        for method in ("GET", "POST", "OPTIONS"):
            assert client.request(method, "/mcp", headers=headers).status_code == 403
        assert client.post("/mcp", headers={"Authorization": "Bearer secret", "Origin": "https://trace.example"}).status_code != 403


def test_silkscreen_requires_write_capability():
    from tracecad.identity.tool_policy import HOSTED_TOOLS

    assert HOSTED_TOOLS["pcb_silkscreen"] == "write"
    assert not any("sign_off" in name for name in HOSTED_TOOLS)


def test_diagnostic_suite_hosted_acl(monkeypatch):
    from tracecad.identity import tool_policy

    role = {"value": "viewer"}

    def authorize(name, capability):
        assert name == "board"
        if role["value"] == "viewer" and capability == "write":
            raise PermissionError("denied")

    monkeypatch.setattr(tool_policy, "authorize", authorize)
    for tool in ("diagnostic_suite_read", "diagnostic_suite_history"):
        assert tool_policy.HOSTED_TOOLS[tool] == "read"
        tool_policy.authorize_call(tool, {"name": "board"})
    for tool in ("diagnostic_suite_apply", "diagnostic_suite_copy", "diagnostic_suite_restore"):
        assert tool_policy.HOSTED_TOOLS[tool] == "write"
        with pytest.raises(PermissionError):
            tool_policy.authorize_call(tool, {"name": "board"})
        role["value"] = "editor"
        tool_policy.authorize_call(tool, {"name": "board"})
        role["value"] = "viewer"


def test_diagnostic_suite_copy_refuses_private_source(tmp_path, monkeypatch):
    from tracecad.sim import diagnostic_suite, models

    registry = tmp_path / "models"
    registry.mkdir()
    monkeypatch.setenv("TRACE_MODEL_DIR", str(registry))
    private = models.import_model({
        "mpn": "synthetic", "manufacturer": "Fixture", "footprint": "Resistor_SMD:R_0805_2012Metric",
        "source": "local fixture", "license": "local-use", "version": "1",
        "spice": ".model secretfixture D (is=2.345e-14 n=1.37)",
    })
    store = Store(tmp_path / "store")
    design = example("amplifier")
    public_revision = store.save(design, None)["revision"]
    next(part for part in design["components"] if part["ref"] == "R1")["mpn"] = "synthetic"
    design["simulation_spec"]["bindings"]["R1"] = {
        "model": private["id"], "digest": private["digest"], "pin_map": {"a": "1", "k": "2"},
    }
    private_revision = store.save(design, public_revision)["revision"]

    def unexpected(*args, **kwargs):
        pytest.fail("private source must not reach copy")

    monkeypatch.setattr(diagnostic_suite, "copy_from", unexpected)
    with pytest.raises(Exception, match="private models are unavailable"):
        _call_as(create_server(store, hosted=True), "", None, "diagnostic_suite_copy",
                 name="amplifier", revision=public_revision, from_revision=private_revision)


def test_real_hosted_mcp(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "https://trace.example")
    store = Store(tmp_path)
    store.save(example("led-circuit"), None)
    app = create_app(store, "secret")

    async def run():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with (
                httpx.AsyncClient(
                    transport=transport,
                    headers={"Authorization": "Bearer secret", "Origin": "https://trace.example"},
                ) as http,
                streamable_http_client("http://trace.example/mcp", http_client=http) as streams,
                ClientSession(streams[0], streams[1]) as client,
            ):
                await client.initialize()
                tools = {tool.name for tool in (await client.list_tools()).tools}
                assert "project_list" in tools
                assert not (await client.call_tool("project_list", {})).isError
                preview = await client.call_tool("preview_open", {"name": "led-circuit"})
                assert preview.content[0].text == "https://trace.example/#/projects/led-circuit"

    anyio.run(run)


def test_system_notes_http_and_hosted_mcp_are_account_scoped(identity_db, tmp_path, monkeypatch):
    from mcp_sign_in import access_token

    from tracecad.identity.auth import bootstrap
    from tracecad.identity.snapshot_tickets import issue

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    alice = bootstrap(identity_db, "alice@example.com", "secure password", "Alice")
    store = Store(tmp_path)
    system_notes.save(store, "workspace", 0, agent=False)
    app = create_app(store, None, identity_db=identity_db)
    with TestClient(app, base_url="http://localhost") as browser:
        assert browser.get("/api/system-notes").status_code == 401
        assert browser.get("/api/system-notes", headers={"X-Trace-Ticket": issue(alice, "demo", "a" * 32)}).status_code == 401
        headers = {"X-Trace-Request": "1"}
        assert browser.post("/api/auth/login", json={"email": "alice@example.com", "password": "secure password"},
                            headers=headers).status_code == 200
        invite = browser.post("/api/admin/invitations", json={"email": "bob@example.com"}, headers=headers).json()
        bob_browser = TestClient(app, base_url="http://localhost", headers=headers)
        assert bob_browser.post("/api/auth/accept", json={
            "token": invite["token"], "password": "secure password", "display_name": "Bob",
        }).status_code == 200
        assert bob_browser.post("/api/auth/login", json={
            "email": "bob@example.com", "password": "secure password",
        }).status_code == 200
        bob = bob_browser.get("/api/auth/me").json()["user"]["id"]
        assert browser.post("/api/snapshots", json={"design": example("led-circuit"), "expected": None},
                            headers=headers).status_code == 200
        assert browser.post("/api/projects/led-circuit/members",
                            json={"email": "bob@example.com", "role": "viewer"}, headers=headers).status_code == 200
        assert bob_browser.get("/api/projects/led-circuit").status_code == 200
        review_url = "/api/projects/led-circuit/review"
        assert bob_browser.get(review_url).status_code == 200
        assert TestClient(app, base_url="http://localhost").get(review_url).status_code == 401
        outsider_invite = browser.post("/api/admin/invitations", json={"email": "outsider@example.com"}, headers=headers).json()
        outsider_browser = TestClient(app, base_url="http://localhost", headers=headers)
        assert outsider_browser.post("/api/auth/accept", json={
            "token": outsider_invite["token"], "password": "secure password", "display_name": "Outsider",
        }).status_code == 200
        assert outsider_browser.post("/api/auth/login", json={
            "email": "outsider@example.com", "password": "secure password",
        }).status_code == 200
        outsider = outsider_browser.get("/api/auth/me").json()["user"]["id"]
        assert outsider_browser.get(review_url).status_code == 404
        hosted = create_server(ScopedStore(store), hosted=True)
        assert _call_as(hosted, identity_db, bob, "project_review", name="led-circuit")["revision"]
        with pytest.raises(Exception, match="project|not found"):
            _call_as(hosted, identity_db, outsider, "project_review", name="led-circuit")
        assert browser.get("/api/system-notes").json()["text"] == ""
        assert bob_browser.get("/api/system-notes").json()["text"] == ""
        assert browser.post("/api/system-notes", json={"text": "person", "version": 0}).status_code == 403
        saved = browser.post("/api/system-notes", json={"text": "person", "version": 0}, headers=headers).json()
        assert saved["writer"] == {"kind": "person", "client": None}
        agents = {}
        for user in (alice, bob):
            token = access_token(identity_db, user)
            agents[user] = TestClient(app, base_url="http://localhost", headers={"Authorization": f"Bearer {token}"})

        def call(user, name, arguments):
            response = agents[user].post("/mcp", headers={"Accept": "application/json, text/event-stream"}, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            })
            return json.loads(response.json()["result"]["content"][0]["text"])

        assert call(alice, "system_notes", {})["text"] == "person"
        bob_empty = bob_browser.get("/api/system-notes").json()
        assert bob_empty["text"] == "" and bob_empty["versions"] == []
        assert bob_browser.get("/api/system-notes/versions/1").status_code == 404
        bob_agent = call(bob, "system_notes", {})
        assert bob_agent["text"] == "" and "versions" not in bob_agent
        assert bob_browser.post("/api/system-notes", json={"text": "bob", "version": 0}).status_code == 200
        mismatch = {"X-Trace-Account": alice}
        for path in ("/api/system-notes", "/api/system-notes/versions/1"):
            response = bob_browser.get(path, headers=mismatch)
            assert response.status_code == 401
            assert response.json() == {"detail": "Sign in to Trace in the browser. Agents use the MCP tools instead, which need no key."}
        response = bob_browser.post("/api/system-notes", headers=mismatch, json={"text": "wrong", "version": 1})
        assert response.status_code == 401
        assert bob_browser.get("/api/system-notes").json()["text"] == "bob"
        correct = {"X-Trace-Account": bob}
        assert bob_browser.get("/api/system-notes", headers=correct).status_code == 200
        assert bob_browser.get("/api/system-notes/versions/1", headers=correct).status_code == 200
        assert bob_browser.post("/api/system-notes", headers=correct, json={"text": "bob", "version": 1}).status_code == 200
        assert call(bob, "system_notes", {})["text"] == "bob"
        changed = call(bob, "system_notes_save", {"version": 1, "text": "bob agent"})
        assert changed["writer"] == {"kind": "agent", "client": "Agent App"}
        assert bob_browser.get("/api/system-notes").json()["text"] == "bob agent"
        assert browser.get("/api/system-notes").json()["text"] == "person"
        assert browser.get("/api/system-notes/versions/1").json()["text"] == "person"
        changed = call(alice, "system_notes_save", {"version": 1, "text": "alice agent"})
        assert changed["writer"] == {"kind": "agent", "client": "Agent App"}
        assert browser.get("/api/system-notes").json()["text"] == "alice agent"
        assert bob_browser.get("/api/system-notes").json()["text"] == "bob agent"
    assert system_notes.read(store)["text"] == "workspace"


def test_system_notes_tools_run_in_worker_with_principal(tmp_path, monkeypatch):
    import threading

    from tracecad import mcp_server
    from tracecad.identity.context import current

    seen = []
    for name in ("for_agents", "save"):
        original = getattr(mcp_server.own_notes, name)

        def record(*args, _original=original, **kwargs):
            seen.append((threading.current_thread().name, current().user_id))
            return _original(*args, **kwargs)

        monkeypatch.setattr(mcp_server.own_notes, name, record)
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)
    user = "a" * 32
    _call_as(server, "", user, "system_notes")
    _call_as(server, "", user, "system_notes_save", version=0, text="diodes")
    assert len(seen) == 2
    assert all(principal == user and thread != threading.current_thread().name for thread, principal in seen)


def test_system_notes_prompts_over_hosted_http(tmp_path):
    from tracecad.system_notes_guide import ADD_PARTS_PROMPT, SETUP_PROMPT

    app = create_app(Store(tmp_path), "shared")
    headers = {"Authorization": "Bearer shared", "Accept": "application/json, text/event-stream"}
    with TestClient(app, base_url="http://localhost") as client:
        def request(method, params):
            response = client.post("/mcp", headers=headers,
                                   json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            return response.json()["result"]

        names = {prompt["name"] for prompt in request("prompts/list", {})["prompts"]}
        assert {"system_notes_setup", "system_notes_add_parts"} <= names
        for name, text in (("system_notes_setup", SETUP_PROMPT), ("system_notes_add_parts", ADD_PARTS_PROMPT)):
            assert request("prompts/get", {"name": name})["messages"][0]["content"]["text"] == text


def test_invalid_system_notes_edit_over_mcp(tmp_path):
    store = Store(tmp_path)
    system_notes.save(store, "diodes", 0, agent=False)
    app = create_app(store, "shared")
    with TestClient(app, base_url="http://localhost") as client:
        response = client.post("/mcp", headers={"Authorization": "Bearer shared",
                                                "Accept": "application/json, text/event-stream"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "system_notes_save",
                       "arguments": {"version": 1, "edits": [{"find": "diodes", "extra": "x"}]}},
        })
        assert response.json()["result"]["isError"]
    assert system_notes.read(store)["text"] == "diodes"
    assert system_notes.read(store)["version"] == 1


def test_real_note_requests_use_channel_and_token_identity(identity_db, tmp_path, monkeypatch):
    from mcp_sign_in import access_token

    from tracecad.identity.auth import bootstrap

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    user_id = bootstrap(identity_db, "owner@example.com", "secure password", "Owner")
    app = create_app(Store(tmp_path), None, identity_db=identity_db)
    with TestClient(app, base_url="http://localhost") as browser:
        headers = {"X-Trace-Request": "1"}
        assert browser.post("/api/auth/login", json={"email": "owner@example.com", "password": "secure password"},
                            headers=headers).status_code == 200
        assert browser.post("/api/snapshots", json={"design": example("led-circuit"), "expected": None},
                            headers=headers).status_code == 200
        token = access_token(identity_db, user_id)
        base = "/api/projects/led-circuit/notes"
        person = browser.post(base, json={"text": "person"}, headers=headers).json()
        assert person["author"]["kind"] == "person"
        assert person["author"]["client"] is None
        agent = TestClient(app, base_url="http://localhost", headers={"Authorization": f"Bearer {token}"})
        assert agent.post(base, json={"text": "HTTP agent"}).status_code == 401
        response = agent.post("/mcp", headers={"Accept": "application/json, text/event-stream"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "project_note", "arguments": {"name": "led-circuit", "text": "MCP agent"}},
        })
        assert response.status_code == 200
        assert not response.json()["result"].get("isError"), response.json()
        result = json.loads(response.json()["result"]["content"][0]["text"])
        assert result["author"]["kind"] == "agent"
        assert result["author"]["client"] == "Agent App"
    raw = Store(tmp_path / "shared")
    raw.save(example("led-circuit"), None)
    with TestClient(create_app(raw, "shared"), base_url="http://localhost",
                    headers={"Authorization": "Bearer shared"}) as client:
        person = client.post("/api/projects/led-circuit/notes", json={"text": "person"}).json()
        assert person["author"]["kind"] == "person"
        response = client.post("/mcp", headers={"Accept": "application/json, text/event-stream"}, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "project_note", "arguments": {"name": "led-circuit", "text": "agent"}},
        })
        assert response.status_code == 200
        assert not response.json()["result"].get("isError"), response.json()
        result = json.loads(response.json()["result"]["content"][0]["text"])
        assert result["author"]["kind"] == "agent"


def test_hosted_firmware_upload_limits(tmp_path):
    class FirmwareStore:
        root = tmp_path
        def inspect(self, name, revision=None):
            return {"revision": "a" * 32, "design": {"name": name, "components": [
                {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "signal"}}
            ]}}

        def evidence_dir(self, name):
            return tmp_path / "firmware-evidence"

        @contextmanager
        def firmware_write(self, name, expected, capability):
            yield self.inspect(name)["design"]

    app = create_app(FirmwareStore(), "secret")
    headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer secret"}
    image = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "firmware_register", "arguments": {
                   "name": "demo", "expected": "a" * 32, "ref": "U1", "flash_b64": image}}}
    with TestClient(app, base_url="http://localhost") as client:
        response = client.post("/mcp", json=request, headers=headers)
        assert response.status_code == 200
        assert not response.json()["result"].get("isError", False)
        request["params"]["name"] = "project_inspect"
        assert client.post("/mcp", json=request, headers=headers).status_code == 413
        board = {**request, "params": {"name": "pcb_edit_check", "arguments": {
            "name": "demo", "expected": "b" * 32, "board": "(kicad_pcb)" + " " * (4 * 1024 * 1024)}}}
        response = client.post("/mcp", json=board, headers=headers)
        assert response.status_code == 200
        assert "revision conflict" in response.text
        request["params"]["name"] = "firmware_build"
        assert client.post("/mcp", json=request, headers=headers).status_code == 200
        duplicate = json.dumps(request).replace(
            '"name": "firmware_build"', '"name": "firmware_build", "name": "project_inspect"', 1
        )
        assert client.post("/mcp", content=duplicate, headers=headers).status_code == 413
        assert client.post("/mcp", json=[request], headers=headers).status_code == 413
        request["params"]["arguments"]["flash_b64"] = "x" * (8 * 1024 * 1024)
        assert client.post("/mcp", json=request, headers=headers).status_code == 413


def test_hosted_limits_chunked_requests_without_content_length(tmp_path):
    app = create_app(Store(tmp_path), "secret")

    async def run():
        async def chunks():
            yield b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"project_inspect","arguments":{"x":"'
            yield b"x" * (4 * 1024 * 1024)
            yield b'"}}}'

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client,
        ):
            response = await client.post("/mcp", content=chunks(), headers={
                "Authorization": "Bearer secret", "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            })
            assert response.status_code == 413

    anyio.run(run)


@pytest.mark.parametrize(("extra", "status"), [(0, 200), (1, 413)])
def test_chunked_firmware_upload_at_size_limit(extra, status):
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "firmware_register", "arguments": {
                   "name": "demo", "expected": "a" * 32, "ref": "U1", "flash_b64": "AAAA"}}}
    body = json.dumps(request).encode().ljust(8 * 1024 * 1024 + extra)
    received = []

    async def receiver(scope, receive, send):
        received.append(await Request(scope, receive).body())
        await Response()(scope, receive, send)

    async def run():
        async def chunks():
            yield body[:-1]
            yield body[-1:]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=FirmwareUploadLimit(receiver)), base_url="http://localhost"
        ) as client:
            response = await client.post("/mcp", content=chunks())
        assert "content-length" not in response.request.headers
        assert response.status_code == status
        assert received == ([body] if extra == 0 else [])

    anyio.run(run)


def test_hosted_mcp_rejects_eight_mib_raw_flash(tmp_path):
    app = create_app(Store(tmp_path), "secret")
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "firmware_register", "arguments": {
                   "name": "demo", "expected": "a" * 32, "ref": "U1",
                   "flash_b64": base64.b64encode(b"x" * (8 * 1024 * 1024)).decode()}}}
    with TestClient(app, base_url="http://localhost") as client:
        response = client.post("/mcp", json=request, headers={
            "Accept": "application/json, text/event-stream", "Authorization": "Bearer secret",
        })
    assert response.status_code == 413


def _tool_names(server) -> set[str]:
    return {tool.name for tool in anyio.run(server.list_tools)}


def test_hosted_exposes_exactly_the_registered_capability_map(tmp_path):
    names = _tool_names(create_server(ScopedStore(Store(tmp_path)), hosted=True))
    assert names == set(HOSTED_TOOLS)


def test_component_lookup_threads_keep_hosted_principal(tmp_path, monkeypatch):
    import threading

    from tracecad import mcp_server
    from tracecad.identity.context import current

    calls = []

    class FakeLookup:
        def find(self, part, limit, user):
            calls.append((user, current().user_id, threading.current_thread().name))
            return {"matches": [], "status": "not_found"}

    monkeypatch.setattr(mcp_server, "create_lookup", FakeLookup)
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)
    with pytest.raises(Exception, match="Sign in required"):
        _call_as(server, "", None, "component_lookup", part="TEST123")
    for user in ("alice", "bob"):
        result = _call_as(server, "", user, "component_lookup", part="TEST123")
        assert user not in json.dumps(result)
    assert [(user, principal) for user, principal, _ in calls] == [("alice", "alice"), ("bob", "bob")]
    assert all(name != threading.current_thread().name for _, _, name in calls)


@pytest.mark.parametrize("tool", ["project_inspect", "project_notes", "project_note", "project_note_remove"])
def test_notes_tools_run_in_worker_with_principal(tmp_path, monkeypatch, tool):
    import threading

    from tracecad import mcp_server
    from tracecad.identity.context import current

    seen = []

    def record(*args, **kwargs):
        seen.append((threading.current_thread().name, current().user_id))
        return {}

    store = Store(tmp_path)
    monkeypatch.setattr(store, "inspect", record)
    monkeypatch.setattr(mcp_server.notes, "summary", record)
    monkeypatch.setattr(mcp_server.notes, "read", record)
    monkeypatch.setattr(mcp_server.notes, "add", record)
    monkeypatch.setattr(mcp_server.notes, "remove", record)
    server = create_server(store, hosted=True)
    args = {"name": "demo"}
    if tool == "project_note":
        args["text"] = "note"
    if tool == "project_note_remove":
        args.update(id="a" * 32, version=1)
    _call_as(server, "", "alice", tool, **args)
    assert seen and all(user == "alice" and thread != threading.current_thread().name for thread, user in seen)


def test_unlisted_hosted_tools_are_denied_by_default():
    with pytest.raises(PermissionError):
        authorize_call("not_a_tool", {})


def test_local_and_hosted_servers_offer_the_same_tools(tmp_path):
    assert _tool_names(create_server(Store(tmp_path))) == _tool_names(create_server(Store(tmp_path), hosted=True))


def _user(dsn: str, email: str) -> str:
    from tracecad.identity.db import connect, now, uid

    user_id = uid()
    timestamp = now()
    with connect(dsn, write=True) as conn:
        conn.execute(
            """INSERT INTO users (id, email, email_normalized, display_name, password_hash, site_role,
                                  status, created_at, updated_at)
               VALUES (%s, %s, %s, %s, 'x', 'member', 'active', %s, %s)""",
            (user_id, email, email, email, timestamp, timestamp),
        )
    return user_id


def _call_as(server, dsn: str, user_id: str | None, tool: str, **arguments):
    async def invoke():
        if user_id is None:
            return await server.call_tool(tool, arguments)
        with bind(Principal(db=dsn, user_id=user_id, site_role="member", source="mcp")):
            return await server.call_tool(tool, arguments)

    result = anyio.run(invoke)
    if isinstance(result, tuple):
        structured = result[1]
        return structured.get("result", structured)
    if isinstance(result, dict):
        return result
    return json.loads(result[0].text)


def test_job_retry_redacts_storage_errors(tmp_path, monkeypatch, caplog):
    import logging

    from tracecad.jobs import Jobs

    def fail(*args):
        raise OSError("/secret/host/path/job.json")

    monkeypatch.setattr(Jobs, "get", fail)
    caplog.set_level(logging.DEBUG)
    server = create_server(Store(tmp_path), hosted=True)
    with pytest.raises(Exception, match="Retry failed due to a storage error") as error:
        _call_as(server, "", None, "job_retry", name="project", job_id="a" * 32)
    assert "/secret/host/path" not in str(error.value)
    assert "/secret/host/path" not in caplog.text


def test_job_retry_guard_uses_write_capability(tmp_path, monkeypatch):
    from tracecad.identity import tool_policy

    role = {"value": "viewer"}

    def authorize(name, capability):
        assert name == "amplifier" and capability == "write"
        if role["value"] == "viewer":
            raise PermissionError("denied")

    monkeypatch.setattr(tool_policy, "authorize", authorize)
    assert "job_retry" in _tool_names(create_server(Store(tmp_path), hosted=True))
    assert tool_policy.HOSTED_TOOLS["job_retry"] == "write"
    with pytest.raises(PermissionError):
        tool_policy.authorize_call("job_retry", {"name": "amplifier"})
    for role["value"] in ("editor", "owner"):
        tool_policy.authorize_call("job_retry", {"name": "amplifier"})


def test_job_retry_hosted_permissions(identity_db, tmp_path):
    from tracecad.identity import tool_policy
    from tracecad.identity.db import connect, now

    users = {role: _user(identity_db, f"{role}@retry.example") for role in ("owner", "editor", "viewer")}
    raw = Store(tmp_path)
    server = create_server(ScopedStore(raw), hosted=True)
    assert "job_retry" in _tool_names(server)
    assert tool_policy.HOSTED_TOOLS["job_retry"] == "write"
    revision = _call_as(server, identity_db, users["owner"], "project_create", design=example("amplifier"))["revision"]
    with connect(identity_db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug = %s", ("amplifier",)).fetchone()["id"]
        for role in ("viewer", "editor"):
            conn.execute(
                """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (project_id, users[role], role, users["owner"], now(), now()),
            )
    identifier = "a" * 32
    directory = raw.job_dir("amplifier", identifier)
    directory.mkdir(parents=True)
    old = {"id": identifier, "revision": revision, "kind": "preview", "status": "failed",
           "termination": {"kind": "memory", "transient": True}}
    (directory / "job.json").write_text(json.dumps(old))
    args = {"name": "amplifier", "job_id": identifier}
    with pytest.raises(Exception, match="insufficient project permissions"):
        _call_as(server, identity_db, users["viewer"], "job_retry", **args)
    for role in ("editor", "owner"):
        retry = _call_as(server, identity_db, users[role], "job_retry", **args)
        assert retry["status"] == "queued" and retry["id"] != identifier
    assert json.loads((directory / "job.json").read_text()) == old
    (directory / "job.json").write_text(json.dumps({**old, "termination": {"transient": False}}))
    with pytest.raises(Exception, match="transient"):
        _call_as(server, identity_db, users["editor"], "job_retry", **args)


def test_hosted_calls_are_isolated_by_request_principal(identity_db, tmp_path):
    alice = _user(identity_db, "alice@example.test")
    bob = _user(identity_db, "bob@example.test")
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)
    design = {**example("led-circuit"), "name": "alpha"}

    _call_as(server, identity_db, alice, "project_create", design=design)

    alice_names = {item["name"] for item in _call_as(server, identity_db, alice, "project_list")}
    bob_names = {item["name"] for item in _call_as(server, identity_db, bob, "project_list")}
    assert "alpha" in alice_names
    assert "alpha" not in bob_names
    with pytest.raises(Exception, match="alpha"):
        _call_as(server, identity_db, bob, "project_inspect", name="alpha")
    with pytest.raises(Exception, match="alpha"):
        _call_as(server, identity_db, bob, "project_create", design=design)
    with pytest.raises(Exception, match="Sign in required"):
        _call_as(server, identity_db, None, "project_list")


def test_route_candidates_share_hosted_job_quota_and_revision_ownership(identity_db, tmp_path, monkeypatch):
    from tracecad.identity.db import connect
    from tracecad.jobs import Jobs

    owner = _user(identity_db, "owner@example.test")
    other = _user(identity_db, "other@example.test")
    library = tmp_path / "X.pretty"
    library.mkdir()
    (library / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    store = Store(tmp_path)
    server = create_server(ScopedStore(store), hosted=True)
    pad = {"ref": "J1", "value": "Test", "footprint": "X:Y", "x": 5, "y": 5, "pins": {"1": "A"}}
    head = _call_as(server, identity_db, owner, "project_create", design={
        "name": "test", "width": 20, "height": 20, "layers": 4, "components": [pad],
    })
    request = {"name": "test", "expected": head["revision"], "upsert": [dict(pad, ref="J2", x=10)],
               "remove": [], "routing": {"segments": [["A", 5, 5, 10, 5, "F.Cu"]], "vias": []}}
    with pytest.raises(Exception, match="test"):
        _call_as(server, identity_db, other, "pcb_route_check", **request)
    job = _call_as(server, identity_db, owner, "pcb_route_check", **request)
    _call_as(server, identity_db, owner, "pcb_validate", name="test")
    with pytest.raises(Exception, match="too many pending"):
        _call_as(server, identity_db, owner, "pcb_route_check", **request)
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: {"status": "ready", "findings": []})
    jobs = Jobs(store)
    assert jobs.run_once() and jobs.run_once()
    _call_as(server, identity_db, owner, "pcb_validate", name="test")
    apply = {"name": "test", "expected": head["revision"], "id": job["id"]}
    with pytest.raises(Exception, match="test"):
        _call_as(server, identity_db, other, "pcb_route_apply", **apply)
    saved = _call_as(server, identity_db, owner, "pcb_route_apply", **apply)
    with connect(identity_db) as conn:
        assert conn.execute("SELECT status FROM job_usage WHERE job_id = %s", (job["id"],)).fetchone()["status"] == "ready"
        author = conn.execute("SELECT user_id, source FROM revision_authors WHERE revision_id = %s",
                              (saved["revision"],)).fetchone()
    assert author == {"user_id": owner, "source": "mcp"}


def test_project_archive_requires_owner_and_records_mcp_audit(identity_db, tmp_path):
    from tracecad.identity.db import connect, now

    owner = _user(identity_db, "owner@example.test")
    editor = _user(identity_db, "editor@example.test")
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)
    _call_as(server, identity_db, owner, "project_create", design=example("led-circuit"))
    with connect(identity_db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug = %s", ("led-circuit",)).fetchone()["id"]
        conn.execute("""INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
                        VALUES (%s, %s, %s, %s, %s, %s)""",
                     (project_id, editor, "editor", owner, now(), now()))
    with pytest.raises(Exception, match="insufficient project permissions"):
        _call_as(server, identity_db, editor, "project_archive", name="led-circuit")
    assert _call_as(server, identity_db, owner, "project_archive", name="led-circuit") == {}
    assert not _call_as(server, identity_db, owner, "project_list")
    with connect(identity_db) as conn:
        project = conn.execute("SELECT state, archived_at FROM projects WHERE id = %s", (project_id,)).fetchone()
        event = conn.execute("SELECT actor_user_id, source FROM audit_events WHERE project_id = %s AND action = %s",
                             (project_id, "project.archive")).fetchone()
    assert project["state"] == "archived" and project["archived_at"] is not None
    assert event == {"actor_user_id": owner, "source": "mcp"}


def test_project_archive_requires_account_store_for_discovery(tmp_path):
    assert "project_archive" not in _tool_names(create_server(Store(tmp_path)))


def test_project_inspect_shows_each_account_its_system_notes(identity_db, tmp_path):
    from tracecad.system_notes_guide import OFFER

    alice = _user(identity_db, "notes-state-alice@example.test")
    bob = _user(identity_db, "notes-state-bob@example.test")
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)
    _call_as(server, identity_db, alice, "project_create", design={**example("led-circuit"), "name": "epsilon"})
    _call_as(server, identity_db, bob, "project_create", design={**example("led-circuit"), "name": "zeta"})
    _call_as(server, identity_db, alice, "system_notes_save", version=0, text="diodes")

    assert _call_as(server, identity_db, alice, "project_inspect", name="epsilon")["system_notes"] == {"version": 1}
    assert _call_as(server, identity_db, bob, "project_inspect", name="zeta")["system_notes"] == {
        "version": 0, "next_step": OFFER}


def test_layout_tools_enforce_project_access(identity_db, tmp_path, monkeypatch):
    from tracecad.identity.accounting import PENDING_JOBS
    from tracecad.identity.db import connect, now

    library = tmp_path / "X.pretty"
    library.mkdir()
    (library / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    owner = _user(identity_db, "layout-owner@example.test")
    viewer = _user(identity_db, "layout-viewer@example.test")
    outsider = _user(identity_db, "layout-outsider@example.test")
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)
    revision = _call_as(server, identity_db, owner, "project_create",
                        design={"name": "layout", "width": 20, "height": 20, "layers": 4,
                                "components": [{"ref": "J1", "value": "Test", "footprint": "X:Y",
                                                "x": 5, "y": 5, "pins": {"1": "A"}}]})["revision"]
    with connect(identity_db, write=True) as conn:
        project = conn.execute("SELECT id FROM projects WHERE slug = %s", ("layout",)).fetchone()
        conn.execute(
            """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
               VALUES (%s, %s, 'viewer', %s, %s, %s)""",
            (project["id"], viewer, owner, now(), now()),
        )
    with monkeypatch.context() as blocked_store:
        def fail_store(*args, **kwargs):
            pytest.fail("Unauthorized request reached the store")

        blocked_store.setattr(ScopedStore, "inspect", fail_store)
        blocked_store.setattr(ScopedStore, "save", fail_store)
        for tool, arguments in (("pcb_geometry", {}), ("pcb_route_export", {}),
                                ("pcb_board", {"expected": revision, "width": 30})):
            errors = []
            for name in ("layout", "missing"):
                with pytest.raises(ToolError) as error:
                    _call_as(server, identity_db, outsider, tool, name=name, **arguments)
                errors.append(str(error.value).replace(name, "<name>"))
            assert errors[0] == errors[1]
        with pytest.raises(ToolError, match="insufficient project permissions"):
            _call_as(server, identity_db, viewer, "pcb_board", name="layout", expected=revision, width=30)
    assert _call_as(server, identity_db, viewer, "pcb_geometry", name="layout")["revision"] == revision
    assert _call_as(server, identity_db, viewer, "pcb_route_export", name="layout")["revision"] == revision
    assert _call_as(server, identity_db, viewer, "pcb_capabilities")["pending_jobs"] == {
        "limit": PENDING_JOBS, "per": "account"}


def test_viewer_reads_but_cannot_write(identity_db, tmp_path):
    from tracecad.identity.db import connect, now

    alice = _user(identity_db, "alice2@example.test")
    viewer = _user(identity_db, "viewer@example.test")
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)
    revision = _call_as(server, identity_db, alice, "project_create",
                        design={**example("led-circuit"), "name": "beta"})["revision"]
    with connect(identity_db, write=True) as conn:
        project = conn.execute("SELECT id FROM projects WHERE slug = %s", ("beta",)).fetchone()
        conn.execute(
            """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
               VALUES (%s, %s, 'viewer', %s, %s, %s)""",
            (project["id"], viewer, alice, now(), now()),
        )
    assert _call_as(server, identity_db, viewer, "project_inspect", name="beta")["revision"] == revision
    assert _call_as(server, identity_db, viewer, "project_review", name="beta")["revision"] == revision
    with pytest.raises(Exception, match="insufficient project permissions"):
        _call_as(server, identity_db, viewer, "schematic_apply", name="beta", expected=revision,
                 upsert=[], remove=[])
    with pytest.raises(Exception, match="insufficient project permissions"):
        _call_as(server, identity_db, viewer, "pcb_silkscreen", name="beta", expected=revision, texts=[])


def test_diagnostic_suites_real_hosted_permissions(identity_db, tmp_path, monkeypatch):
    from tracecad.identity.auth import hash_password
    from tracecad.identity.db import connect, now
    from tracecad.sim import tools

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    users = {role: _user(identity_db, f"{role}@suite.example") for role in ("owner", "viewer", "editor", "outsider")}
    raw = Store(tmp_path)
    server = create_server(ScopedStore(raw), hosted=True)
    revision = _call_as(server, identity_db, users["owner"], "project_create", design=example("amplifier"))["revision"]
    with connect(identity_db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug = %s", ("amplifier",)).fetchone()["id"]
        for role in ("viewer", "editor"):
            conn.execute(
                """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (project_id, users[role], role, users["owner"], now(), now()),
            )
        encoded = hash_password("secure password")
        for user in users.values():
            conn.execute("UPDATE users SET password_hash=%s WHERE id=%s", (encoded, user))

    app = create_app(raw, None, identity_db=identity_db)
    browsers = {}
    for role in ("viewer", "editor", "outsider"):
        browser = TestClient(app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
        assert browser.post("/api/auth/login", json={"email": f"{role}@suite.example",
                                                     "password": "secure password"}).status_code == 200
        browsers[role] = browser
    url = f"/api/projects/amplifier/revisions/{revision}/diagnostic-suite"
    args = {"name": "amplifier", "revision": revision}
    spec = {"testbenches": [{"id": "diagnostic", "analysis": "op"}]}
    viewer, editor, outsider = users["viewer"], users["editor"], users["outsider"]
    assert _call_as(server, identity_db, viewer, "diagnostic_suite_read", **args)["digest"] is None
    assert _call_as(server, identity_db, viewer, "diagnostic_suite_history", **args) == []
    assert browsers["viewer"].get(url).status_code == 200
    assert browsers["viewer"].get(url + "/history").status_code == 200
    actions = [
        ("diagnostic_suite_apply", {"spec": spec}, "put", "", {"spec": spec}),
        ("diagnostic_suite_copy", {"from_revision": revision}, "post", "/copy", {"from_revision": revision}),
        ("diagnostic_suite_restore", {"target_digest": "f" * 64}, "post", "/restore", {"target_digest": "f" * 64}),
    ]
    for tool, inputs, method, suffix, body in actions:
        with pytest.raises(Exception, match="insufficient project permissions"):
            _call_as(server, identity_db, viewer, tool, **args, **inputs)
        assert getattr(browsers["viewer"], method)(url + suffix, json=body).status_code == 403
    for tool in ("diagnostic_suite_read", "diagnostic_suite_history"):
        with pytest.raises(Exception, match="amplifier"):
            _call_as(server, identity_db, outsider, tool, **args)
    for tool, inputs, method, suffix, body in actions:
        with pytest.raises(Exception, match="amplifier"):
            _call_as(server, identity_db, outsider, tool, **args, **inputs)
        response = getattr(browsers["outsider"], method)(url + suffix, json=body)
        assert response.status_code == 404 and response.json() == {"detail": "Not found"}
    for suffix in ("", "/history"):
        response = browsers["outsider"].get(url + suffix)
        assert response.status_code == 404 and response.json() == {"detail": "Not found"}
    summary = tools.persist_submission(raw, "amplifier", revision, {}, {"traces": [], "x": []})
    denied = browsers["outsider"].get(f"/api/projects/amplifier/lab/results/{summary['id']}/fields")
    assert denied.status_code == 404 and denied.json() == {"detail": "Not found"}

    saved = _call_as(server, identity_db, editor, "diagnostic_suite_apply", **args, spec=spec)
    restored = _call_as(server, identity_db, editor, "diagnostic_suite_restore", **args,
                        target_digest=saved["digest"], expected_digest=saved["digest"])
    copied = _call_as(server, identity_db, editor, "diagnostic_suite_copy", **args,
                      from_revision=revision, expected_digest=restored["digest"])
    response = browsers["editor"].put(url, json={"spec": spec, "expected_digest": copied["digest"]})
    assert response.status_code == 200
    digest = response.json()["digest"]
    response = browsers["editor"].post(url + "/restore", json={"target_digest": digest, "expected_digest": digest})
    assert response.status_code == 200
    response = browsers["editor"].post(url + "/copy", json={
        "from_revision": revision, "expected_digest": response.json()["digest"]})
    assert response.status_code == 200


def test_notes_hosted_permissions_and_attribution(identity_db, tmp_path):
    from tracecad.identity.db import connect, now

    owner = _user(identity_db, "notes-owner@example.test")
    viewer = _user(identity_db, "notes-viewer@example.test")
    outsider = _user(identity_db, "notes-outsider@example.test")
    server = create_server(ScopedStore(Store(tmp_path)), hosted=True)
    name = "handoff-board"
    _call_as(server, identity_db, owner, "project_create", design={**example("led-circuit"), "name": name})
    with connect(identity_db, write=True) as conn:
        project = conn.execute("SELECT id FROM projects WHERE slug = %s", (name,)).fetchone()
        conn.execute(
            """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
               VALUES (%s, %s, 'viewer', %s, %s, %s)""",
            (project["id"], viewer, owner, now(), now()),
        )

    async def add():
        with bind(Principal(db=identity_db, user_id=owner, site_role="member", source="mcp", client="OpenCode")):
            return await server.call_tool("project_note", {"name": name, "text": "handoff"})

    result = anyio.run(add)
    note = result[1] if isinstance(result, tuple) else json.loads(result[0].text)
    note = note.get("result", note)
    assert note["author"] == {"kind": "agent", "client": "OpenCode", "name": "notes-owner@example.test", "mine": True}
    seen = _call_as(server, identity_db, viewer, "project_notes", name=name)["notes"][0]
    assert seen["author"] == {**note["author"], "mine": False}
    calls = (("project_notes", {}), ("project_note", {"text": "no"}),
             ("project_note_remove", {"id": note["id"], "version": 1}))
    for tool, args in calls[1:]:
        with pytest.raises(Exception, match="insufficient project permissions"):
            _call_as(server, identity_db, viewer, tool, name=name, **args)
        assert _call_as(server, identity_db, viewer, "project_notes", name=name)["notes"] == [seen]
    for tool, args in calls:
        with pytest.raises(Exception, match=f": {name}$"):
            _call_as(server, identity_db, outsider, tool, name=name, **args)


def test_simulation_actions_are_metered_exactly_once(tmp_path, monkeypatch):
    from tracecad import lab
    from tracecad.lab_runs import running

    events = []
    monkeypatch.setattr(running, "open_usage", lambda name, kind: events.append((name, kind)))
    monkeypatch.setattr(lab, "_analyze", lambda *_: {"status": "simulated", "settings": {}})
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    server = create_server(store)

    _call_as(server, "", None, "simulation_submit", name="led-circuit", settings={"bench": "b"})
    _call_as(server, "", None, "simulation_run", name="led-circuit", settings={"bench": "b"})
    _call_as(server, "", None, "simulation_run", name="led-circuit")
    _call_as(server, "", None, "lab_run", name="led-circuit", revision=revision, settings={})
    assert events == [("led-circuit", kind) for kind in ("simulation", "simulation", "simulation", "lab")]


MIB = 1024 * 1024
UPLOAD_PROJECT = "garage-controller"
FLASH = b"x" * (4 * MIB)
BUILD = {
    "bootloader": b"boot",
    "partitions": struct.pack("<2sBBII16sI", b"\xaa\x50", 0, 0, 0x10000, 0x10000, b"factory", 0),
    "firmware": b"\xe9app",
}


class HostedAgent:
    """An agent of one member. Its tool calls are signed in; its uploads carry nothing but their ticket."""

    def __init__(self, client: TestClient, token: str, store: Store):
        self.client, self.token, self.store = client, token, store

    def request(self, tool: str, **arguments) -> dict:
        response = self.client.post(
            "/mcp", headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
        assert response.status_code == 200, response.text
        return response.json()["result"]

    def call(self, tool: str, **arguments):
        result = self.request(tool, **arguments)
        assert not result.get("isError"), result
        return json.loads(result["content"][0]["text"])

    def error(self, tool: str, **arguments) -> str:
        result = self.request(tool, **arguments)
        assert result.get("isError"), result
        return result["content"][0]["text"]

    def create(self, mpn: str | None = None) -> str:
        design = example(UPLOAD_PROJECT)
        if mpn:
            chip = next(part for part in design["components"] if part["ref"] == "U1")
            chip["mpn"] = mpn
        return self.call("project_create", design=design)["revision"]

    def prepare(self, revision: str, **files: bytes) -> dict:
        return self.call("firmware_upload_prepare", **_announced(revision, **files))

    def put(self, prepared: dict, content: bytes):
        return self.client.put(prepared["upload_url"], content=content, headers=prepared["headers"])

    def assignments(self, revision: str) -> dict:
        return self.call("firmware_capabilities", name=UPLOAD_PROJECT, revision=revision)["assignments"]


def _announced(revision: str, **files: bytes) -> dict:
    sizes = {f"{name}_bytes": len(data) for name, data in files.items()}
    digests = {f"{name}_sha256": hashlib.sha256(data).hexdigest() for name, data in files.items()}
    return {"name": UPLOAD_PROJECT, "expected": revision, "ref": "U1", **sizes, **digests}


@pytest.fixture
def upload_server(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    monkeypatch.setattr(upload_tickets, "_PENDING", {})
    return Store(tmp_path)


@pytest.fixture
def account_agent(identity_db, upload_server):
    from mcp_sign_in import access_token

    token = access_token(identity_db, _user(identity_db, "owner@example.test"))
    with TestClient(create_app(upload_server, None, identity_db=identity_db), base_url="http://localhost") as client:
        yield HostedAgent(client, token, upload_server)


@pytest.fixture
def token_agent(upload_server):
    with TestClient(create_app(upload_server, "secret"), base_url="http://localhost") as client:
        yield HostedAgent(client, "secret", upload_server)


@pytest.fixture(params=["token_agent", "account_agent"])
def agent(request):
    return request.getfixturevalue(request.param)


def _member_agent(owner: HostedAgent, dsn: str, role: str) -> HostedAgent:
    """The agent of another account, which has this role in every project there is."""
    from mcp_sign_in import access_token

    from tracecad.identity.db import connect, now

    user_id = _user(dsn, f"{role}@example.test")
    with connect(dsn, write=True) as conn:
        conn.execute("""INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
                        SELECT id, %s, %s, owner_id, %s, %s FROM projects""", (user_id, role, now(), now()))
    return HostedAgent(owner.client, access_token(dsn, user_id), owner.store)


def test_build_files_prepared_over_mcp_are_uploaded_and_assigned(agent):
    revision = agent.create()
    prepared = agent.prepare(revision, **BUILD)
    assert [part["name"] for part in prepared["parts"]] == list(BUILD)
    assert agent.assignments(revision) == {}
    response = agent.put(prepared, b"".join(BUILD.values()))
    assert response.status_code == 200, response.text
    image = response.json()["image"]
    assert agent.assignments(revision)["U1"]["image"] == image
    flash = read_image(agent.store.evidence_dir(UPLOAD_PROJECT).parent / "firmware-lab", image)
    assert len(flash) == 4 * MIB
    assert flash[0x10000:0x10000 + len(BUILD["firmware"])] == BUILD["firmware"]


@pytest.mark.parametrize("size", [8, 16])
def test_raw_images_too_large_for_mcp_are_uploaded_and_assigned(agent, size):
    revision = agent.create(f"ESP32-WROOM-32E-N{size}")
    flash = b"x" * (size * MIB)
    response = agent.put(agent.prepare(revision, flash=flash), flash)
    assert response.status_code == 200, response.text
    assert response.json()["image"] == hashlib.sha256(flash).hexdigest()
    assert agent.assignments(revision)["U1"]["image"] == response.json()["image"]


def test_upload_of_a_stale_revision_is_refused_before_the_transfer(agent):
    agent.create()
    assert "revision conflict" in agent.error("firmware_upload_prepare", **_announced("0" * 32, flash=FLASH))
    assert not upload_tickets._PENDING


def test_upload_over_the_storage_budget_is_refused_before_the_transfer(account_agent, monkeypatch):
    revision = account_agent.create()
    monkeypatch.setattr(accounting, "FIRMWARE_BUDGET_BYTES", MIB)
    message = account_agent.error("firmware_upload_prepare", **_announced(revision, flash=FLASH))
    assert "firmware storage budget reached (additional_bytes total=" in message
    assert f"image={len(FLASH)}" in message
    assert "metadata=" in message
    assert "shortfall_bytes=" in message
    assert not upload_tickets._PENDING


def test_an_upload_ticket_cannot_be_replayed(agent):
    revision = agent.create()
    prepared = agent.prepare(revision, flash=FLASH)
    assert agent.put(prepared, FLASH).status_code == 200
    before = agent.assignments(revision)
    assert agent.put(prepared, FLASH).status_code == 401
    assert agent.assignments(revision) == before


@pytest.mark.parametrize(("content", "status"), [(FLASH + b"x", 413), (b"y" * len(FLASH), 400)],
                         ids=["oversized", "digest-mismatch"])
def test_wrong_upload_keeps_the_assigned_image(agent, content, status):
    revision = agent.create()
    assert agent.put(agent.prepare(revision, **BUILD), b"".join(BUILD.values())).status_code == 200
    before = agent.assignments(revision)
    assert agent.put(agent.prepare(revision, flash=FLASH), content).status_code == status
    assert agent.assignments(revision) == before


def test_expired_upload_keeps_the_assigned_image(agent, monkeypatch):
    revision = agent.create()
    assert agent.put(agent.prepare(revision, **BUILD), b"".join(BUILD.values())).status_code == 200
    before = agent.assignments(revision)
    prepared = agent.prepare(revision, flash=FLASH)
    expires = upload_tickets._PENDING[prepared["upload_id"]].expires
    with monkeypatch.context() as patch:
        patch.setattr(upload_tickets, "now", lambda: expires)
        assert agent.put(prepared, FLASH).status_code == 401
    assert agent.assignments(revision) == before


def test_upload_needs_write_access_over_mcp(account_agent, identity_db):
    revision = account_agent.create()
    reader = _member_agent(account_agent, identity_db, "viewer")
    assert "insufficient project permissions" in reader.error(
        "firmware_upload_prepare", **_announced(revision, flash=FLASH))
    assert not upload_tickets._PENDING


def test_owner_clears_firmware_storage_of_an_archived_project_over_mcp(account_agent, identity_db):
    from test_ledger_disposal import make_run

    account_agent.create()
    ledger = ledger_for(account_agent.store, UPLOAD_PROJECT)
    run_id = make_run(ledger, "experiment", "pass", trace_bytes=10)
    editor = _member_agent(account_agent, identity_db, "editor")
    account_agent.call("project_archive", name=UPLOAD_PROJECT)
    clear = {"name": UPLOAD_PROJECT, "ids": [run_id]}

    assert UPLOAD_PROJECT in editor.error("firmware_storage_clear", **clear)
    assert [row["id"] for row in ledger.disposable()] == [run_id]
    assert account_agent.call("firmware_storage_clear", **clear)["records"] == []
    assert ledger.disposable() == []
    assert UPLOAD_PROJECT in account_agent.error("project_inspect", name=UPLOAD_PROJECT)
