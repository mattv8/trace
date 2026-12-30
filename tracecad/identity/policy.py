"""Project capability decisions for the current principal."""

from .context import require
from .db import connect

CAPABILITIES = {
    "owner": frozenset({"read", "write", "run", "share"}),
    "editor": frozenset({"read", "write", "run"}),
    "viewer": frozenset({"read"}),
}
ROLE_RANK = {"viewer": 1, "editor": 2, "owner": 3}
GENERAL_ACCESS_LEVELS = frozenset({"private", "viewer", "editor"})


def effective_role(
    owner_id: str, user_id: str, direct_role: str | None, general_access: str, *, owner_active: bool = True
) -> str | None:
    if owner_id == user_id:
        return "owner"
    workspace_role = general_access if owner_active and general_access in {"viewer", "editor"} else None
    return max((role for role in (direct_role, workspace_role) if role is not None), key=ROLE_RANK.get, default=None)


def access_source(owner_id: str, user_id: str, direct_role: str | None) -> str:
    if owner_id == user_id:
        return "owner"
    return "direct" if direct_role is not None else "workspace"


def _open_to(row, user_id: str, *, archived_owner: bool) -> bool:
    """Active projects are open; archived ones only to their owner, and only when asked."""
    if row["state"] == "active":
        return True
    return archived_owner and row["state"] == "archived" and row["owner_id"] == user_id


def project_access(conn, name: str, user_id: str, capability: str, *, lock: bool = False, archived_owner: bool = False):
    if capability not in {"read", "write", "run", "share"}:
        raise ValueError("invalid capability")
    if lock and not conn.execute("SELECT id FROM projects WHERE slug = %s FOR UPDATE", (name,)).fetchone():
        raise FileNotFoundError(name)
    row = conn.execute(
        """SELECT p.id, p.owner_id, p.state, p.general_access,
                  owner.status AS owner_status, m.role AS direct_role
           FROM projects p JOIN users owner ON owner.id = p.owner_id
           LEFT JOIN project_members m
             ON m.project_id = p.id AND m.user_id = %s
           WHERE p.slug = %s""",
        (user_id, name),
    ).fetchone()
    if not row or not _open_to(row, user_id, archived_owner=archived_owner):
        raise FileNotFoundError(name)
    role = effective_role(
        row["owner_id"], user_id, row["direct_role"], row["general_access"],
        owner_active=row["owner_status"] == "active",
    )
    if role is None:
        raise FileNotFoundError(name)
    if capability not in CAPABILITIES.get(role, frozenset()):
        raise PermissionError("insufficient project permissions")
    return row["id"], role


def authorize(name: str, capability: str, *, archived_owner: bool = False) -> str:
    principal = require()
    with connect(principal.db) as conn:
        _, role = project_access(conn, name, principal.user_id, capability, archived_owner=archived_owner)
    return role
