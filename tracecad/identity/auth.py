"""Credential primitives and request authentication for hosted accounts."""

import hashlib
import re
import secrets
from threading import BoundedSemaphore

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException, Request

from . import db
from .context import Principal

_password_slots = BoundedSemaphore(4)
_password_hasher = PasswordHasher()
_idle_seconds = 7 * 24 * 60 * 60
RESET_LIFETIME = 30 * 60


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalize(email: str) -> str:
    if not isinstance(email, str):
        raise ValueError("Invalid email")  # noqa: TRY004
    value = email.strip().casefold()
    if len(value) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+", value):
        raise ValueError("Invalid email")
    return value


def hash_password(password: str) -> str:
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        raise ValueError("Password must contain 12 to 256 characters")
    if not _password_slots.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="Password service busy")
    try:
        return _password_hasher.hash(password)
    finally:
        _password_slots.release()


def verify_password(password: str, encoded: str) -> bool:
    if not isinstance(password, str) or len(password) > 256 or not isinstance(encoded, str):
        return False
    if not _password_slots.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="Password service busy")
    try:
        try:
            return _password_hasher.verify(encoded, password)
        except (VerificationError, InvalidHashError):
            return False
    finally:
        _password_slots.release()


def bootstrap(dsn: str, email: str, password: str, display_name: str) -> str:
    normalized = normalize(email)
    if not isinstance(display_name, str) or not display_name.strip():
        raise ValueError("Display name required")
    password_hash = hash_password(password)
    with db.connect(dsn, write=True) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('trace.identity.bootstrap'))")
        if conn.execute("SELECT id FROM users LIMIT 1").fetchone():
            raise ValueError("An account already exists")
        user_id, timestamp = db.uid(), db.now()
        conn.execute(
            """INSERT INTO users
               (id,email,email_normalized,display_name,password_hash,site_role,status,created_at,updated_at)
               VALUES (%s,%s,%s,%s,%s,'admin','active',%s,%s)""",
            (user_id, email.strip(), normalized, display_name.strip(), password_hash, timestamp, timestamp),
        )
        db.audit(conn, user_id, "account.bootstrap", target_type="user", target_id=user_id, source="cli")
        return user_id


def issue_reset(conn, user_id: str, issued_by: str | None) -> str:
    user = conn.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (user_id,)).fetchone()
    if not user:
        raise ValueError("User not found")
    timestamp = db.now()
    conn.execute(
        "UPDATE password_resets SET revoked_at=%s WHERE user_id=%s AND revoked_at IS NULL AND used_at IS NULL",
        (timestamp, user_id),
    )
    token = secrets.token_urlsafe(32)
    conn.execute(
        """INSERT INTO password_resets (id,user_id,token_hash,issued_by,created_at,expires_at)
           VALUES (%s,%s,%s,%s,%s,%s)""",
        (db.uid(), user_id, digest(token), issued_by, timestamp, timestamp + RESET_LIFETIME),
    )
    return token


def recover(dsn: str, email: str) -> str:
    normalized = normalize(email)
    with db.connect(dsn, write=True) as conn:
        user = conn.execute(
            "SELECT id FROM users WHERE email_normalized=%s AND status='active'", (normalized,)
        ).fetchone()
        if not user:
            raise ValueError("Active user not found")
        token = issue_reset(conn, user["id"], None)
        db.audit(conn, None, "account.recover", target_type="user", target_id=user["id"], source="cli")
        return token


def lock_session(conn, principal: Principal) -> None:
    """Serialize credential issuance with password changes and account suspension."""
    active = conn.execute(
        "SELECT id FROM users WHERE id=%s AND status='active' FOR UPDATE", (principal.user_id,)
    ).fetchone()
    timestamp = db.now()
    if not active or not conn.execute(
        """SELECT id FROM sessions WHERE user_id=%s AND id=%s AND revoked_at IS NULL
           AND expires_at>%s AND last_seen_at>%s FOR UPDATE""",
        (principal.user_id, principal.session_id, timestamp, timestamp - _idle_seconds),
    ).fetchone():
        raise HTTPException(401, "Sign in required")


def revoke_all(conn, user_id: str) -> None:
    timestamp = db.now()
    for table in ("sessions", "api_tokens", "oauth_grants", "password_resets"):
        conn.execute(
            f"UPDATE {table} SET revoked_at=%s WHERE user_id=%s AND revoked_at IS NULL",
            (timestamp, user_id),
        )


def authenticate(dsn: str, request: Request) -> Principal | None:
    path = request.url.path
    mcp = path == "/mcp" or path.startswith("/mcp/")
    authorization = request.headers.get("authorization", "")
    if authorization:
        scheme, separator, token = authorization.partition(" ")
        if not separator or scheme.casefold() != "bearer" or not token.strip():
            return None
        if path in ("/api/auth", "/api/admin") or path.startswith(("/api/auth/", "/api/admin/")):
            return None
        with db.connect(dsn, write=True) as conn:
            row = conn.execute(
                """UPDATE api_tokens AS t SET last_used_at=%s FROM users AS u
                   WHERE t.user_id=u.id AND t.token_hash=%s AND t.revoked_at IS NULL
                     AND (t.expires_at IS NULL OR t.expires_at>%s) AND u.status='active'
                   RETURNING u.id, u.site_role, t.name AS client""",
                (db.now(), digest(token.strip()), db.now()),
            ).fetchone()
        return Principal(dsn, row["id"], row["site_role"], "mcp" if mcp else "api",
                         client=row["client"]) if row else None
    if mcp:
        return None
    token = request.cookies.get("trace_session")
    if not token:
        return None
    timestamp = db.now()
    with db.connect(dsn, write=True) as conn:
        row = conn.execute(
            """UPDATE sessions AS s SET last_seen_at=GREATEST(s.last_seen_at,%s) FROM users AS u
               WHERE s.user_id=u.id AND s.token_hash=%s AND s.revoked_at IS NULL
                 AND s.expires_at>%s AND s.last_seen_at>%s AND u.status='active'
               RETURNING u.id, u.site_role, s.id AS session_id""",
            (timestamp, digest(token), timestamp, timestamp - _idle_seconds),
        ).fetchone()
    return Principal(dsn, row["id"], row["site_role"], "web", row["session_id"]) if row else None
