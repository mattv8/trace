"""Helpers for high-level MCP tool results."""

import json

import anyio


def call_tool(server, tool, **arguments):
    result = anyio.run(server.call_tool, tool, arguments)
    return result[1] if isinstance(result, tuple) else json.loads(result[0].text)


def unwrap_mcp_text(result):
    if isinstance(result, tuple):
        structured = result[1]
        return structured.get("result", structured)
    if isinstance(result, dict):
        return result
    return json.loads(result[0].text)
