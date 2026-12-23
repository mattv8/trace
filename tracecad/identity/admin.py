"""Invitation, account administration, and one-use credential links."""

import secrets
from typing import Annotated

from fastapi import Depends, HTTPException

from tracecad.identity.auth import (
    digest,
    hash_password,
    issue_reset,
    lock_session,
    normalize,
    revoke_all,
)
from tracecad.identity.context import require
from tracecad.identity.db import audit, connect, now, uid
from tracecad.identity.payload import fields

INVITATION_LIFETIME = 7 * 24 * 60 * 60


def _admin():
    try:
        principal = require()
    except PermissionError:
        raise HTTPException(401, "Sign in required") from None
    if principal.site_role != "admin" or principal.source != "web" or not principal.session_id:
        raise HTTPException(403, "Administrator session required")
    return principal


def _admin_locked(conn, principal):
    lock_session(conn, principal)
    role = conn.execute("SELECT site_role FROM users WHERE id=%s", (principal.user_id,)).fetchone()
    if role["site_role"] != "admin":
        raise HTTPException(403, "Administrator session required")


def _password(value: str) -> str:
    try:
        return hash_password(value)
    except ValueError:
        raise HTTPException(400, "Invalid password") from None


def _reset_status(reset_row, user, timestamp: int) -> str:
    if not reset_row or not user or user["status"] != "active" or reset_row["used_at"] is not None or reset_row["revoked_at"] is not None:
        return "invalid"
    return "expired" if reset_row["expires_at"] <= timestamp else "active"


def install(app, db: str) -> None:
    @app.get("/api/admin/users")
    def users():
        _admin()
        with connect(db) as conn:
            return conn.execute(
                """SELECT id,email,display_name,site_role,status,last_login_at,github_login,
                          password_hash IS NOT NULL AS has_password FROM users ORDER BY email_normalized"""
            ).fetchall()

    @app.get("/api/admin/invitations")
    def invitations():
        _admin()
        with connect(db) as conn:
            return conn.execute(
                """SELECT id,email_normalized,expires_at,accepted_at,revoked_at
                   FROM invitations ORDER BY created_at DESC"""
            ).fetchall()

    @app.post("/api/admin/invitations")
    def invite(data: Annotated[dict, Depends(fields("email"))]):
        actor = _admin()
        try:
            email = normalize(data["email"])
        except ValueError:
            raise HTTPException(400, "Invalid email") from None
        token = secrets.token_urlsafe(32)
        timestamp = now()
        with connect(db, write=True) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (email,))
            existing = conn.execute(
                """SELECT 1 FROM users WHERE email_normalized=%s
                   UNION ALL SELECT 1 FROM invitations WHERE email_normalized=%s
                   AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at>%s LIMIT 1""",
                (email, email, timestamp),
            ).fetchone()
            if existing:
                raise HTTPException(409, "Email already registered or invited")
            invitation_id = uid()
            conn.execute(
                """INSERT INTO invitations
                   (id,email_normalized,token_hash,created_by,created_at,expires_at)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (invitation_id, email, digest(token), actor.user_id, timestamp, timestamp + INVITATION_LIFETIME),
            )
            audit(conn, actor.user_id, "invitation.create", target_type="invitation", target_id=invitation_id)
        return {"token": token}

    @app.delete("/api/admin/invitations/{invitation_id}")
    def revoke_invitation(invitation_id: str):
        actor = _admin()
        with connect(db, write=True) as conn:
            result = conn.execute(
                "UPDATE invitations SET revoked_at=%s WHERE id=%s AND revoked_at IS NULL AND accepted_at IS NULL",
                (now(), invitation_id),
            )
            if not result.rowcount:
                raise HTTPException(404, "Invitation not found")
            audit(conn, actor.user_id, "invitation.revoke", target_type="invitation", target_id=invitation_id)
        return {}

    @app.post("/api/admin/users/{user_id}/status")
    def status(user_id: str, data: Annotated[dict, Depends(fields("status"))]):
        actor = _admin()
        value = data["status"]
        if value not in ("active", "disabled") or (user_id == actor.user_id and value == "disabled"):
            raise HTTPException(400, "Invalid status")
        timestamp = now()
        with connect(db, write=True) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('trace.admin.password'))")
            _admin_locked(conn, actor)
            if value == "disabled" and not conn.execute(
                """SELECT 1 FROM users WHERE site_role='admin' AND status='active'
                   AND password_hash IS NOT NULL AND id<>%s""", (user_id,)
            ).fetchone():
                raise HTTPException(409, "Keep an active administrator with a password")
            result = conn.execute(
                "UPDATE users SET status=%s,updated_at=%s,disabled_at=%s WHERE id=%s",
                (value, timestamp, timestamp if value == "disabled" else None, user_id),
            )
            if not result.rowcount:
                raise HTTPException(404, "User not found")
            if value == "disabled":
                revoke_all(conn, user_id)
            audit(conn, actor.user_id, "user.status", target_type="user", target_id=user_id, metadata={"status": value})
        return {}

    @app.post("/api/admin/users/{user_id}/reset")
    def reset_link(user_id: str):
        actor = _admin()
        with connect(db, write=True) as conn:
            if not conn.execute("SELECT id FROM users WHERE id=%s AND status='active' FOR UPDATE", (user_id,)).fetchone():
                raise HTTPException(404, "User not found")
            token = issue_reset(conn, user_id, actor.user_id)
            audit(conn, actor.user_id, "user.reset", target_type="user", target_id=user_id)
        return {"token": token}

    @app.post("/api/auth/accept")
    def accept(data: Annotated[dict, Depends(fields("token", "display_name", "password"))]):
        name = data["display_name"].strip()
        if not 1 <= len(name) <= 80:
            raise HTTPException(400, "Invalid display name")
        password = _password(data["password"])
        timestamp = now()
        with connect(db, write=True) as conn:
            invitation = conn.execute(
                "SELECT * FROM invitations WHERE token_hash=%s FOR UPDATE", (digest(data["token"]),)
            ).fetchone()
            if not invitation or invitation["accepted_at"] is not None or invitation["revoked_at"] is not None or invitation["expires_at"] <= timestamp:
                raise HTTPException(400, "Invalid invitation")
            email = invitation["email_normalized"]
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (email,))
            if conn.execute("SELECT 1 FROM users WHERE email_normalized=%s", (email,)).fetchone():
                raise HTTPException(409, "Email already registered")
            user_id = uid()
            conn.execute(
                """INSERT INTO users (id,email,email_normalized,display_name,password_hash,site_role,status,created_at,updated_at)
                   VALUES (%s,%s,%s,%s,%s,'member','active',%s,%s)""",
                (user_id, email, email, name, password, timestamp, timestamp),
            )
            conn.execute("UPDATE invitations SET accepted_at=%s,accepted_by=%s WHERE id=%s", (timestamp, user_id, invitation["id"]))
            audit(conn, user_id, "invitation.accept", target_type="invitation", target_id=invitation["id"])
        return {}

    @app.post("/api/auth/reset-status")
    def reset_status(data: Annotated[dict, Depends(fields("token"))]):
        with connect(db) as conn:
            reset_row = conn.execute("SELECT * FROM password_resets WHERE token_hash=%s", (digest(data["token"]),)).fetchone()
            user = conn.execute("SELECT status FROM users WHERE id=%s", (reset_row["user_id"],)).fetchone() if reset_row else None
            timestamp = now()
            status = _reset_status(reset_row, user, timestamp)
            return {"status": status, "server_time": timestamp, "expires_at": reset_row["expires_at"] if status != "invalid" else None}

    @app.post("/api/auth/reset")
    def reset(data: Annotated[dict, Depends(fields("token", "password"))]):
        password = _password(data["password"])
        token_hash = digest(data["token"])
        with connect(db, write=True) as conn:
            reset_row = conn.execute("SELECT user_id FROM password_resets WHERE token_hash=%s", (token_hash,)).fetchone()
            if not reset_row:
                raise HTTPException(400, "Invalid reset link", headers={"X-Trace-Reset-Status": "invalid"})
            user_id = reset_row["user_id"]
            user = conn.execute("SELECT status FROM users WHERE id=%s FOR UPDATE", (user_id,)).fetchone()
            reset_row = conn.execute("SELECT * FROM password_resets WHERE token_hash=%s FOR UPDATE", (token_hash,)).fetchone()
            timestamp = now()
            status = _reset_status(reset_row, user, timestamp)
            if status != "active":
                raise HTTPException(400, "Invalid reset link", headers={"X-Trace-Reset-Status": status})
            conn.execute(
                """UPDATE users SET password_hash=%s,github_id=NULL,github_login=NULL,
                   updated_at=%s WHERE id=%s""", (password, timestamp, user_id),
            )
            revoke_all(conn, user_id)
            conn.execute("UPDATE password_resets SET used_at=%s WHERE id=%s", (timestamp, reset_row["id"]))
            audit(conn, user_id, "user.password_reset", target_type="user", target_id=user_id)
        return {}
