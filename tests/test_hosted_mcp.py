import anyio
import httpx
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.store import Store


def test_hosted_boundaries_and_readiness(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_HOST", "trace.example")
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
    monkeypatch.setenv("TRACE_HOST", "trace.example")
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
