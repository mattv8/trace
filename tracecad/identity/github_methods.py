"""Management of GitHub sign-in methods and access requests."""

from typing import Annotated

from fastapi import Depends, HTTPException
from psycopg import IntegrityError

from .admin import _admin, _admin_locked
from .auth import hash_password, lock_session, normalize, verify_password
from .db import audit, connect, now, uid
from .payload import fields
from .routes import _principal

VERIFY_AGE = 10 * 60


def _password_check(conn, principal, password):
    lock_session(conn, principal)
    target = principal.user_id
    failures = conn.execute(
        """SELECT count(*) AS count FROM audit_events WHERE action='github.password'
           AND outcome='failure' AND target_id=%s AND created_at >= %s""",
        (target, now() - 15 * 60),
    ).fetchone()["count"]
    if failures >= 5:
        return 429
    user = conn.execute("SELECT password_hash FROM users WHERE id=%s", (target,)).fetchone()
    valid = verify_password(password, user["password_hash"])
    audit(conn, target, "github.password", target_type="user", target_id=target,
          outcome="success" if valid else "failure")
    return 0 if valid else 400


def _raise_password_error(error):
    if error:
        raise HTTPException(error, "Too many attempts" if error == 429 else "Current password is incorrect")


def check_password(db: str, password: str) -> None:
    principal = _principal()
    with connect(db, write=True) as conn:
        error = _password_check(conn, principal, password)
    _raise_password_error(error)


def _verified(conn, principal):
    row = conn.execute("SELECT github_verified_at FROM sessions WHERE id=%s", (principal.session_id,)).fetchone()
    verified = row["github_verified_at"]
    if verified is None or not verified <= now() < verified + VERIFY_AGE:
        raise HTTPException(403, "Recent GitHub verification required")


def install(app, db: str) -> None:
    @app.post("/api/auth/github/unlink")
    def unlink(data: Annotated[dict, Depends(fields("password"))]):
        principal = _principal()
        with connect(db, write=True) as conn:
            error = _password_check(conn, principal, data["password"])
            if not error:
                conn.execute("UPDATE users SET github_id=NULL,github_login=NULL,updated_at=%s WHERE id=%s",
                             (now(), principal.user_id))
                conn.execute("UPDATE sessions SET github_verified_at=NULL WHERE user_id=%s", (principal.user_id,))
                audit(conn, principal.user_id, "github.unlink")
        _raise_password_error(error)
        return {}

    @app.post("/api/auth/github/remove-password")
    def remove_password(data: Annotated[dict, Depends(fields("password"))]):
        principal = _principal()
        with connect(db, write=True) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('trace.admin.password'))")
            error = _password_check(conn, principal, data["password"])
            if not error:
                _verified(conn, principal)
                user = conn.execute("SELECT github_id,site_role FROM users WHERE id=%s", (principal.user_id,)).fetchone()
                if not user["github_id"]:
                    raise HTTPException(409, "GitHub account required")
                if user["site_role"] == "admin" and not conn.execute(
                    """SELECT id FROM users WHERE site_role='admin' AND status='active'
                       AND password_hash IS NOT NULL AND id<>%s LIMIT 1""", (principal.user_id,)
                ).fetchone():
                    raise HTTPException(409, "A password administrator is required")
                timestamp = now()
                conn.execute("UPDATE users SET password_hash=NULL,updated_at=%s WHERE id=%s",
                             (timestamp, principal.user_id))
                conn.execute("UPDATE password_resets SET revoked_at=%s WHERE user_id=%s AND revoked_at IS NULL AND used_at IS NULL",
                             (timestamp, principal.user_id))
                conn.execute("UPDATE sessions SET github_verified_at=NULL WHERE user_id=%s", (principal.user_id,))
                audit(conn, principal.user_id, "github.password.remove")
        _raise_password_error(error)
        return {}

    @app.post("/api/auth/github/set-password")
    def set_password(data: Annotated[dict, Depends(fields("password"))]):
        principal = _principal()
        try:
            password = hash_password(data["password"])
        except ValueError:
            raise HTTPException(400, "Invalid password") from None
        with connect(db, write=True) as conn:
            lock_session(conn, principal)
            _verified(conn, principal)
            user = conn.execute("SELECT password_hash,github_id FROM users WHERE id=%s", (principal.user_id,)).fetchone()
            if user["password_hash"] is not None or not user["github_id"]:
                raise HTTPException(409, "Cannot set password")
            conn.execute("UPDATE users SET password_hash=%s,updated_at=%s WHERE id=%s",
                         (password, now(), principal.user_id))
            conn.execute("UPDATE sessions SET github_verified_at=NULL WHERE user_id=%s", (principal.user_id,))
            audit(conn, principal.user_id, "github.password.set")
        return {}

    @app.get("/api/admin/github-requests")
    def requests():
        principal = _admin()
        with connect(db, write=True) as conn:
            _admin_locked(conn, principal)
            return conn.execute(
                """SELECT id,github_id,login,email,created_at FROM github_requests
                   WHERE status='waiting' ORDER BY created_at"""
            ).fetchall()

    @app.post("/api/admin/github-requests/{request_id}")
    def decide(request_id: str, data: Annotated[dict, Depends(fields("decision"))]):
        principal = _admin()
        decision = data["decision"]
        if decision not in ("approve", "reject"):
            raise HTTPException(400, "Invalid decision")
        try:
            with connect(db, write=True) as conn:
                conn.execute("SELECT pg_advisory_xact_lock(hashtext('trace.github.admission'))")
                _admin_locked(conn, principal)
                request = conn.execute("SELECT * FROM github_requests WHERE id=%s FOR UPDATE", (request_id,)).fetchone()
                if not request or request["status"] != "waiting":
                    raise HTTPException(404, "Request not found")
                if decision == "reject":
                    conn.execute("UPDATE github_requests SET status='rejected' WHERE id=%s", (request_id,))
                else:
                    try:
                        email = normalize(request["email"])
                    except ValueError:
                        raise HTTPException(409, "Invalid request email") from None
                    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (email,))
                    timestamp = now()
                    conn.execute(
                        """INSERT INTO users (id,email,email_normalized,display_name,password_hash,site_role,status,
                           created_at,updated_at,github_id,github_login)
                           VALUES (%s,%s,%s,%s,NULL,'member','active',%s,%s,%s,%s)""",
                        (uid(), request["email"], email, request["login"], timestamp, timestamp,
                         request["github_id"], request["login"]),
                    )
                    conn.execute("DELETE FROM github_requests WHERE id=%s", (request_id,))
                audit(conn, principal.user_id, "github.request." + decision, target_type="github_request",
                      target_id=request_id)
        except IntegrityError:
            raise HTTPException(409, "Account already exists") from None
        return {}
