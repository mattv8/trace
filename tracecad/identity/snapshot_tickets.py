"""Tickets that let a Git checkout download one revision without a sign-in of its own."""

import hashlib
import hmac
import re
import secrets

from starlette.requests import Request

from .context import Principal
from .db import connect, now

HEADER = "x-trace-ticket"
LIFETIME_SECONDS = 600
_KEY = secrets.token_bytes(32)  # Never stored, so a restart ends every ticket.
_FORMAT = re.compile(r"([0-9a-f]{32})\.([0-9]{1,12})\.([0-9a-f]{64})")


def _signature(path: str, user_id: str, expires: int) -> str:
    return hmac.new(_KEY, f"{path}\n{user_id}\n{expires}".encode(), hashlib.sha256).hexdigest()


def issue(user_id: str, name: str, revision: str) -> str:
    expires = now() + LIFETIME_SECONDS
    path = f"/api/projects/{name}/revisions/{revision}/snapshot"
    return f"{user_id}.{expires}.{_signature(path, user_id, expires)}"


def authenticate(dsn: str, request: Request) -> Principal | None:
    """The active account a ticket was issued to, for the one download that it names."""
    ticket = _FORMAT.fullmatch(request.headers.get(HEADER, ""))
    if request.method != "GET" or not ticket:
        return None
    user_id, expires, signature = ticket[1], int(ticket[2]), ticket[3]
    if expires <= now() or not hmac.compare_digest(signature, _signature(request.url.path, user_id, expires)):
        return None
    with connect(dsn) as conn:
        user = conn.execute("SELECT site_role FROM users WHERE id=%s AND status='active'", (user_id,)).fetchone()
    return Principal(dsn, user_id, user["site_role"], "mcp") if user else None
