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
            env={"PATH": os.environ["PATH"], "TRACE_HOME": str(tmp_path)},
        )
        async with stdio_client(server) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools = {tool.name for tool in (await client.list_tools()).tools}
            assert {"project_create", "design_schema", "project_evidence", "pcb_place"} <= tools
            assert "remote_push" not in tools
            create = await client.call_tool("project_create", {"design": example("led-circuit")})
            assert not create.isError, create.content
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
