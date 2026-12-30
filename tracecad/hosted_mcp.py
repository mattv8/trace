"""Stateless MCP transport for the HTTP application."""

import json
from collections import deque

from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE
from starlette.datastructures import Headers
from starlette.responses import Response

from .mcp_server import create_server
from .store import Store

UPLOAD_LIMIT = 8 * 1024 * 1024
UPLOAD_TOOLS = {"firmware_register", "firmware_build"}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _is_upload(body: bytes) -> bool:
    try:
        message = json.loads(body, object_pairs_hook=_unique_object)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return False
    if not isinstance(message, dict) or message.get("method") != "tools/call":
        return False
    params = message.get("params")
    if not isinstance(params, dict) or not isinstance(params.get("name"), str):
        return False
    if params["name"] == "pcb_edit_check":
        args = params.get("arguments")
        return isinstance(args, dict) and isinstance(args.get("board"), str)
    return params["name"] in UPLOAD_TOOLS


class FirmwareUploadLimit:
    """Retain the SDK's normal limit except for identified firmware and board uploads."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        try:
            declared = int(Headers(scope=scope).get("content-length", "0"))
        except ValueError:
            declared = 0
        if declared > UPLOAD_LIMIT:
            return await Response("Request body too large", status_code=413)(scope, receive, send)
        body = bytearray()
        messages = deque()
        while True:
            message = await receive()
            if message["type"] != "http.request":
                if body:
                    messages.append({"type": "http.request", "body": bytes(body), "more_body": True})
                messages.append(message)
                break
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > UPLOAD_LIMIT:
                return await Response("Request body too large", status_code=413)(scope, receive, send)
            body.extend(chunk)
            if not message.get("more_body", False):
                messages.append({"type": "http.request", "body": bytes(body), "more_body": False})
                break
        if max(declared, len(body)) > DEFAULT_MAX_REQUEST_BODY_SIZE and not _is_upload(body):
            return await Response("Request body too large", status_code=413)(scope, receive, send)

        async def replay():
            return messages.popleft() if messages else await receive()

        await self.app(scope, replay, send)


def create_hosted_mcp(store: Store, *, lookup=None, upload_store=None):
    server = create_server(store, hosted=True, lookup=lookup, upload_store=upload_store)
    server.settings.max_request_body_size = UPLOAD_LIMIT
    app = server.streamable_http_app()
    server.session_manager.asgi_app = FirmwareUploadLimit(server.session_manager.asgi_app)
    return server, app
