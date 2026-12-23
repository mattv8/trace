"""Project membership, adoption and archive operations."""

from fastapi import HTTPException
from pydantic import BaseModel

from tracecad.store import _slug

from .context import require
from .db import audit, connect, now, uid
from .policy import authorize, project_access

__all__ = ["adopt", "authorize", "install"]


class MemberInput(BaseModel):
    email: str
    role: str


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
        existing = conn.execute("SELECT id, state FROM projects WHERE slug = %s FOR UPDATE", (name,)).fetchone()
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


def install(app) -> None:
    @app.get("/api/archived-projects")
    def archived_projects():
        principal = require()
        with connect(principal.db) as conn:
            return conn.execute(
                """SELECT slug AS name, archived_at FROM projects
                   WHERE owner_id = %s AND state = 'archived'
                   ORDER BY archived_at DESC, id DESC""", (principal.user_id,),
            ).fetchall()

    @app.get("/api/projects/{name}/members")
    def members(name: str):
        principal = require()
        with connect(principal.db) as conn:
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
        if payload.role not in {"viewer", "editor"}:
            raise HTTPException(status_code=400, detail="Invalid role")
        principal = require()
        with connect(principal.db, write=True) as conn:
            project_id, _ = project_access(conn, name, principal.user_id, "share", lock=True)
            user = conn.execute(
                "SELECT id FROM users WHERE email_normalized = %s AND status = 'active'",
                (payload.email.strip().casefold(),),
            ).fetchone()
            if not user:
                raise HTTPException(status_code=404, detail="User not found")
            if user["id"] == principal.user_id:
                raise HTTPException(status_code=400, detail="Owner cannot be a member")
            timestamp = now()
            conn.execute(
                """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (project_id, user_id) DO UPDATE
                   SET role = EXCLUDED.role, granted_by = EXCLUDED.granted_by, updated_at = EXCLUDED.updated_at""",
                (project_id, user["id"], payload.role, principal.user_id, timestamp, timestamp),
            )
            audit(conn, principal.user_id, "project.member.grant", project_id=project_id,
                  target_type="user", target_id=user["id"], source=principal.source, metadata={"role": payload.role})
        return {}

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
