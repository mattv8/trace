"""Exercise a real OpenCode-compatible stdio client and local KiCad store."""

import os

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tracecad.cli import example
from tracecad.store import Store


def test_stdio_design_and_review(tmp_path):
    async def roundtrip():
        server = StdioServerParameters(
            command="tracecad", args=["mcp"],
            env={"PATH": os.environ["PATH"], "TRACE_HOME": str(tmp_path),
                 "TRACE_URL": "http://127.0.0.1:18300/"},
        )
        async with stdio_client(server) as streams, ClientSession(*streams) as client:
            init = await client.initialize()
            assert "workspace_status" in (init.instructions or "")
            tools = {tool.name for tool in (await client.list_tools()).tools}
            assert {"project_create", "design_schema", "project_evidence", "pcb_place"} <= tools
            assert "workspace_status" in tools
            assert "remote_push" not in tools
            status_before = await client.call_tool("workspace_status", {})
            assert not status_before.isError
            assert status_before.structuredContent["transport"] == "stdio"
            assert status_before.structuredContent["project_count"] == 0
            assert status_before.structuredContent["preview_base_url"] == "http://127.0.0.1:18300"
            assert status_before.structuredContent["store_initialized"] is True
            assert str(tmp_path) not in str(status_before.structuredContent)
            create = await client.call_tool("project_create", {"design": example("led-circuit")})
            assert not create.isError, create.content
            status_after = await client.call_tool("workspace_status", {})
            assert not status_after.isError
            assert status_after.structuredContent["project_count"] == 1
            preview = await client.call_tool("preview_open", {"name": "led-circuit"})
            assert not preview.isError
            assert "http://127.0.0.1:18300/#/projects/led-circuit" in str(preview.content)
            head = Store(tmp_path).inspect("led-circuit")
            lab = await client.call_tool("lab_run", {
                "name": "led-circuit", "revision": head["revision"], "settings": {"voltage": 3.3},
            })
            assert not lab.isError, lab.content
            assert lab.structuredContent["revision"] == head["revision"]
            assert lab.structuredContent["traces"]
            args = {
                "name": "led-circuit", "expected": head["revision"],
                "entry": {"id": "load", "category": "question", "text": "Confirm current",
                          "status": "open"},
            }
            recorded = await client.call_tool("project_evidence", args)
            assert not recorded.isError, recorded.content
            assert (await client.call_tool("project_evidence", args)).isError
            assert Store(tmp_path).inspect("led-circuit")["design"]["evidence"][0]["id"] == "load"

    async def bounded():
        with anyio.fail_after(30):
            await roundtrip()

    anyio.run(bounded)
