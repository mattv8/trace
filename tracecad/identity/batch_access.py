"""Recheck the captured identity before admitting each batch case."""

from .auth import SESSION_IDLE_SECONDS
from .context import require
from .db import connect, now
from .policy import project_access
from .scoped_store import ScopedStore


def check(store, name: str) -> None:
    if not isinstance(store, ScopedStore):
        return
    principal = require()
    with connect(principal.db) as conn:
        active = conn.execute(
            "SELECT id FROM users WHERE id=%s AND status='active'", (principal.user_id,)
        ).fetchone()
        if principal.source == "mcp":
            credential = conn.execute(
                """SELECT id FROM oauth_grants
                   WHERE id=%s AND user_id=%s AND revoked_at IS NULL""",
                (principal.grant_id, principal.user_id),
            ).fetchone()
        elif principal.source == "web":
            timestamp = now()
            credential = conn.execute(
                """SELECT id FROM sessions WHERE id=%s AND user_id=%s AND revoked_at IS NULL
                   AND expires_at>%s AND last_seen_at>%s""",
                (principal.session_id, principal.user_id, timestamp, timestamp - SESSION_IDLE_SECONDS),
            ).fetchone()
        else:
            credential = None
        if not active or not credential:
            raise PermissionError("Sign in required")
        project_access(conn, name, principal.user_id, "run")
