import json
import shutil
import threading
from pathlib import Path

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.mcp_server import create_server
from tracecad.store import Store


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in ("KICAD_CLI", "TRACE_PUBLIC_URL", "TRACE_URL", "TRACE_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: "/private/bin/kicad-cli" if name == "kicad-cli" else None)


def test_local_onboarding_is_safe_and_uncached(tmp_path):
    response = TestClient(create_app(Store(tmp_path), None), base_url="http://localhost").get("/api/onboarding")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "mode": "local", "http_mcp_enabled": False, "mcp_path": "/mcp",
        "public_url": "", "project_count": 0, "tools": {"kicad_cli": True, "ngspice": False},
    }
    assert str(tmp_path) not in response.text
    assert "/private/bin/kicad-cli" not in response.text


def test_onboarding_authentication(tmp_path):
    store = Store(tmp_path)
    client = TestClient(create_app(store, "secret-token-value"), base_url="http://localhost")
    assert client.get("/api/onboarding").status_code == 401
    assert client.get("/api/onboarding", headers={"Authorization": "Bearer wrong"}).status_code == 401
    response = client.get("/api/onboarding", headers={"Authorization": "Bearer secret-token-value"})
    assert response.status_code == 200
    assert response.json()["mode"] == "hosted"
    assert response.json()["http_mcp_enabled"] is True
    assert "secret-token-value" not in response.text
    empty = TestClient(create_app(store, ""), base_url="http://localhost")
    assert empty.get("/api/onboarding").status_code == 401
    assert empty.get("/api/onboarding", headers={"Authorization": "Bearer "}).status_code == 401


@pytest.mark.parametrize(("raw", "expected"), [
    (None, ""), ("  ", ""), ("https://trace.example/", "https://trace.example"),
    ("https://user:secret@trace.example", ""), ("https://trace.example?token=abc", ""),
    ("https://trace.example#fragment", ""), ("javascript:alert(1)", ""),
    ("https://trace.example:99999", ""), ("https://[invalid", ""),
])
def test_sanitize_base_url(raw, expected):
    from tracecad.onboarding import sanitize_base_url

    assert sanitize_base_url(raw) == expected


def test_empty_kicad_override(monkeypatch, tmp_path):
    monkeypatch.setenv("KICAD_CLI", "")
    response = TestClient(create_app(Store(tmp_path), None), base_url="http://localhost").get("/api/onboarding")
    assert response.json()["tools"]["kicad_cli"] is False


@pytest.mark.parametrize("error", [
    ValueError("bad json"), KeyError("head"), RecursionError("deep json"),
    PermissionError("/private/secret/head"),
])
def test_corrupt_rootless_store_is_safe(error):
    class CorruptStore:
        def list(self):
            raise error

    store = CorruptStore()
    response = TestClient(create_app(store, None), base_url="http://localhost").get("/api/onboarding")
    assert response.status_code == 200
    assert response.json()["project_count"] is None
    assert str(error) not in response.text

    async def run():
        content, structured = await create_server(store).call_tool("workspace_status", {})
        assert json.loads(content[0].text) == structured
        return structured

    status = anyio.run(run)
    assert status["project_count"] is None
    assert status["store_initialized"] is False
    assert str(error) not in json.dumps(status)


def test_inaccessible_store_root_is_safe():
    class InaccessiblePath(type(Path())):
        def is_dir(self):
            raise PermissionError("/private/secret/root")

    class RootedStore:
        root = InaccessiblePath("/private/secret/root")

        def list(self):
            return []

    async def run():
        return await create_server(RootedStore()).call_tool("workspace_status", {})

    result = anyio.run(run)
    content, structured = result
    assert structured["store_initialized"] is False
    assert json.loads(content[0].text) == structured
    assert "/private/secret/root" not in str(result)


def test_workspace_status_offloads_store_access():
    threads = []

    class StoreWithThreadTracking:
        def list(self):
            threads.append(threading.get_ident())
            return []

    async def run():
        event_loop_thread = threading.get_ident()
        await create_server(StoreWithThreadTracking()).call_tool("workspace_status", {})
        assert threads and threads[0] != event_loop_thread

    anyio.run(run)


@pytest.mark.parametrize(("hosted", "variable"), [(True, "TRACE_PUBLIC_URL"), (False, "TRACE_URL")])
def test_preview_open_rejects_credentials(monkeypatch, hosted, variable):
    class StubStore:
        def inspect(self, name):
            return {}

    monkeypatch.setenv(variable, "https://user:secret@trace.example")

    async def run():
        return await create_server(StubStore(), hosted=hosted).call_tool("preview_open", {"name": "demo"})

    result = anyio.run(run)
    assert result[0][0].text == "http://127.0.0.1:8300/#/projects/demo"


def test_rootless_store_and_stdio_url(monkeypatch):
    class RootlessStore:
        def list(self):
            return []

    monkeypatch.setenv("TRACE_URL", "https://local.example/")

    async def run():
        content, structured = await create_server(RootlessStore()).call_tool("workspace_status", {})
        assert json.loads(content[0].text) == structured
        return structured

    status = anyio.run(run)
    assert status["transport"] == "stdio"
    assert status["preview_base_url"] == "https://local.example"
    assert status["store_initialized"] is True


def test_hosted_onboarding_workflow(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_HOST", "trace.example")
    monkeypatch.setenv("TRACE_PUBLIC_URL", "https://trace.example")
    app = create_app(Store(tmp_path), "secret-token-value")

    async def run():
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                headers={"Authorization": "Bearer secret-token-value"},
            ) as http,
        ):
                async with (
                    streamable_http_client("http://trace.example/mcp", http_client=http) as streams,
                    ClientSession(streams[0], streams[1]) as client,
                ):
                    init = await client.initialize()
                    assert "workspace_status" in init.instructions
                    assert "pcb_validate" in init.instructions
                    status = json.loads((await client.call_tool("workspace_status", {})).content[0].text)
                    assert status["transport"] == "http"
                    assert status["project_count"] == 0
                    assert status["preview_base_url"] == "https://trace.example"
                    assert status["store_initialized"] is True
                    assert str(tmp_path) not in json.dumps(status)
                    assert "secret-token-value" not in json.dumps(status)
                    schema = json.loads((await client.call_tool("design_schema", {})).content[0].text)
                    assert "components" in schema["properties"]
                    created = await client.call_tool("project_create", {"design": example("led-circuit")})
                    assert not created.isError
                    status = json.loads((await client.call_tool("workspace_status", {})).content[0].text)
                    assert status["project_count"] == 1
                    job = json.loads((await client.call_tool("preview_generate", {"name": "led-circuit"})).content[0].text)
                    queued = json.loads((await client.call_tool("job_status", {"name": "led-circuit", "id": job["id"]})).content[0].text)
                    assert queued["status"] == "queued"
                    preview = await client.call_tool("preview_open", {"name": "led-circuit"})
                    assert preview.content[0].text == "https://trace.example/#/projects/led-circuit"
                denied = await http.post("http://trace.example/mcp", headers={"Origin": "https://evil.example"})
                assert denied.status_code == 403

    anyio.run(run)
