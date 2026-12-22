"""Interactive OAuth for hosted MCP: authorization code with PKCE, public clients only.

Discovery (RFC 9728 and RFC 8414), dynamic public client registration (RFC 7591),
explicit consent, one-time codes, rotating refresh tokens, and revocation (RFC 7009).
Access and refresh tokens are opaque; only their SHA-256 hashes are stored.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from html import escape
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urlsplit, urlunsplit

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from tracecad.identity import auth
from tracecad.identity.context import Principal
from tracecad.identity.db import audit, connect, now, uid

logger = logging.getLogger(__name__)

ACCESS_TOKEN_TTL = 3600
REFRESH_TOKEN_TTL = 30 * 24 * 3600
CODE_TTL = 60
CONSENT_TTL = 600
# Immediate lost-response retry window for a rotated refresh token (Ragtime allows at most 10 s).
RETRY_GRACE_SECONDS = 10
MAX_RECENT_ROTATIONS = 256
MAX_BODY_BYTES = 16 * 1024
MAX_REDIRECT_URIS = 10
MAX_REDIRECT_URI_LENGTH = 2048
MAX_DYNAMIC_CLIENTS = 1000
DEFAULT_CLIENT_NAME = "MCP client"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
VERIFIER_PATTERN = re.compile(r"[A-Za-z0-9._~-]{43,128}")
CHALLENGE_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
PAGE_HEADERS = {
    **NO_STORE,
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
    "X-Frame-Options": "DENY",
    # Preserve Origin on the same-origin consent POST without leaking its query to clients.
    "Referrer-Policy": "same-origin",
}


def public_origin() -> str:
    """Return the canonical origin from TRACE_PUBLIC_URL, failing closed when it is unsafe."""
    raw = os.environ.get("TRACE_PUBLIC_URL", "").strip()
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        raise RuntimeError("TRACE_PUBLIC_URL is not a valid origin") from None
    host = parts.hostname or ""
    if (
        parts.scheme not in {"http", "https"}
        or not host
        or parts.username
        or parts.password
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
    ):
        raise RuntimeError("TRACE_PUBLIC_URL must be an absolute http(s) origin")
    if parts.scheme == "http" and host not in LOOPBACK_HOSTS:
        raise RuntimeError("TRACE_PUBLIC_URL must use https unless it is loopback")
    default_port = 443 if parts.scheme == "https" else 80
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != default_port:
        netloc = f"{netloc}:{port}"
    return f"{parts.scheme}://{netloc}"


def _resource() -> str:
    return f"{public_origin()}/mcp"


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _new_secret() -> str:
    return secrets.token_urlsafe(32)


def _s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _is_mcp_path(path: str) -> bool:
    return path == "/mcp" or path.startswith("/mcp/")


def _valid_redirect_uri(value: str) -> bool:
    if not value or len(value) > MAX_REDIRECT_URI_LENGTH:
        return False
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - validates the port
    except ValueError:
        return False
    if parts.fragment or parts.username or parts.password or not parts.hostname:
        return False
    if parts.scheme == "https":
        return True
    return parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS


def _first_values(parsed: dict[str, list[str]]) -> dict[str, str]:
    return {key: values[0] for key, values in parsed.items() if values}


def _form(body: bytes | None) -> dict[str, str] | None:
    if body is None:
        return None
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return _first_values(parse_qs(text, keep_blank_values=True))


def _json_object(body: bytes | None) -> dict | None:
    if body is None:
        return None
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


async def _body(request: Request) -> bytes | None:
    try:
        declared = int(request.headers.get("content-length", "0"))
    except ValueError:
        return None
    if declared > MAX_BODY_BYTES:
        return None
    body = await request.body()
    return body if len(body) <= MAX_BODY_BYTES else None


def _redirect_uri(uri: str, params: dict[str, str | None]) -> str:
    parts = urlsplit(uri)
    extra = [(key, value) for key, value in params.items() if value is not None]
    query = parse_qsl(parts.query, keep_blank_values=True) + extra
    return urlunsplit(parts._replace(query=urlencode(query)))


def _json(status: int, payload: dict) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers=NO_STORE)


def _error_page(status: int, message: str) -> HTMLResponse:
    body = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Authorization failed</title></head>"
        f'<body><main><section id="oauth-error"><h1>Authorization failed</h1><p>{escape(message)}</p></section></main></body></html>'
    )
    return HTMLResponse(body, status_code=status, headers=PAGE_HEADERS)


@dataclass(frozen=True)
class _OAuthError:
    error: str
    description: str


_INVALID_CODE = _OAuthError("invalid_grant", "Authorization code is invalid or expired")
_INVALID_REFRESH = _OAuthError("invalid_grant", "Refresh token is invalid or expired")
_OAUTH_RESOURCE_ERROR = "invalid_target"


@dataclass(frozen=True)
class _Rotation:
    """Process-memory only: the tokens just issued for a rotated refresh token, for one grace window."""

    expires_at: float
    grant_id: str
    successor_hash: str
    payload: dict


_rotations: dict[str, _Rotation] = {}
_rotations_lock = threading.Lock()


def _rotation_key(token: str, client_id: str) -> str:
    return _sha(f"{client_id}\n{token}")


def _remember_rotation(key: str, grant_id: str, payload: dict) -> None:
    current = time.monotonic()
    with _rotations_lock:
        for stale in [k for k, entry in _rotations.items() if entry.expires_at <= current]:
            del _rotations[stale]
        while len(_rotations) >= MAX_RECENT_ROTATIONS:
            del _rotations[next(iter(_rotations))]
        _rotations[key] = _Rotation(
            expires_at=current + RETRY_GRACE_SECONDS,
            grant_id=grant_id,
            successor_hash=_sha(payload["refresh_token"]),
            payload=payload,
        )


def _recall_rotation(key: str, grant_id: str) -> _Rotation | None:
    with _rotations_lock:
        entry = _rotations.get(key)
    if entry is None or entry.grant_id != grant_id or entry.expires_at <= time.monotonic():
        return None
    return entry


@dataclass(frozen=True)
class _AuthRequest:
    client_id: str
    client_name: str
    redirect_uri: str
    code_challenge: str
    state: str | None
    resource: str


class _AuthorizeError(Exception):
    """Validation failure. Redirects only when the redirect_uri is already trusted."""

    def __init__(self, error: str, description: str, redirect_uri: str | None = None, state: str | None = None):
        super().__init__(description)
        self.error = error
        self.description = description
        self.redirect_uri = redirect_uri
        self.state = state

    def response(self) -> Response:
        if self.redirect_uri is None:
            return _error_page(400, self.description)
        params = {"error": self.error, "error_description": self.description, "state": self.state}
        return RedirectResponse(_redirect_uri(self.redirect_uri, params), status_code=302)


def _validate_request(db: str, params: dict[str, str]) -> _AuthRequest:
    resource = _resource()
    client_id = params.get("client_id", "")
    with connect(db) as conn:
        client = conn.execute(
            "SELECT client_name, redirect_uris_json FROM oauth_clients WHERE id = %s",
            (client_id,),
        ).fetchone() if client_id else None
    if client is None:
        raise _AuthorizeError("invalid_client", "Unknown client_id")
    redirect_uri = params.get("redirect_uri", "")
    if redirect_uri not in json.loads(client["redirect_uris_json"]):
        raise _AuthorizeError("invalid_request", "redirect_uri is not registered for this client")

    state = params.get("state") or None

    def reject(error: str, description: str) -> _AuthorizeError:
        return _AuthorizeError(error, description, redirect_uri, state)

    if params.get("response_type") != "code":
        raise reject("unsupported_response_type", "response_type must be code")
    challenge = params.get("code_challenge", "")
    if params.get("code_challenge_method") != "S256" or not CHALLENGE_PATTERN.fullmatch(challenge):
        raise reject("invalid_request", "A PKCE S256 code_challenge is required")
    if params.get("resource", resource) != resource:
        raise reject("invalid_target", "resource must be the Trace MCP endpoint")
    return _AuthRequest(client_id, client["client_name"], redirect_uri, challenge, state, resource)


def _session_principal(db: str, request: Request) -> Principal | None:
    """Browser session only: a bearer header never signs anyone in to the consent screens."""
    if request.headers.get("authorization"):
        return None
    return auth.authenticate(db, request)


def _consent_page(db: str, user_id: str, auth_request: _AuthRequest) -> HTMLResponse:
    token = _new_secret()
    with connect(db, write=True) as conn:
        _prune_expired(conn)
        conn.execute(
            """INSERT INTO oauth_consent_requests
               (id, user_id, client_id, redirect_uri, resource, code_challenge, state,
                token_hash, created_at, expires_at, consumed_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NULL)""",
            (
                uid(),
                user_id,
                auth_request.client_id,
                auth_request.redirect_uri,
                auth_request.resource,
                auth_request.code_challenge,
                auth_request.state,
                _sha(token),
                now(),
                now() + CONSENT_TTL,
            ),
        )
    host = urlsplit(auth_request.redirect_uri).netloc
    body = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Authorize access</title>"
        "<style>body{font-family:system-ui,sans-serif;margin:0;padding:2rem}"
        "main{max-width:32rem;margin:auto}button{font:inherit;padding:.5rem 1rem;margin-right:.5rem}</style>"
        "</head><body><main>"
        '<section id="oauth-consent">'
        f"<h1>Allow {escape(auth_request.client_name)} to use Trace?</h1>"
        "<p>The application can read and change the Trace projects you can access, as you.</p>"
        f"<p>After approval it returns you to <code>{escape(host)}</code>.</p>"
        '<form id="oauth-consent-form" method="post" action="/authorize">'
        f'<input id="oauth-consent-token" type="hidden" name="consent" value="{escape(token)}">'
        '<button id="oauth-deny" type="submit" name="decision" value="deny">Deny</button>'
        '<button id="oauth-allow" type="submit" name="decision" value="allow">Allow</button>'
        "</form></section></main></body></html>"
    )
    return HTMLResponse(body, headers=PAGE_HEADERS)


def _decide(db: str, principal: Principal, token: str, allow: bool) -> Response:
    current = now()
    with connect(db, write=True) as conn:
        auth.lock_session(conn, principal)
        row = conn.execute(
            "SELECT * FROM oauth_consent_requests WHERE token_hash = %s FOR UPDATE",
            (_sha(token),),
        ).fetchone()
        if row is None or row["user_id"] != principal.user_id or row["consumed_at"] is not None or row["expires_at"] <= current:
            return _error_page(400, "This authorization request expired or was already used. Start again from the application.")
        conn.execute("UPDATE oauth_consent_requests SET consumed_at = %s WHERE id = %s", (current, row["id"]))
        audit(
            conn,
            principal.user_id,
            "oauth.consent",
            target_type="oauth_client",
            target_id=row["client_id"],
            source="web",
            outcome="success" if allow else "denied",
        )
        if not allow:
            return RedirectResponse(
                _redirect_uri(row["redirect_uri"], {"error": "access_denied", "state": row["state"]}),
                status_code=303,
            )
        grant_id = uid()
        code = _new_secret()
        conn.execute(
            """INSERT INTO oauth_grants (id, user_id, client_id, resource, scope, created_at, revoked_at)
               VALUES (%s, %s, %s, %s, '', %s, NULL)""",
            (grant_id, principal.user_id, row["client_id"], row["resource"], current),
        )
        conn.execute(
            """INSERT INTO oauth_authorization_codes
               (id, grant_id, code_hash, redirect_uri, code_challenge, created_at, expires_at, consumed_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, NULL)""",
            (uid(), grant_id, _sha(code), row["redirect_uri"], row["code_challenge"], current, current + CODE_TTL),
        )
    return RedirectResponse(_redirect_uri(row["redirect_uri"], {"code": code, "state": row["state"]}), status_code=303)


def _prune_expired(conn) -> None:
    """Bound table growth: drop consent requests and codes past expiry, and expired tokens."""
    current = now()
    conn.execute("DELETE FROM oauth_consent_requests WHERE expires_at <= %s", (current,))
    conn.execute("DELETE FROM oauth_authorization_codes WHERE expires_at <= %s", (current,))
    conn.execute("DELETE FROM oauth_access_tokens WHERE expires_at <= %s", (current,))
    conn.execute("DELETE FROM oauth_refresh_tokens WHERE expires_at <= %s", (current,))


def _register_client(db: str, payload: dict) -> dict | _OAuthError:
    uris = payload.get("redirect_uris")
    if (
        not isinstance(uris, list)
        or not 1 <= len(uris) <= MAX_REDIRECT_URIS
        or not all(isinstance(item, str) and _valid_redirect_uri(item) for item in uris)
    ):
        return _OAuthError("invalid_redirect_uri", "redirect_uris must be HTTPS or loopback HTTP URIs")
    name = payload.get("client_name", DEFAULT_CLIENT_NAME)
    if not isinstance(name, str) or len(name) > 200:
        return _OAuthError("invalid_client_metadata", "client_name must be a string of at most 200 characters")
    name = name.strip() or DEFAULT_CLIENT_NAME
    redirect_uris = list(dict.fromkeys(uris))
    client_id = uid()
    issued = now()
    with connect(db, write=True) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('trace.oauth.clients'))")
        if conn.execute("SELECT count(*) AS total FROM oauth_clients").fetchone()["total"] >= MAX_DYNAMIC_CLIENTS:
            return _OAuthError("too_many_requests", "Too many registered clients")
        conn.execute(
            """INSERT INTO oauth_clients (id, client_name, redirect_uris_json, created_at)
               VALUES (%s, %s, %s, %s)""",
            (client_id, name, json.dumps(redirect_uris), issued),
        )
    return {
        "client_id": client_id,
        "client_id_issued_at": issued,
        "client_name": name,
        "redirect_uris": redirect_uris,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }


def _issue(conn, grant_id: str, current: int) -> dict:
    access = _new_secret()
    refresh = _new_secret()
    conn.execute(
        """INSERT INTO oauth_access_tokens (id, grant_id, token_hash, created_at, expires_at)
           VALUES (%s, %s, %s, %s, %s)""",
        (uid(), grant_id, _sha(access), current, current + ACCESS_TOKEN_TTL),
    )
    conn.execute(
        """INSERT INTO oauth_refresh_tokens (id, grant_id, token_hash, created_at, expires_at, consumed_at)
           VALUES (%s, %s, %s, %s, %s, NULL)""",
        (uid(), grant_id, _sha(refresh), current, current + REFRESH_TOKEN_TTL),
    )
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": ACCESS_TOKEN_TTL,
        "refresh_token": refresh,
    }


def _exchange_code(db: str, form: dict[str, str]) -> dict | _OAuthError:
    code = form.get("code", "")
    client_id = form.get("client_id", "")
    redirect_uri = form.get("redirect_uri", "")
    verifier = form.get("code_verifier", "")
    if not (code and client_id and redirect_uri and verifier):
        return _OAuthError("invalid_request", "code, client_id, redirect_uri and code_verifier are required")
    if not VERIFIER_PATTERN.fullmatch(verifier):
        return _INVALID_CODE
    current = now()
    with connect(db, write=True) as conn:
        row = conn.execute(
            """SELECT c.id, c.grant_id, c.redirect_uri, c.code_challenge, c.expires_at, c.consumed_at,
                      g.client_id, g.user_id, g.resource, g.revoked_at, u.status
               FROM oauth_authorization_codes c
               JOIN oauth_grants g ON g.id = c.grant_id
               JOIN users u ON u.id = g.user_id
               WHERE c.code_hash = %s FOR UPDATE OF c, g""",
            (_sha(code),),
        ).fetchone()
        if row is None:
            return _INVALID_CODE
        if row["consumed_at"] is not None:
            _revoke_grant(conn, row["grant_id"], row["user_id"], current, "code_reuse")
            logger.warning("OAuth authorization code reused; revoked grant %s", row["grant_id"])
            return _OAuthError("invalid_grant", "Authorization code was already used")
        if not _resource_matches(row["resource"], form.get("resource")):
            return _OAuthError(_OAUTH_RESOURCE_ERROR, "resource must be the Trace MCP endpoint of this grant")
        if (
            row["client_id"] != client_id
            or row["redirect_uri"] != redirect_uri
            or not hmac.compare_digest(_s256(verifier), row["code_challenge"])
            or row["expires_at"] <= current
            or row["revoked_at"] is not None
            or row["status"] != "active"
        ):
            return _INVALID_CODE
        conn.execute("UPDATE oauth_authorization_codes SET consumed_at = %s WHERE id = %s", (current, row["id"]))
        audit(conn, row["user_id"], "oauth.issue", target_type="grant", target_id=row["grant_id"], source="mcp",
              metadata={"client_id": client_id})
        return _issue(conn, row["grant_id"], current)


def _refresh(db: str, form: dict[str, str]) -> dict | _OAuthError:
    token = form.get("refresh_token", "")
    client_id = form.get("client_id", "")
    if not token or not client_id:
        return _OAuthError("invalid_request", "refresh_token and client_id are required")
    key = _rotation_key(token, client_id)
    current = now()
    issued: dict | None = None
    with connect(db, write=True) as conn:
        row = conn.execute(
            """SELECT r.id, r.grant_id, r.expires_at, r.consumed_at, g.client_id, g.user_id, g.resource,
                      g.revoked_at, u.status
               FROM oauth_refresh_tokens r
               JOIN oauth_grants g ON g.id = r.grant_id
               JOIN users u ON u.id = g.user_id
               WHERE r.token_hash = %s FOR UPDATE OF r, g""",
            (_sha(token),),
        ).fetchone()
        if row is None or row["client_id"] != client_id:
            return _INVALID_REFRESH
        if row["consumed_at"] is not None:
            retry = _recall_rotation(key, row["grant_id"])
            if retry is not None and _grant_active(conn, row["grant_id"]) and _successor_unconsumed(conn, retry.successor_hash):
                logger.info("OAuth refresh retry replayed the rotation for grant %s", row["grant_id"])
                return dict(retry.payload)
            _revoke_grant(conn, row["grant_id"], row["user_id"], current, "refresh_reuse")
            logger.warning("OAuth refresh token reused; revoked grant %s", row["grant_id"])
            return _OAuthError("invalid_grant", "Refresh token was already used")
        if not _resource_matches(row["resource"], form.get("resource")):
            return _OAuthError(_OAUTH_RESOURCE_ERROR, "resource must be the Trace MCP endpoint of this grant")
        if row["revoked_at"] is not None or row["expires_at"] <= current or row["status"] != "active":
            return _INVALID_REFRESH
        conn.execute("UPDATE oauth_refresh_tokens SET consumed_at = %s WHERE id = %s", (current, row["id"]))
        audit(conn, row["user_id"], "oauth.refresh", target_type="grant", target_id=row["grant_id"], source="mcp",
              metadata={"client_id": client_id})
        issued = _issue(conn, row["grant_id"], current)
    _remember_rotation(key, row["grant_id"], issued)
    return issued


def _grant_active(conn, grant_id: str) -> bool:
    """Recheck the grant and user at retry time, since they may have changed after the first response."""
    grant = conn.execute(
        """SELECT g.revoked_at, u.status FROM oauth_grants g JOIN users u ON u.id = g.user_id
           WHERE g.id = %s""",
        (grant_id,),
    ).fetchone()
    return grant is not None and grant["revoked_at"] is None and grant["status"] == "active"


def _successor_unconsumed(conn, successor_hash: str) -> bool:
    successor = conn.execute(
        "SELECT consumed_at FROM oauth_refresh_tokens WHERE token_hash = %s",
        (successor_hash,),
    ).fetchone()
    return successor is not None and successor["consumed_at"] is None


def _revoke(db: str, token: str, client_id: str | None) -> None:
    if not token:
        return
    digest = _sha(token)
    current = now()
    with connect(db, write=True) as conn:
        grants = conn.execute(
            """SELECT g.id, g.user_id FROM oauth_grants g
               WHERE g.revoked_at IS NULL
                 AND (g.id IN (SELECT grant_id FROM oauth_access_tokens WHERE token_hash = %s)
                      OR g.id IN (SELECT grant_id FROM oauth_refresh_tokens WHERE token_hash = %s))
                 AND (%s::text IS NULL OR g.client_id = %s::text)""",
            (digest, digest, client_id or None, client_id or None),
        ).fetchall()
        for grant in grants:
            _revoke_grant(conn, grant["id"], grant["user_id"], current, "client_revoke")


def _revoke_grant(conn, grant_id: str, user_id: str, current: int, reason: str) -> None:
    conn.execute(
        "UPDATE oauth_grants SET revoked_at = COALESCE(revoked_at, %s) WHERE id = %s",
        (current, grant_id),
    )
    audit(conn, user_id, "oauth.revoke", target_type="grant", target_id=grant_id, source="mcp",
          outcome="denied" if reason.endswith("reuse") or reason == "code_reuse" else "success",
          metadata={"reason": reason})


def _resource_matches(grant_resource: str, requested: str | None) -> bool:
    """The grant and any requested resource must both be this server's canonical /mcp endpoint."""
    canonical = _resource()
    if requested is not None and requested != canonical:
        return False
    return grant_resource == canonical


def authenticate(db: str, request: Request) -> Principal | None:
    """Return the principal for a live OAuth access token bound to this client's /mcp resource."""
    if not _is_mcp_path(request.url.path):
        return None
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer ") or not header[7:].strip():
        return None
    with connect(db) as conn:
        row = conn.execute(
            """SELECT g.user_id, g.resource, g.revoked_at, a.expires_at, u.site_role, u.status
               FROM oauth_access_tokens a
               JOIN oauth_grants g ON g.id = a.grant_id
               JOIN users u ON u.id = g.user_id
               WHERE a.token_hash = %s""",
            (_sha(header[7:].strip()),),
        ).fetchone()
    if (
        row is None
        or row["revoked_at"] is not None
        or row["expires_at"] <= now()
        or row["status"] != "active"
        or row["resource"] != _resource()
    ):
        return None
    return Principal(db=db, user_id=row["user_id"], site_role=row["site_role"], source="mcp")


def challenge(request: Request) -> str:
    """WWW-Authenticate value that points MCP clients at the protected-resource metadata."""
    error = ', error="invalid_token"' if request.headers.get("authorization", "").startswith("Bearer ") else ""
    return f'Bearer resource_metadata="{public_origin()}/.well-known/oauth-protected-resource/mcp"{error}'


def _protected_resource_document() -> dict:
    origin = public_origin()
    return {
        "resource": f"{origin}/mcp",
        "authorization_servers": [origin],
        "scopes_supported": [],
        "bearer_methods_supported": ["header"],
    }


def _authorization_server_document() -> dict:
    origin = public_origin()
    return {
        "issuer": origin,
        "authorization_endpoint": f"{origin}/authorize",
        "token_endpoint": f"{origin}/token",
        "registration_endpoint": f"{origin}/register",
        "revocation_endpoint": f"{origin}/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": [],
    }


def install(app: FastAPI, db: str) -> None:
    """Install OAuth discovery, registration, consent, token, and revocation routes."""
    public_origin()

    async def protected_resource(_request: Request) -> JSONResponse:
        return _json(200, _protected_resource_document())

    async def authorization_server(_request: Request) -> JSONResponse:
        return _json(200, _authorization_server_document())

    async def register(request: Request) -> JSONResponse:
        payload = _json_object(await _body(request))
        if payload is None:
            return _json(400, {"error": "invalid_client_metadata", "error_description": "Expected a JSON object"})
        result = await run_in_threadpool(_register_client, db, payload)
        if isinstance(result, _OAuthError):
            status = 429 if result.error == "too_many_requests" else 400
            return _json(status, {"error": result.error, "error_description": result.description})
        return JSONResponse(result, status_code=201, headers=NO_STORE)

    async def authorize(request: Request) -> Response:
        params = _first_values(parse_qs(request.url.query, keep_blank_values=True))
        try:
            auth_request = await run_in_threadpool(_validate_request, db, params)
        except _AuthorizeError as error:
            return error.response()
        principal = await run_in_threadpool(_session_principal, db, request)
        if principal is None:
            return RedirectResponse("/?authorize=" + quote(request.url.query, safe=""), status_code=302)
        return await run_in_threadpool(_consent_page, db, principal.user_id, auth_request)

    async def decide(request: Request) -> Response:
        form = _form(await _body(request))
        if form is None or not form.get("consent"):
            return _error_page(400, "This authorization request is incomplete. Start again from the application.")
        principal = await run_in_threadpool(_session_principal, db, request)
        if principal is None:
            return _error_page(401, "Sign in, then start the authorization request again.")
        return await run_in_threadpool(_decide, db, principal, form["consent"], form.get("decision") == "allow")

    async def token(request: Request) -> JSONResponse:
        form = _form(await _body(request))
        if form is None:
            return _json(400, {"error": "invalid_request", "error_description": "Malformed or oversized body"})
        grant_type = form.get("grant_type")
        if grant_type == "authorization_code":
            result = await run_in_threadpool(_exchange_code, db, form)
        elif grant_type == "refresh_token":
            result = await run_in_threadpool(_refresh, db, form)
        else:
            return _json(400, {"error": "unsupported_grant_type", "error_description": "Use authorization_code or refresh_token"})
        if isinstance(result, _OAuthError):
            return _json(400, {"error": result.error, "error_description": result.description})
        return _json(200, result)

    async def revoke(request: Request) -> Response:
        form = _form(await _body(request)) or {}
        await run_in_threadpool(_revoke, db, form.get("token", ""), form.get("client_id"))
        return Response(status_code=200, headers=NO_STORE)

    app.add_route("/.well-known/oauth-protected-resource", protected_resource, methods=["GET"], include_in_schema=False)
    app.add_route("/.well-known/oauth-protected-resource/mcp", protected_resource, methods=["GET"], include_in_schema=False)
    app.add_route("/.well-known/oauth-authorization-server", authorization_server, methods=["GET"], include_in_schema=False)
    app.add_route("/register", register, methods=["POST"], include_in_schema=False)
    app.add_route("/authorize", authorize, methods=["GET"], include_in_schema=False)
    app.add_route("/authorize", decide, methods=["POST"], include_in_schema=False)
    app.add_route("/token", token, methods=["POST"], include_in_schema=False)
    app.add_route("/revoke", revoke, methods=["POST"], include_in_schema=False)
