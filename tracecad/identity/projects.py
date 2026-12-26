"""Project membership, adoption and archive operations."""

import logging
from collections.abc import Iterable

import psycopg
from fastapi import HTTPException
from pydantic import BaseModel

from tracecad.store import _slug

from . import accounting, notifications
from .context import require
from .db import audit, connect, now, uid
from .policy import (
    GENERAL_ACCESS_LEVELS,
    access_source,
    authorize,
    effective_role,
    project_access,
)

__all__ = ["adopt", "authorize", "install"]
_LOG = logging.getLogger(__name__)


class MemberInput(BaseModel):
    email: str
    role: str
    notify: bool = False


class AccessInput(BaseModel):
    general_access: str


class TransferInput(BaseModel):
    user_id: str


def _web_session(principal):
    if principal.source != "web" or not principal.session_id:
        raise HTTPException(status_code=403, detail="Interactive browser session required")


def _reject_nul(value: str):
    if "\x00" in value:
        raise HTTPException(status_code=400, detail="Invalid request")


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _tell_worker(db: str, store, owner_ids: Iterable[str]) -> None:
    """Whose storage the firmware runs of a project fill, after it has changed hands. The next start of the server does it
    again, so a failure undoes nothing."""
    try:
        accounting.write_owner_lists(db, store.root, owner_ids)
    except (psycopg.Error, OSError) as error:
        _LOG.warning("Lists of owners not written: %s", type(error).__name__)


def adopt(db: str, store, name: str, email: str) -> None:
    name = _slug(name)
    store.inspect(name)
    with connect(db, write=True) as conn:
        owner = conn.execute(
            "SELECT id FROM users WHERE email_normalized = %s AND status = 'active'",
            (email.strip().casefold(),),
        ).fetchone()
        if not owner:
            raise ValueError("active user not found")
        timestamp = now()
        existing = conn.execute("SELECT id, state, owner_id FROM projects WHERE slug = %s FOR UPDATE", (name,)).fetchone()
        if existing:
            marker = store._project(name) / ".trace-provisioning"
            if existing["state"] != "provisioning" or marker.exists() or marker.is_symlink():
                raise RuntimeError("project already registered")
            project_id = existing["id"]
            conn.execute("UPDATE projects SET owner_id = %s, state = 'active', updated_at = %s WHERE id = %s",
                         (owner["id"], timestamp, project_id))
        else:
            project_id = uid()
            conn.execute(
                """INSERT INTO projects (id, slug, owner_id, state, created_at, updated_at)
                   VALUES (%s, %s, %s, 'active', %s, %s)""",
                (project_id, name, owner["id"], timestamp, timestamp),
            )
        audit(conn, None, "project.adopt", project_id=project_id, target_type="project",
              target_id=project_id, source="cli")
    # The new owner first: so at every moment a list names the project.
    _tell_worker(db, store, [owner["id"], *([existing["owner_id"]] if existing else [])])


def install(app, store) -> None:
    @app.get("/api/archived-projects")
    def archived_projects():
        principal = require()
        with connect(principal.db) as conn:
            return conn.execute(
                """SELECT slug AS name, archived_at FROM projects
                   WHERE owner_id = %s AND state = 'archived'
                   ORDER BY archived_at DESC, id DESC""", (principal.user_id,),
            ).fetchall()

    @app.get("/api/projects/{name}/sharing")
    def sharing(name: str):
        principal = require()
        with connect(principal.db) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            project_id, role = project_access(conn, name, principal.user_id, "read")
            project = conn.execute(
                """SELECT p.slug, p.owner_id, p.general_access, u.email AS owner_email,
                          u.display_name AS owner_name, u.status AS owner_status
                   FROM projects p JOIN users u ON u.id = p.owner_id WHERE p.id = %s""",
                (project_id,),
            ).fetchone()
            direct = conn.execute(
                "SELECT role FROM project_members WHERE project_id = %s AND user_id = %s",
                (project_id, principal.user_id),
            ).fetchone()
            direct_role = direct["role"] if direct else None
            source = access_source(project["owner_id"], principal.user_id, direct_role)
            owner = {"display_name": project["owner_name"]}
            members = []
            if source != "workspace":
                owner.update(user_id=project["owner_id"], email=project["owner_email"])
                if source == "owner" or project["owner_status"] == "active":
                    members.append({**owner, "role": "owner", "status": project["owner_status"]})
                if source == "owner":
                    members.extend(conn.execute(
                        """SELECT u.id AS user_id, u.email, u.display_name, m.role, u.status
                           FROM project_members m JOIN users u ON u.id = m.user_id
                           WHERE m.project_id = %s ORDER BY LOWER(u.display_name), u.email_normalized""",
                        (project_id,),
                    ).fetchall())
                else:
                    members.extend(conn.execute(
                        """SELECT u.id AS user_id, u.email, u.display_name, m.role, u.status
                           FROM project_members m JOIN users u ON u.id = m.user_id
                           WHERE m.project_id = %s AND u.status = 'active'
                           ORDER BY CASE WHEN u.id = %s THEN 0 ELSE 1 END,
                                    LOWER(u.display_name), u.email_normalized""",
                        (project_id, principal.user_id),
                    ).fetchall())
            return {
                "name": project["slug"], "role": role, "direct_role": direct_role, "access_source": source,
                "general_access": project["general_access"] if project["owner_status"] == "active" else "private",
                "owner": owner, "members": members,
                "notifications_available": notifications.is_configured() if source == "owner" else False,
            }

    @app.get("/api/projects/{name}/candidates")
    def candidates(name: str, q: str = ""):
        principal = require()
        _web_session(principal)
        _reject_nul(q)
        if len(q) > 120:
            raise HTTPException(status_code=400, detail="Query too long")
        query = q.strip()
        with connect(principal.db) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            project_id, _ = project_access(conn, name, principal.user_id, "share")
            if len(query) < 2:
                return []
            pattern = f"%{_escape_like(query)}%"
            return conn.execute(
                """SELECT u.id AS user_id, u.display_name, u.email, m.role AS current_role
                   FROM users u LEFT JOIN project_members m ON m.project_id = %s AND m.user_id = u.id
                   WHERE u.status = 'active' AND u.id <> %s
                     AND (u.display_name ILIKE %s ESCAPE '\\' OR u.email_normalized ILIKE %s ESCAPE '\\')
                   ORDER BY CASE WHEN m.user_id IS NULL THEN 0 ELSE 1 END,
                            LOWER(u.display_name), u.email_normalized LIMIT 10""",
                (project_id, principal.user_id, pattern, pattern),
            ).fetchall()

    @app.get("/api/projects/{name}/members")
    def members(name: str):
        principal = require()
        with connect(principal.db) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            project_id, _ = project_access(conn, name, principal.user_id, "share")
            return conn.execute(
                """SELECT u.id AS user_id, u.email, u.display_name, 'owner' AS role
                   FROM projects p JOIN users u ON u.id = p.owner_id WHERE p.id = %s
                   UNION ALL
                   SELECT u.id AS user_id, u.email, u.display_name, m.role
                   FROM project_members m JOIN users u ON u.id = m.user_id WHERE m.project_id = %s""",
                (project_id, project_id),
            ).fetchall()

    @app.post("/api/projects/{name}/members")
    def grant(name: str, payload: MemberInput):
        _reject_nul(payload.email)
        if payload.role not in {"viewer", "editor"}:
            raise HTTPException(status_code=400, detail="Invalid role")
        principal = require()
        if payload.notify:
            _web_session(principal)
        with connect(principal.db, write=True) as conn:
            project_id, _ = project_access(conn, name, principal.user_id, "share", lock=True)
            user = conn.execute(
                "SELECT id, email FROM users WHERE email_normalized = %s AND status = 'active' FOR SHARE",
                (payload.email.strip().casefold(),),
            ).fetchone()
            if not user:
                raise HTTPException(status_code=404, detail="User not found")
            if user["id"] == principal.user_id:
                raise HTTPException(status_code=400, detail="Owner cannot be a member")
            previous = conn.execute(
                "SELECT role FROM project_members WHERE project_id = %s AND user_id = %s",
                (project_id, user["id"]),
            ).fetchone()
            previous_role = previous["role"] if previous else None
            timestamp = now()
            conn.execute(
                """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (project_id, user_id) DO UPDATE
                   SET role = EXCLUDED.role, granted_by = EXCLUDED.granted_by, updated_at = EXCLUDED.updated_at""",
                (project_id, user["id"], payload.role, principal.user_id, timestamp, timestamp),
            )
            actor_name = conn.execute("SELECT display_name FROM users WHERE id = %s",
                                      (principal.user_id,)).fetchone()["display_name"]
            audit(conn, principal.user_id, "project.member.grant", project_id=project_id,
                  target_type="user", target_id=user["id"], source=principal.source,
                  metadata={"role": payload.role, "notify": bool(payload.notify)})
        notification = "skipped"
        if payload.notify and previous_role != payload.role:
            notification = notifications.queue_project_shared(
                principal.db, actor_id=principal.user_id, actor_name=actor_name, project_id=project_id,
                project_name=name, recipient_id=user["id"], recipient_email=user["email"], role=payload.role,
            )
        return {"notification": notification}

    @app.post("/api/projects/{name}/access")
    def update_access(name: str, payload: AccessInput):
        _reject_nul(payload.general_access)
        if payload.general_access not in GENERAL_ACCESS_LEVELS:
            raise HTTPException(status_code=400, detail="Invalid access level")
        principal = require()
        _web_session(principal)
        with connect(principal.db, write=True) as conn:
            project_id, _ = project_access(conn, name, principal.user_id, "share", lock=True)
            conn.execute("UPDATE projects SET general_access = %s, updated_at = %s WHERE id = %s",
                         (payload.general_access, now(), project_id))
            audit(conn, principal.user_id, "project.access.update", project_id=project_id,
                  target_type="project", target_id=project_id, source=principal.source,
                  metadata={"general_access": payload.general_access})
        return {"general_access": payload.general_access}

    @app.post("/api/projects/{name}/leave")
    def leave(name: str):
        principal = require()
        with connect(principal.db, write=True) as conn:
            project_id, role = project_access(conn, name, principal.user_id, "read", lock=True)
            if role == "owner":
                raise HTTPException(status_code=400, detail="Owner cannot leave project")
            removed = conn.execute(
                "DELETE FROM project_members WHERE project_id = %s AND user_id = %s RETURNING user_id",
                (project_id, principal.user_id),
            ).fetchone()
            if not removed:
                raise HTTPException(status_code=400, detail="No direct membership to leave")
            row = conn.execute(
                """SELECT p.owner_id, p.general_access, u.status AS owner_status
                   FROM projects p JOIN users u ON u.id = p.owner_id WHERE p.id = %s""", (project_id,),
            ).fetchone()
            remaining_role = effective_role(row["owner_id"], principal.user_id, None, row["general_access"],
                                            owner_active=row["owner_status"] == "active")
            audit(conn, principal.user_id, "project.member.leave", project_id=project_id,
                  target_type="user", target_id=principal.user_id, source=principal.source)
        return {"remaining_role": remaining_role}

    @app.post("/api/projects/{name}/transfer")
    def transfer(name: str, payload: TransferInput):
        _reject_nul(payload.user_id)
        principal = require()
        _web_session(principal)
        with connect(principal.db, write=True) as conn:
            project_access(conn, name, principal.user_id, "share", lock=False)
            if payload.user_id == principal.user_id:
                raise HTTPException(status_code=400, detail="You already own this project")
            conn.execute("SET LOCAL lock_timeout = '10s'")
            for user_id in sorted({principal.user_id, payload.user_id}):
                accounting.lock_firmware(conn, user_id)
            target = conn.execute(
                "SELECT id, email, display_name FROM users WHERE id = %s AND status = 'active' FOR SHARE",
                (payload.user_id,),
            ).fetchone()
            project_id, _ = project_access(conn, name, principal.user_id, "share", lock=True)
            if not target:
                raise HTTPException(status_code=404, detail="User not found")
            member = conn.execute(
                "SELECT user_id FROM project_members WHERE project_id = %s AND user_id = %s FOR UPDATE",
                (project_id, target["id"]),
            ).fetchone()
            if not member:
                raise HTTPException(status_code=400, detail="New owner must already be a project member")
            actor_name = conn.execute("SELECT display_name FROM users WHERE id = %s",
                                      (principal.user_id,)).fetchone()["display_name"]
            timestamp = now()
            conn.execute("UPDATE projects SET owner_id = %s, updated_at = %s WHERE id = %s",
                         (target["id"], timestamp, project_id))
            conn.execute("DELETE FROM project_members WHERE project_id = %s AND user_id = %s",
                         (project_id, target["id"]))
            conn.execute(
                """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
                   VALUES (%s, %s, 'editor', %s, %s, %s) ON CONFLICT (project_id, user_id)
                   DO UPDATE SET role = 'editor', granted_by = EXCLUDED.granted_by, updated_at = EXCLUDED.updated_at""",
                (project_id, principal.user_id, principal.user_id, timestamp, timestamp),
            )
            audit(conn, principal.user_id, "project.owner.transfer", project_id=project_id,
                  target_type="user", target_id=target["id"], source=principal.source,
                  metadata={"previous_owner_id": principal.user_id})
        _tell_worker(principal.db, store, [target["id"], principal.user_id])
        notification = notifications.queue_project_transferred(
            principal.db, actor_id=principal.user_id, actor_name=actor_name, project_id=project_id,
            project_name=name, recipient_id=target["id"], recipient_email=target["email"],
        )
        return {"owner": {"user_id": target["id"], "display_name": target["display_name"],
                          "email": target["email"]}, "notification": notification}

    @app.delete("/api/projects/{name}/members/{user_id}")
    def revoke(name: str, user_id: str):
        principal = require()
        with connect(principal.db, write=True) as conn:
            project_id, _ = project_access(conn, name, principal.user_id, "share", lock=True)
            conn.execute("DELETE FROM project_members WHERE project_id = %s AND user_id = %s", (project_id, user_id))
            audit(conn, principal.user_id, "project.member.revoke", project_id=project_id,
                  target_type="user", target_id=user_id, source=principal.source)
        return {}

    @app.post("/api/projects/{name}/archive")
    def archive(name: str):
        principal = require()
        with connect(principal.db, write=True) as conn:
            project_id, _ = project_access(conn, name, principal.user_id, "share", lock=True)
            timestamp = now()
            conn.execute("UPDATE projects SET state = 'archived', updated_at = %s, archived_at = %s WHERE id = %s",
                         (timestamp, timestamp, project_id))
            audit(conn, principal.user_id, "project.archive", project_id=project_id,
                  target_type="project", target_id=project_id, source=principal.source)
        return {}

    @app.post("/api/projects/{name}/unarchive")
    def unarchive(name: str):
        principal = require()
        with connect(principal.db, write=True) as conn:
            row = conn.execute(
                """SELECT id FROM projects WHERE slug = %s AND owner_id = %s
                   AND state = 'archived' FOR UPDATE""", (name, principal.user_id),
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Archived project not found")
            project_id = row["id"]
            conn.execute("UPDATE projects SET state = 'active', archived_at = NULL, updated_at = %s WHERE id = %s",
                         (now(), project_id))
            audit(conn, principal.user_id, "project.unarchive", project_id=project_id,
                  target_type="project", target_id=project_id, source=principal.source)
        return {}
