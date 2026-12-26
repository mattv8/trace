import base64
import json
from contextlib import contextmanager

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from tracecad.api import create_app
from tracecad.cli import example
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


def test_real_hosted_mcp(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_REMOTE_URL", "https://remote.example")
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
                assert not {"remote_push", "remote_inspect"} & tools
                assert not (await client.call_tool("project_list", {})).isError
                preview = await client.call_tool("preview_open", {"name": "led-circuit"})
                assert preview.content[0].text == "https://trace.example/#/projects/led-circuit"

    anyio.run(run)


def test_real_note_requests_use_channel_and_token_identity(identity_db, tmp_path, monkeypatch):
    from tracecad.identity.auth import bootstrap

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    bootstrap(identity_db, "owner@example.com", "secure password", "Owner")
    app = create_app(Store(tmp_path), None, identity_db=identity_db)
    with TestClient(app, base_url="http://localhost") as browser:
        headers = {"X-Trace-Request": "1"}
        assert browser.post("/api/auth/login", json={"email": "owner@example.com", "password": "secure password"},
                            headers=headers).status_code == 200
        assert browser.post("/api/snapshots", json={"design": example("led-circuit"), "expected": None},
                            headers=headers).status_code == 200
        token = browser.post("/api/auth/tokens", json={"name": "Agent App"}, headers=headers).json()["token"]
        base = "/api/projects/led-circuit/notes"
        person = browser.post(base, json={"text": "person"}, headers=headers).json()
        assert person["author"]["kind"] == "person"
        assert person["author"]["client"] is None
        agent = TestClient(app, base_url="http://localhost", headers={"Authorization": f"Bearer {token}"})
        note = agent.post(base, json={"text": "HTTP agent"}).json()
        assert note["author"]["kind"] == "agent"
        assert note["author"]["client"] == "Agent App"
        forbidden = agent.post(base + "/" + person["id"], json={"text": "no", "version": 1})
        assert forbidden.status_code == 403
        assert forbidden.json() == {"detail": "Forbidden"}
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
    names = _tool_names(create_server(Store(tmp_path), hosted=True))
    assert names == set(HOSTED_TOOLS)
    assert not {"remote_push", "remote_inspect"} & names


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
        authorize_call("remote_push", {"name": "demo"})
    with pytest.raises(PermissionError):
        authorize_call("not_a_tool", {})


def test_local_server_keeps_full_legacy_surface(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_REMOTE_URL", "https://remote.example")
    names = _tool_names(create_server(Store(tmp_path)))
    assert {"remote_push", "remote_inspect", "project_list"} <= names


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
    with pytest.raises(Exception, match="insufficient project permissions"):
        _call_as(server, identity_db, viewer, "schematic_apply", name="beta", expected=revision,
                 upsert=[], remove=[])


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
