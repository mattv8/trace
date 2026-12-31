"""Interactive MCP OAuth against a real PostgreSQL identity schema."""

import base64
import hashlib
import re
import secrets
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from tracecad.identity import auth, oauth
from tracecad.identity.db import connect, now, uid

ORIGIN = "https://trace.example"
CLIENT_REDIRECT = "https://client.example/callback"


@pytest.fixture
def client(identity_db, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", ORIGIN)
    app = FastAPI()
    oauth.install(app, identity_db)
    return TestClient(app, base_url=ORIGIN, follow_redirects=False)


def _create_user(db: str, status: str = "active") -> str:
    user_id = uid()
    with connect(db, write=True) as conn:
        conn.execute(
            """INSERT INTO users (id, email, email_normalized, display_name, password_hash,
                                  site_role, status, created_at, updated_at)
               VALUES (%s, %s, %s, 'Test', 'unused', 'member', %s, %s, %s)""",
            (user_id, f"{user_id}@example.com", f"{user_id}@example.com", status, now(), now()),
        )
    return user_id


def _sign_in(db: str, user_id: str) -> dict[str, str]:
    """Create a real sessions row and return the cookie header a browser would send."""
    token = secrets.token_urlsafe(32)
    with connect(db, write=True) as conn:
        conn.execute(
            """INSERT INTO sessions (id, user_id, token_hash, created_at, last_seen_at, expires_at, revoked_at)
               VALUES (%s, %s, %s, %s, %s, %s, NULL)""",
            (uid(), user_id, auth.digest(token), now(), now(), now() + 3600),
        )
    return {"cookie": f"trace_session={token}"}


def _set_user_status(db: str, user_id: str, status: str) -> None:
    with connect(db, write=True) as conn:
        conn.execute("UPDATE users SET status = %s WHERE id = %s", (status, user_id))


def _sql(db: str, query: str, params: tuple = ()):
    with connect(db) as conn:
        return conn.execute(query, params).fetchall()


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _register(client, redirects=(CLIENT_REDIRECT,)) -> str:
    response = client.post("/register", json={"client_name": "Test app", "redirect_uris": list(redirects)})
    assert response.status_code == 201, response.text
    return response.json()["client_id"]


def _authorize_query(client_id: str, challenge: str, *, state: str = "state-1", redirect: str = CLIENT_REDIRECT) -> dict:
    return {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "resource": f"{ORIGIN}/mcp",
    }


def _consent_token(html: str) -> str:
    match = re.search(r'id="oauth-consent-token"[^>]*value="([^"]+)"', html) or re.search(
        r'name="consent" value="([^"]+)"', html
    )
    assert match, html
    return match.group(1)


def _grant_code(client, client_id: str, session: dict, challenge: str) -> dict:
    """Run consent through approval and return the redirect query parameters."""
    page = client.get("/authorize", params=_authorize_query(client_id, challenge), headers=session)
    assert page.status_code == 200, page.text
    response = client.post(
        "/authorize",
        data={"consent": _consent_token(page.text), "decision": "allow"},
        headers=session,
    )
    assert response.status_code == 303, response.text
    location = urlsplit(response.headers["location"])
    assert location.netloc == "client.example"
    return {key: values[0] for key, values in parse_qs(location.query).items()}


def _exchange(client, client_id: str, code: str, verifier: str, **extra):
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": CLIENT_REDIRECT,
        "code_verifier": verifier,
    }
    data.update(extra)
    return client.post("/token", data=data)


def _refresh(client, client_id: str, token: str, **extra):
    data = {"grant_type": "refresh_token", "refresh_token": token, "client_id": client_id}
    data.update(extra)
    return client.post("/token", data=data)


def _issue_tokens(client, identity_db: str, client_id: str | None = None):
    client_id = client_id or _register(client)
    user_id = _create_user(identity_db)
    session = _sign_in(identity_db, user_id)
    verifier, challenge = _pkce()
    params = _grant_code(client, client_id, session, challenge)
    response = _exchange(client, client_id, params["code"], verifier)
    assert response.status_code == 200, response.text
    return {"client_id": client_id, "user_id": user_id, "session": session, "tokens": response.json()}


def _mcp_request(token: str | None, path: str = "/mcp") -> Request:
    headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
    return Request({
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": headers,
        "scheme": "https",
        "server": ("trace.example", 443),
        "query_string": b"",
    })


def test_install_rejects_unsafe_public_origin(monkeypatch):
    for value in ("", "http://trace.example", "https://trace.example/app", "https://u:p@trace.example"):
        monkeypatch.setenv("TRACE_PUBLIC_URL", value)
        with pytest.raises(RuntimeError):
            oauth.install(FastAPI(), "postgresql://unused")


def test_public_origin_is_canonical(monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "HTTPS://Trace.Example:443/")
    assert oauth.public_origin() == "https://trace.example"
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://127.0.0.1:8300")
    assert oauth.public_origin() == "http://127.0.0.1:8300"


def test_discovery_advertises_only_code_and_refresh(client):
    resource = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"] == f"{ORIGIN}/mcp"
    assert resource["authorization_servers"] == [ORIGIN]
    assert client.get("/.well-known/oauth-protected-resource").json()["resource"] == f"{ORIGIN}/mcp"

    metadata = client.get("/.well-known/oauth-authorization-server").json()
    assert metadata["issuer"] == ORIGIN
    assert metadata["grant_types_supported"] == ["authorization_code", "refresh_token"]
    assert metadata["code_challenge_methods_supported"] == ["S256"]
    assert metadata["token_endpoint_auth_methods_supported"] == ["none"]
    assert metadata["authorization_endpoint"] == f"{ORIGIN}/authorize"
    assert metadata["token_endpoint"] == f"{ORIGIN}/token"
    assert metadata["registration_endpoint"] == f"{ORIGIN}/register"
    assert metadata["revocation_endpoint"] == f"{ORIGIN}/revoke"


def test_challenge_points_at_resource_metadata(monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", ORIGIN)
    assert oauth.challenge(_mcp_request(None)) == f'Bearer resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource/mcp"'
    assert oauth.challenge(_mcp_request("expired")).endswith('error="invalid_token"')


def test_register_accepts_https_and_loopback_only(client):
    assert client.post("/register", json={"redirect_uris": ["https://app.example/cb"]}).status_code == 201
    assert client.post("/register", json={"redirect_uris": ["http://127.0.0.1:9999/cb"]}).status_code == 201
    assert client.post("/register", json={"redirect_uris": ["http://localhost/cb"]}).status_code == 201
    for uri in ("http://app.example/cb", "vscode://ext/cb", "https://app.example/cb#frag", "https://u@app.example/cb"):
        response = client.post("/register", json={"redirect_uris": [uri]})
        assert response.status_code == 400, uri
        assert response.json()["error"] == "invalid_redirect_uri"
    assert client.post("/register", json={"redirect_uris": []}).status_code == 400
    assert client.post("/register", json={"redirect_uris": [CLIENT_REDIRECT] * 11}).status_code == 400
    assert client.post("/register", json={"redirect_uris": [CLIENT_REDIRECT], "client_name": "x" * 201}).status_code == 400
    assert client.post("/register", data="not json").status_code == 400


def test_registration_is_capped(client, monkeypatch):
    monkeypatch.setattr(oauth, "MAX_DYNAMIC_CLIENTS", 2)
    _register(client)
    _register(client)
    response = client.post("/register", json={"redirect_uris": [CLIENT_REDIRECT]})
    assert response.status_code == 429
    assert response.json()["error"] == "too_many_requests"


def test_anonymous_authorize_validates_then_redirects_to_sign_in(client):
    client_id = _register(client)
    _, challenge = _pkce()
    query = _authorize_query(client_id, challenge)
    response = client.get("/authorize", params=query)
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith("/?authorize=")
    assert unquote(location.removeprefix("/?authorize=")) == urlencode(query)


def test_invalid_requests_never_reach_sign_in(client):
    client_id = _register(client)
    _, challenge = _pkce()
    bad_redirect = client.get("/authorize", params=_authorize_query(client_id, challenge, redirect="https://evil.example/cb"))
    assert bad_redirect.status_code == 400
    unknown = client.get("/authorize", params=_authorize_query("missing", challenge))
    assert unknown.status_code == 400
    assert re.search(r'id="oauth-error-detail"[^>]*>.*?Unknown client_id', unknown.text, re.DOTALL)
    no_pkce = dict(_authorize_query(client_id, challenge), code_challenge_method="plain")
    response = client.get("/authorize", params=no_pkce)
    assert response.status_code == 302
    assert response.headers["location"].startswith(CLIENT_REDIRECT + "?")
    assert "error=invalid_request" in response.headers["location"]
    assert "state=state-1" in response.headers["location"]
    wrong_resource = dict(_authorize_query(client_id, challenge), resource="https://other.example/mcp")
    assert "error=invalid_target" in client.get("/authorize", params=wrong_resource).headers["location"]


def test_consent_page_has_stable_ids_and_safe_headers(client, identity_db):
    client_id = _register(client)
    user_id = _create_user(identity_db)
    _, challenge = _pkce()
    page = client.get("/authorize", params=_authorize_query(client_id, challenge), headers=_sign_in(identity_db, user_id))
    assert page.status_code == 200
    for element_id in (
        "oauth-gate", "oauth-consent", "oauth-title", "oauth-signed-in", "oauth-details", "oauth-caution",
        "oauth-consent-form", "oauth-consent-token", "oauth-allow", "oauth-deny",
    ):
        assert f'id="{element_id}"' in page.text
    assert f"Signed in as {user_id}@example.com" in page.text
    assert page.headers["referrer-policy"] == "same-origin"
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["content-security-policy"] == (
        "default-src 'none'; style-src 'unsafe-inline'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    )


def test_reused_consent_shows_expired_message(client, identity_db):
    client_id = _register(client)
    user_id = _create_user(identity_db)
    session = _sign_in(identity_db, user_id)
    _, challenge = _pkce()
    page = client.get("/authorize", params=_authorize_query(client_id, challenge), headers=session)
    data = {"consent": _consent_token(page.text), "decision": "deny"}
    assert client.post("/authorize", data=data, headers=session).status_code == 303
    reused = client.post("/authorize", data=data, headers=session)
    assert reused.status_code == 400
    assert "This authorization request expired or was already used." in reused.text
    assert "Start again" not in reused.text


def test_consent_cannot_be_approved_by_another_active_user(client, identity_db):
    client_id = _register(client)
    owner = _sign_in(identity_db, _create_user(identity_db))
    other = _sign_in(identity_db, _create_user(identity_db))
    _, challenge = _pkce()
    page = client.get("/authorize", params=_authorize_query(client_id, challenge), headers=owner)
    assert page.status_code == 200
    data = {"consent": _consent_token(page.text), "decision": "allow"}
    assert client.post("/authorize", data=data, headers=other).status_code == 400
    assert _sql(identity_db, "SELECT id FROM oauth_grants") == []
    assert _sql(identity_db, "SELECT id FROM oauth_authorization_codes") == []
    assert client.post("/authorize", data=data, headers=owner).status_code == 303


def test_authorization_code_round_trip_issues_mcp_bound_bearer(client, identity_db):
    issued = _issue_tokens(client, identity_db)
    body = issued["tokens"]
    assert body["token_type"] == "Bearer"
    assert body["expires_in"] == oauth.ACCESS_TOKEN_TTL
    assert "password" not in str(body)

    principal = oauth.authenticate(identity_db, _mcp_request(body["access_token"]))
    assert principal is not None
    assert principal.user_id == issued["user_id"]
    assert principal.source == "mcp"
    assert principal.db == identity_db
    assert oauth.authenticate(identity_db, _mcp_request(body["access_token"], path="/api/projects")) is None
    assert oauth.authenticate(identity_db, _mcp_request("not-a-token")) is None
    assert oauth.authenticate(identity_db, _mcp_request(None)) is None


def test_issue_is_audited(client, identity_db):
    issued = _issue_tokens(client, identity_db)
    rows = _sql(identity_db, "SELECT action, target_type, source, outcome FROM audit_events WHERE action = 'oauth.issue'")
    assert len(rows) == 1
    assert rows[0]["target_type"] == "grant" and rows[0]["source"] == "mcp" and rows[0]["outcome"] == "success"
    assert issued["tokens"]["refresh_token"]


def test_consent_requires_live_session_and_rejects_disabled_user(client, identity_db):
    client_id = _register(client)
    user_id = _create_user(identity_db)
    session = _sign_in(identity_db, user_id)
    _, challenge = _pkce()
    page = client.get("/authorize", params=_authorize_query(client_id, challenge), headers=session)
    token = _consent_token(page.text)

    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE sessions SET revoked_at = %s WHERE user_id = %s", (now(), user_id))
    revoked = client.post("/authorize", data={"consent": token, "decision": "allow"}, headers=session)
    assert revoked.status_code == 401

    fresh = _sign_in(identity_db, user_id)
    _set_user_status(identity_db, user_id, "disabled")
    disabled = client.post("/authorize", data={"consent": token, "decision": "allow"}, headers=fresh)
    assert disabled.status_code == 401
    assert _sql(identity_db, "SELECT id FROM oauth_grants") == []


def test_consent_rechecks_session_revoked_after_lookup(client, identity_db, monkeypatch):
    client_id = _register(client)
    user_id = _create_user(identity_db)
    session = _sign_in(identity_db, user_id)
    _, challenge = _pkce()
    page = client.get("/authorize", params=_authorize_query(client_id, challenge), headers=session)
    token = _consent_token(page.text)
    original = oauth._session_principal

    def revoke_after_lookup(db, request):
        principal = original(db, request)
        assert principal is not None
        with connect(db, write=True) as conn:
            auth.revoke_all(conn, user_id)
        return principal

    monkeypatch.setattr(oauth, "_session_principal", revoke_after_lookup)
    response = client.post("/authorize", data={"consent": token, "decision": "allow"}, headers=session)
    assert response.status_code == 401
    assert _sql(identity_db, "SELECT id FROM oauth_grants") == []
    assert _sql(identity_db, "SELECT id FROM oauth_authorization_codes") == []


def test_code_replay_revokes_issued_grant(client, identity_db):
    client_id = _register(client)
    user_id = _create_user(identity_db)
    session = _sign_in(identity_db, user_id)
    verifier, challenge = _pkce()
    params = _grant_code(client, client_id, session, challenge)
    access = _exchange(client, client_id, params["code"], verifier).json()["access_token"]
    replay = _exchange(client, client_id, params["code"], verifier)
    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"
    assert oauth.authenticate(identity_db, _mcp_request(access)) is None
    revoke_rows = _sql(identity_db, "SELECT outcome, metadata_json FROM audit_events WHERE action = 'oauth.revoke'")
    assert revoke_rows and revoke_rows[0]["outcome"] == "denied"


def test_wrong_verifier_and_redirect_mismatch_fail_without_consuming(client, identity_db):
    client_id = _register(client, redirects=(CLIENT_REDIRECT, "http://127.0.0.1:7777/cb"))
    user_id = _create_user(identity_db)
    verifier, challenge = _pkce()
    params = _grant_code(client, client_id, _sign_in(identity_db, user_id), challenge)
    other_verifier, _ = _pkce()
    bad = _exchange(client, client_id, params["code"], other_verifier)
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_grant"
    mismatch = _exchange(client, client_id, params["code"], verifier, redirect_uri="http://127.0.0.1:7777/cb")
    assert mismatch.status_code == 400
    good = _exchange(client, client_id, params["code"], verifier)
    assert good.status_code == 200


def test_code_exchange_resource_mismatch_leaves_code_unchanged(client, identity_db):
    client_id = _register(client)
    user_id = _create_user(identity_db)
    verifier, challenge = _pkce()
    params = _grant_code(client, client_id, _sign_in(identity_db, user_id), challenge)

    wrong_param = _exchange(client, client_id, params["code"], verifier, resource="https://other.example/mcp")
    assert wrong_param.status_code == 400 and wrong_param.json()["error"] == "invalid_target"
    assert _sql(identity_db, "SELECT consumed_at FROM oauth_authorization_codes")[0]["consumed_at"] is None

    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE oauth_grants SET resource = %s", ("https://old.example/mcp",))
    wrong_grant = _exchange(client, client_id, params["code"], verifier)
    assert wrong_grant.status_code == 400 and wrong_grant.json()["error"] == "invalid_target"
    assert _sql(identity_db, "SELECT consumed_at FROM oauth_authorization_codes")[0]["consumed_at"] is None
    assert _sql(identity_db, "SELECT revoked_at FROM oauth_grants")[0]["revoked_at"] is None

    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE oauth_grants SET resource = %s", (f"{ORIGIN}/mcp",))
    assert _exchange(client, client_id, params["code"], verifier, resource=f"{ORIGIN}/mcp").status_code == 200


def test_refresh_resource_mismatch_leaves_token_unchanged(client, identity_db):
    issued = _issue_tokens(client, identity_db)
    client_id = issued["client_id"]
    refresh = issued["tokens"]["refresh_token"]

    wrong_param = _refresh(client, client_id, refresh, resource="https://other.example/mcp")
    assert wrong_param.status_code == 400 and wrong_param.json()["error"] == "invalid_target"
    assert _sql(identity_db, "SELECT consumed_at FROM oauth_refresh_tokens")[0]["consumed_at"] is None

    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE oauth_grants SET resource = %s", ("https://old.example/mcp",))
    wrong_grant = _refresh(client, client_id, refresh)
    assert wrong_grant.status_code == 400 and wrong_grant.json()["error"] == "invalid_target"
    assert _sql(identity_db, "SELECT consumed_at FROM oauth_refresh_tokens")[0]["consumed_at"] is None
    assert _sql(identity_db, "SELECT revoked_at FROM oauth_grants")[0]["revoked_at"] is None

    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE oauth_grants SET resource = %s", (f"{ORIGIN}/mcp",))
    assert _refresh(client, client_id, refresh, resource=f"{ORIGIN}/mcp").status_code == 200


def test_refresh_rotates_and_is_audited(client, identity_db):
    issued = _issue_tokens(client, identity_db)
    rotated = _refresh(client, issued["client_id"], issued["tokens"]["refresh_token"])
    assert rotated.status_code == 200, rotated.text
    second = rotated.json()
    assert second["refresh_token"] != issued["tokens"]["refresh_token"]
    assert oauth.authenticate(identity_db, _mcp_request(second["access_token"])) is not None
    rows = _sql(identity_db, "SELECT target_type FROM audit_events WHERE action = 'oauth.refresh'")
    assert len(rows) == 1 and rows[0]["target_type"] == "grant"


def test_lost_response_retry_replays_same_rotation_within_grace(client, identity_db, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(oauth, "time", SimpleNamespace(monotonic=lambda: 100.0))
    issued = _issue_tokens(client, identity_db)
    client_id = issued["client_id"]
    first = issued["tokens"]["refresh_token"]
    rotated = _refresh(client, client_id, first).json()
    retried = _refresh(client, client_id, first)
    assert retried.status_code == 200, retried.text
    assert retried.json() == rotated
    assert oauth.authenticate(identity_db, _mcp_request(rotated["access_token"])) is not None
    assert _sql(identity_db, "SELECT revoked_at FROM oauth_grants")[0]["revoked_at"] is None
    # Plaintext tokens are never persisted: only hashes are in the table.
    stored = str(_sql(identity_db, "SELECT token_hash FROM oauth_refresh_tokens"))
    assert rotated["refresh_token"] not in stored and first not in stored


def test_retry_after_successor_used_revokes_strictly(client, identity_db):
    issued = _issue_tokens(client, identity_db)
    client_id = issued["client_id"]
    first = issued["tokens"]["refresh_token"]
    second = _refresh(client, client_id, first).json()["refresh_token"]
    third = _refresh(client, client_id, second).json()
    replay = _refresh(client, client_id, first)
    assert replay.status_code == 400 and replay.json()["error"] == "invalid_grant"
    assert oauth.authenticate(identity_db, _mcp_request(third["access_token"])) is None
    assert _refresh(client, client_id, third["refresh_token"]).status_code == 400


def test_retry_after_grace_expiry_revokes(client, identity_db, monkeypatch):
    from types import SimpleNamespace

    clock = [100.0]
    monkeypatch.setattr(oauth, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    issued = _issue_tokens(client, identity_db)
    client_id = issued["client_id"]
    first = issued["tokens"]["refresh_token"]
    rotated = _refresh(client, client_id, first).json()
    clock[0] = 100.0 + oauth.RETRY_GRACE_SECONDS - 0.001
    assert _refresh(client, client_id, first).json() == rotated
    clock[0] = 100.0 + oauth.RETRY_GRACE_SECONDS
    late = _refresh(client, client_id, first)
    assert late.status_code == 400 and late.json()["error"] == "invalid_grant"
    assert oauth.authenticate(identity_db, _mcp_request(rotated["access_token"])) is None
    rows = _sql(identity_db, "SELECT outcome FROM audit_events WHERE action = 'oauth.revoke'")
    assert rows and rows[0]["outcome"] == "denied"


def test_retry_refused_after_grant_revoked_or_user_disabled(client, identity_db):
    issued = _issue_tokens(client, identity_db)
    client_id = issued["client_id"]
    first = issued["tokens"]["refresh_token"]
    rotated = _refresh(client, client_id, first).json()
    assert client.post("/revoke", data={"token": rotated["refresh_token"], "client_id": client_id}).status_code == 200
    assert _refresh(client, client_id, first).status_code == 400

    other = _issue_tokens(client, identity_db)
    first_other = other["tokens"]["refresh_token"]
    _refresh(client, other["client_id"], first_other)
    _set_user_status(identity_db, other["user_id"], "disabled")
    assert _refresh(client, other["client_id"], first_other).status_code == 400


def test_refresh_requires_matching_client(client, identity_db):
    issued = _issue_tokens(client, identity_db)
    other_id = _register(client)
    refresh = issued["tokens"]["refresh_token"]
    assert _refresh(client, other_id, refresh).status_code == 400
    assert _refresh(client, issued["client_id"], refresh).status_code == 200


def test_bearer_never_signs_in_to_authorize(client, identity_db):
    issued = _issue_tokens(client, identity_db)
    _, challenge = _pkce()
    headers = {"authorization": f"Bearer {issued['tokens']['access_token']}"}
    headers.update(issued["session"])
    response = client.get("/authorize", params=_authorize_query(issued["client_id"], challenge), headers=headers)
    assert response.status_code == 302
    assert response.headers["location"].startswith("/?authorize=")
    assert not re.search(r'id="oauth-consent"', response.text)


def test_disabled_user_loses_access_and_refresh(client, identity_db):
    issued = _issue_tokens(client, identity_db)
    tokens = issued["tokens"]
    assert oauth.authenticate(identity_db, _mcp_request(tokens["access_token"])) is not None
    _set_user_status(identity_db, issued["user_id"], "disabled")
    assert oauth.authenticate(identity_db, _mcp_request(tokens["access_token"])) is None
    assert _refresh(client, issued["client_id"], tokens["refresh_token"]).status_code == 400


def test_revocation_by_other_agent_stops_tokens(client, identity_db):
    issued = _issue_tokens(client, identity_db)
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE oauth_grants SET revoked_at = %s WHERE user_id = %s", (now(), issued["user_id"]))
    assert oauth.authenticate(identity_db, _mcp_request(issued["tokens"]["access_token"])) is None


def test_revoke_endpoint_revokes_grant_for_its_client_and_is_audited(client, identity_db):
    issued = _issue_tokens(client, identity_db)
    client_id = issued["client_id"]
    other_id = _register(client)
    tokens = issued["tokens"]

    wrong_client = client.post("/revoke", data={"token": tokens["refresh_token"], "client_id": other_id})
    assert wrong_client.status_code == 200
    assert oauth.authenticate(identity_db, _mcp_request(tokens["access_token"])) is not None

    assert client.post("/revoke", data={"token": tokens["access_token"], "client_id": client_id}).status_code == 200
    assert oauth.authenticate(identity_db, _mcp_request(tokens["access_token"])) is None
    rows = _sql(identity_db, "SELECT target_type, outcome FROM audit_events WHERE action = 'oauth.revoke'")
    assert len(rows) == 1 and rows[0]["target_type"] == "grant" and rows[0]["outcome"] == "success"


def test_password_and_client_credentials_grants_are_rejected(client):
    for grant in ("password", "client_credentials"):
        response = client.post("/token", data={"grant_type": grant, "username": "a", "password": "b"})
        assert response.status_code == 400
        assert response.json()["error"] == "unsupported_grant_type"
