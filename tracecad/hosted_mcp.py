"""Stateless MCP transport for the HTTP application."""

from .mcp_server import create_server
from .store import Store


def create_hosted_mcp(store: Store):
    server = create_server(store, hosted=True)
    app = server.streamable_http_app()
    return server, app
