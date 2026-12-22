"""Project capability decisions for the current principal."""

from .context import require
from .db import connect

CAPABILITIES = {
    "owner": frozenset({"read", "write", "run", "share"}),
    "editor": frozenset({"read", "write", "run"}),
    "viewer": frozenset({"read"}),
}


def project_access(conn, name: str, user_id: str, capability: str, *, lock: bool = False):
    if capability not in {"read", "write", "run", "share"}:
        raise ValueError("invalid capability")
    if lock and not conn.execute("SELECT id FROM projects WHERE slug = %s FOR UPDATE", (name,)).fetchone():
        raise FileNotFoundError(name)
    row = conn.execute(
        """SELECT p.id, p.owner_id, p.state, m.role
           FROM projects p LEFT JOIN project_members m
             ON m.project_id = p.id AND m.user_id = %s
           WHERE p.slug = %s""",
        (user_id, name),
    ).fetchone()
    if not row or row["state"] != "active":
        raise FileNotFoundError(name)
    role = "owner" if row["owner_id"] == user_id else row["role"]
    if role is None:
        raise FileNotFoundError(name)
    if capability not in CAPABILITIES.get(role, frozenset()):
        raise PermissionError("insufficient project permissions")
    return row["id"], role


def authorize(name: str, capability: str) -> str:
    principal = require()
    with connect(principal.db) as conn:
        _, role = project_access(conn, name, principal.user_id, capability)
    return role
