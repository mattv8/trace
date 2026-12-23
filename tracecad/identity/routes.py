"""Browser account, session and personal token routes."""

import os
import secrets
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Response

from . import recovery
from .context import current
from .db import audit, connect, now, uid
from .payload import fields

DAY = 24 * 60 * 60
SESSION_AGE = 30 * DAY
IDLE_AGE = 7 * DAY


def _principal():
    principal = current()
    if not principal or principal.source != "web" or not principal.session_id:
        raise HTTPException(status_code=401, detail="Sign in required")
    return principal


def _cookie_secure():
    url = urlsplit(os.environ.get("TRACE_PUBLIC_URL", ""))
    return not (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"})


def issue_session(conn, user_id: str) -> str:
    from .auth import digest

    token = secrets.token_urlsafe(32)
    timestamp = now()
    conn.execute(
        """INSERT INTO sessions (id,user_id,token_hash,created_at,last_seen_at,expires_at)
           VALUES (%s,%s,%s,%s,%s,%s)""",
        (uid(), user_id, digest(token), timestamp, timestamp, timestamp + SESSION_AGE),
    )
    conn.execute("UPDATE users SET last_login_at=%s WHERE id=%s", (timestamp, user_id))
    return token


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie("trace_session", token, httponly=True, samesite="lax",
                        secure=_cookie_secure(), max_age=SESSION_AGE)


def install(app, db: str | None) -> None:
    @app.get("/api/auth/me")
    def me():
        if db is None:
            return {"mode": "local"}
        principal = current()
        user = None
        result = {"mode": "accounts"}
        if principal and principal.source == "web":
            with connect(db) as conn:
                user = conn.execute(
                    """SELECT u.id,email,display_name,site_role,status,last_login_at,github_login,
                              password_hash IS NOT NULL AS has_password, s.github_verified_at
                       FROM users u JOIN sessions s ON s.user_id=u.id
                       WHERE u.id=%s AND status='active' AND s.id=%s AND s.revoked_at IS NULL""",
                    (principal.user_id, principal.session_id),
                ).fetchone()
            verified = user.pop("github_verified_at") if user else None
            timestamp = now()
            if verified and verified <= timestamp < verified + github_methods.VERIFY_AGE:
                result.update(server_time=timestamp, github_verified_until=verified + github_methods.VERIFY_AGE)
        result["user"] = user
        if github.enabled():
            result["github_enabled"] = True
        if recovery.configuration():
            result["password_recovery"] = True
        return result

    if db is None:
        return

    from . import admin, github, github_methods
    from .auth import (
        digest,
        hash_password,
        lock_session,
        normalize,
        revoke_all,
        verify_password,
    )

    admin.install(app, db)
    github.install(app, db)
    github_methods.install(app, db)

    @app.post("/api/auth/forgot-password", status_code=202)
    def forgot_password(payload: Annotated[dict, Depends(fields("email"))]):
        recovery.request_reset(db, payload["email"])
        return {}

    @app.post("/api/auth/login")
    def login(response: Response, payload: Annotated[dict, Depends(fields("email", "password"))]):
        email = payload["email"]
        password = payload["password"]
        try:
            email = normalize(email)
        except ValueError:
            email = email.strip().casefold()
        target = digest(email)
        limited = False
        authenticated = False
        with connect(db, write=True) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (target,))
            timestamp = now()
            failures = conn.execute(
                """SELECT count(*) AS count FROM audit_events WHERE action='login'
                   AND outcome='failure' AND target_id=%s AND created_at >= %s""",
                (target, timestamp - 15 * 60),
            ).fetchone()["count"]
            if failures >= 5:
                limited = True
            else:
                user = conn.execute(
                    "SELECT id,password_hash,status FROM users WHERE email_normalized=%s FOR UPDATE",
                    (email,),
                ).fetchone()
                authenticated = bool(user and user["status"] == "active"
                                     and verify_password(password, user["password_hash"]))
                if authenticated:
                    token = issue_session(conn, user["id"])
                audit(conn, user["id"] if authenticated else None, "login", target_type="email",
                      target_id=target, outcome="success" if authenticated else "failure")
        if limited:
            raise HTTPException(status_code=429, detail="Too many attempts")
        if not authenticated:
            raise HTTPException(status_code=401, detail="Invalid credentials")
        set_session_cookie(response, token)
        return {}

    @app.post("/api/auth/logout")
    def logout(response: Response):
        principal = _principal()
        with connect(db, write=True) as conn:
            conn.execute("UPDATE sessions SET revoked_at=%s WHERE id=%s AND user_id=%s AND revoked_at IS NULL",
                         (now(), principal.session_id, principal.user_id))
            audit(conn, principal.user_id, "logout", target_type="session", target_id=principal.session_id)
        response.delete_cookie("trace_session", secure=_cookie_secure(), httponly=True, samesite="lax")
        return {}

    @app.post("/api/auth/logout-all")
    def logout_all(response: Response):
        principal = _principal()
        with connect(db, write=True) as conn:
            conn.execute("UPDATE sessions SET revoked_at=%s WHERE user_id=%s AND revoked_at IS NULL",
                         (now(), principal.user_id))
            audit(conn, principal.user_id, "logout-all")
        response.delete_cookie("trace_session", secure=_cookie_secure(), httponly=True, samesite="lax")
        return {}

    @app.post("/api/auth/password")
    def password_change(response: Response, payload: Annotated[dict, Depends(fields("current_password", "password"))]):
        principal = _principal()
        old_password = payload["current_password"]
        new_password = payload["password"]
        try:
            encoded = hash_password(new_password)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid password") from None
        with connect(db, write=True) as conn:
            user = conn.execute("SELECT password_hash FROM users WHERE id=%s AND status='active' FOR UPDATE",
                                (principal.user_id,)).fetchone()
            if not user:
                raise HTTPException(status_code=401, detail="Invalid credentials")
            if not verify_password(old_password, user["password_hash"]):
                raise HTTPException(status_code=400, detail="Current password is incorrect")
            conn.execute("UPDATE users SET password_hash=%s,updated_at=%s WHERE id=%s",
                         (encoded, now(), principal.user_id))
            revoke_all(conn, principal.user_id)
            audit(conn, principal.user_id, "password.change")
        response.delete_cookie("trace_session", secure=_cookie_secure(), httponly=True, samesite="lax")
        return {}

    @app.get("/api/auth/sessions")
    def sessions():
        principal = _principal()
        timestamp = now()
        with connect(db) as conn:
            rows = conn.execute(
                """SELECT id,created_at,last_seen_at FROM sessions WHERE user_id=%s
                   AND revoked_at IS NULL AND expires_at>%s AND last_seen_at>%s ORDER BY created_at DESC""",
                (principal.user_id, timestamp, timestamp - IDLE_AGE),
            ).fetchall()
        return [{**row, "current": row["id"] == principal.session_id} for row in rows]

    @app.delete("/api/auth/sessions/{session_id}")
    def delete_session(session_id: str):
        principal = _principal()
        with connect(db, write=True) as conn:
            conn.execute("UPDATE sessions SET revoked_at=%s WHERE id=%s AND user_id=%s AND revoked_at IS NULL",
                         (now(), session_id, principal.user_id))
            audit(conn, principal.user_id, "session.revoke", target_type="session", target_id=session_id)
        return {}

    @app.get("/api/auth/grants")
    def grants():
        principal = _principal()
        with connect(db) as conn:
            return conn.execute(
                """SELECT g.id, c.client_name, g.created_at
                   FROM oauth_grants g JOIN oauth_clients c ON c.id = g.client_id
                   WHERE g.user_id = %s AND g.revoked_at IS NULL ORDER BY g.created_at DESC""",
                (principal.user_id,),
            ).fetchall()

    @app.delete("/api/auth/grants/{grant_id}")
    def disconnect(grant_id: str):
        principal = _principal()
        with connect(db, write=True) as conn:
            revoked = conn.execute(
                """UPDATE oauth_grants SET revoked_at=%s
                   WHERE id=%s AND user_id=%s AND revoked_at IS NULL RETURNING id""",
                (now(), grant_id, principal.user_id),
            ).fetchone()
            if revoked:
                audit(conn, principal.user_id, "oauth.revoke", target_type="grant", target_id=grant_id)
        return {}

    @app.get("/api/auth/tokens")
    def tokens():
        principal = _principal()
        with connect(db) as conn:
            return conn.execute(
                """SELECT id,name,token_prefix,created_at,last_used_at,expires_at FROM api_tokens
                   WHERE user_id=%s AND revoked_at IS NULL ORDER BY created_at DESC""",
                (principal.user_id,),
            ).fetchall()

    @app.post("/api/auth/tokens")
    def create_token(payload: Annotated[dict, Depends(fields("name"))]):
        principal = _principal()
        name = payload["name"].strip()
        if not name or len(name) > 256:
            raise HTTPException(status_code=400, detail="Invalid token name")
        token = secrets.token_urlsafe(32)
        timestamp = now()
        token_id = uid()
        with connect(db, write=True) as conn:
            lock_session(conn, principal)
            conn.execute(
                """INSERT INTO api_tokens (id,user_id,name,token_prefix,token_hash,created_at,expires_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (token_id, principal.user_id, name, token[:8], digest(token), timestamp, timestamp + 365 * DAY),
            )
            audit(conn, principal.user_id, "token.create", target_type="token", target_id=token_id)
        return {"token": token}

    @app.delete("/api/auth/tokens/{token_id}")
    def delete_token(token_id: str):
        principal = _principal()
        with connect(db, write=True) as conn:
            conn.execute("UPDATE api_tokens SET revoked_at=%s WHERE id=%s AND user_id=%s AND revoked_at IS NULL",
                         (now(), token_id, principal.user_id))
            audit(conn, principal.user_id, "token.revoke", target_type="token", target_id=token_id)
        return {}
