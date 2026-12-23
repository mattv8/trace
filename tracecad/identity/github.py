"""GitHub browser sign-in, independent of Trace's MCP authorization server."""

import base64
import hashlib
import logging
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

import httpx
import psycopg
from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from .auth import digest, lock_session, normalize
from .context import current
from .db import audit, connect, now, uid
from .github_methods import check_password
from .oauth import public_origin, valid_continuation
from .payload import fields
from .routes import _cookie_secure, _principal, issue_session, set_session_cookie

CALLBACK = "/api/auth/github/callback"
COOKIE = "trace_github_browser"
STATE_LIFETIME = 600
MAX_LOGIN_STATES = 4096
MAX_WAITING = 500
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Identity:
    github_id: str
    login: str
    email: str | None


def _secret() -> str:
    return Path(os.environ["TRACE_GITHUB_CLIENT_SECRET_FILE"]).read_text().strip()


def enabled() -> bool:
    if not os.environ.get("TRACE_GITHUB_CLIENT_ID") or not os.environ.get("TRACE_GITHUB_CLIENT_SECRET_FILE"):
        return False
    try:
        return bool(public_origin() and _secret())
    except (OSError, RuntimeError, UnicodeError):
        return False


def exchange(code: str, verifier: str) -> Identity:
    with httpx.Client(timeout=10, headers={"Accept": "application/json"}) as client:
        grant = client.post("https://github.com/login/oauth/access_token", data={
            "client_id": os.environ["TRACE_GITHUB_CLIENT_ID"], "client_secret": _secret(),
            "code": code, "code_verifier": verifier, "redirect_uri": public_origin() + CALLBACK,
        }).raise_for_status().json()
        token = grant.get("access_token") if isinstance(grant, dict) else None
        if not token or not isinstance(token, str):
            raise ValueError("Invalid GitHub grant")
        client.headers["Authorization"] = f"Bearer {token}"
        user = client.get("https://api.github.com/user").raise_for_status().json()
        if (not isinstance(user, dict) or type(user.get("id")) is not int or user["id"] <= 0
                or not isinstance(user.get("login"), str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", user["login"])):
            raise ValueError("Invalid GitHub identity")
        return Identity(str(user["id"]), user["login"], _primary_email(client))


def _primary_email(client: httpx.Client) -> str | None:
    # Only new applicants need an email. A linked numeric ID remains authoritative.
    try:
        emails = client.get("https://api.github.com/user/emails").raise_for_status().json()
        if not isinstance(emails, list):
            raise TypeError("Invalid GitHub email response")
        return next((normalize(row.get("email")) for row in emails if isinstance(row, dict)
                     and row.get("primary") is True and row.get("verified") is True), None)
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        logger.warning("GitHub primary email lookup failed: %s", type(exc).__name__)
        return None


def _reserve_attempt(conn, request: Request, session_id: str | None) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('trace.github.states'))")
    conn.execute("DELETE FROM github_states WHERE expires_at<=%s OR browser_hash=%s OR session_id=%s",
                 (now(), digest(request.cookies.get(COOKIE, "")), session_id))
    # One attempt per browser/session. Behind a proxy the peer is shared, so
    # rotate abandoned anonymous attempts rather than locking out all visitors.
    if session_id is None:
        conn.execute(
            """DELETE FROM github_states WHERE state_hash IN (
                 SELECT state_hash FROM github_states WHERE intent='login'
                 ORDER BY sequence DESC OFFSET %s)""", (MAX_LOGIN_STATES - 1,),
        )


def _start(db: str, data: dict, request: Request, response: Response) -> dict:
    if not enabled():
        raise HTTPException(404, "GitHub is unavailable")
    intent = data["intent"]
    if intent not in {"login", "link", "verify"}:
        raise HTTPException(400, "Invalid sign-in method")
    continuation = data.get("authorize", "")
    if continuation and (intent != "login" or len(continuation) > 8192
                         or not valid_continuation(db, continuation)):
        raise HTTPException(400, "Invalid authorization request")
    session_id = None
    if intent != "login":
        session_id = _principal().session_id
        if intent == "link":
            check_password(db, data.get("password", ""))
    elif current():
        raise HTTPException(409, "Already signed in")

    state, browser, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    with connect(db, write=True) as conn:
        _reserve_attempt(conn, request, session_id)
        conn.execute(
            """INSERT INTO github_states (state_hash,browser_hash,verifier,intent,session_id,authorize,expires_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (digest(state), digest(browser), verifier, intent, session_id, continuation, now() + STATE_LIFETIME),
        )
    response.set_cookie(COOKIE, browser, path="/api/auth/github", secure=_cookie_secure(), httponly=True,
                        samesite="lax", max_age=STATE_LIFETIME)
    return {"url": "https://github.com/login/oauth/authorize?" + urlencode({
        "client_id": os.environ["TRACE_GITHUB_CLIENT_ID"], "redirect_uri": public_origin() + CALLBACK,
        "scope": "user:email", "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
        "prompt": "select_account",
    })}


def _redirect(result: str = "", authorize: str = "") -> RedirectResponse:
    params = {}
    if result:
        params["github"] = result
    if authorize:
        params["authorize"] = authorize
    # State is consumed in PostgreSQL. Let the nonce expire: clearing it here
    # could remove a newer attempt's cookie while this response is in flight.
    return RedirectResponse("/?" + urlencode(params) if params else "/", status_code=303,
                            headers={"Referrer-Policy": "no-referrer"})


def _request_access(conn, identity: Identity) -> str:
    previous = conn.execute("SELECT status FROM github_requests WHERE github_id=%s FOR UPDATE",
                            (identity.github_id,)).fetchone()
    if previous:
        return previous["status"]
    if not identity.email:
        return "error"
    if conn.execute("SELECT 1 FROM users WHERE email_normalized=%s", (normalize(identity.email),)).fetchone():
        return "conflict"
    if conn.execute("SELECT count(*) AS n FROM github_requests WHERE status='waiting'").fetchone()["n"] >= MAX_WAITING:
        return "error"
    request_id = uid()
    conn.execute(
        """INSERT INTO github_requests (id,github_id,login,email,created_at,status)
           VALUES (%s,%s,%s,%s,%s,'waiting')""",
        (request_id, identity.github_id, identity.login, identity.email, now()),
    )
    audit(conn, None, "github.request", target_type="github_request", target_id=request_id)
    return "waiting"


def _finish(conn, state: dict, identity: Identity) -> RedirectResponse:
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('trace.github.admission'))")
    if state["intent"] == "login":
        user = conn.execute("SELECT id,status FROM users WHERE github_id=%s FOR UPDATE",
                            (identity.github_id,)).fetchone()
        if not user:
            return _redirect(_request_access(conn, identity), state["authorize"])
        if user["status"] != "active":
            return _redirect("error", state["authorize"])
        conn.execute("UPDATE users SET github_login=%s WHERE id=%s", (identity.login, user["id"]))
        response = _redirect(authorize=state["authorize"])
        set_session_cookie(response, issue_session(conn, user["id"]))
        audit(conn, user["id"], "github.login")
        return response

    principal = _principal()
    lock_session(conn, principal)
    if state["intent"] == "verify":
        if not conn.execute("SELECT 1 FROM users WHERE id=%s AND github_id=%s",
                            (principal.user_id, identity.github_id)).fetchone():
            return _redirect("conflict")
        conn.execute("UPDATE sessions SET github_verified_at=%s WHERE id=%s", (now(), principal.session_id))
        audit(conn, principal.user_id, "github.verify")
        return _redirect("verified")
    if not conn.execute(
        """UPDATE users SET github_id=%s,github_login=%s,updated_at=%s
           WHERE id=%s AND github_id IS NULL AND password_hash IS NOT NULL""",
        (identity.github_id, identity.login, now(), principal.user_id),
    ).rowcount:
        return _redirect("conflict")
    conn.execute("DELETE FROM github_requests WHERE github_id=%s AND status='waiting'", (identity.github_id,))
    audit(conn, principal.user_id, "github.link", target_type="github", target_id=identity.github_id)
    return _redirect("linked")


def install(app, db: str) -> None:
    @app.post("/api/auth/github/start")
    def start(request: Request, response: Response, data: Annotated[dict, Depends(fields("intent"))]):
        return _start(db, data, request, response)

    @app.get(CALLBACK)
    def callback(request: Request):
        browser = request.cookies.get(COOKIE)
        state = request.query_params.get("state")
        if not browser or not state or not enabled():
            return _redirect("error")
        with connect(db, write=True) as conn:
            row = conn.execute(
                """DELETE FROM github_states WHERE state_hash=%s AND browser_hash=%s AND expires_at>%s
                   RETURNING *""", (digest(state), digest(browser), now()),
            ).fetchone()
        principal = current()
        code = request.query_params.get("code")
        if not row or row["session_id"] != (principal.session_id if principal else None):
            return _redirect("error")
        if not code or "error" in request.query_params:
            return _redirect("error", row["authorize"])
        stage = "identity exchange"
        try:
            identity = exchange(code, row["verifier"])
            stage = "account authorization"
            with connect(db, write=True) as conn:
                return _finish(conn, row, identity)
        except psycopg.errors.UniqueViolation:
            return _redirect("conflict")
        except (httpx.HTTPError, OSError, ValueError, TypeError, HTTPException) as exc:
            logger.warning("GitHub %s failed: %s", stage, type(exc).__name__)
            return _redirect("error", row["authorize"])
