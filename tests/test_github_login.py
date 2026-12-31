"""GitHub browser authentication and admission against PostgreSQL."""

import base64
import hashlib
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.identity.auth import bootstrap
from tracecad.identity.db import connect
from tracecad.store import Store

ORIGIN = "http://localhost"
PASSWORD = "correct horse battery staple"
HEADERS = {"X-Trace-Request": "1"}


@pytest.fixture
def browser(identity_db, tmp_path, monkeypatch):
    from tracecad.identity import github

    secret = tmp_path / "github-secret"
    secret.write_text("test-secret")
    monkeypatch.setenv("TRACE_PUBLIC_URL", ORIGIN)
    monkeypatch.setenv("TRACE_GITHUB_CLIENT_ID", "test-client")
    monkeypatch.setenv("TRACE_GITHUB_CLIENT_SECRET_FILE", str(secret))
    monkeypatch.setattr(github, "exchange", lambda code, verifier: github.Identity("123", "octo", "octo@example.com"))
    bootstrap(identity_db, "owner@example.com", PASSWORD, "Owner")
    app = create_app(Store(tmp_path / "store"), None, identity_db=identity_db)
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        yield client


def start(client, intent="login", **extra):
    response = client.post("/api/auth/github/start", json={"intent": intent, **extra}, headers=HEADERS)
    assert response.status_code == 200, response.text
    url = urlsplit(response.json()["url"])
    assert url.scheme == "https" and url.hostname == "github.com"
    query = parse_qs(url.query)
    assert query["scope"] == ["user:email"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"][0]
    return query["state"][0]


def callback(client, state):
    return client.get("/api/auth/github/callback", params={"code": "code", "state": state})


def assert_redirect(response, destination):
    assert response.status_code == 303
    assert response.headers["location"] == destination


def login_owner(client):
    response = client.post("/api/auth/login", json={"email": "owner@example.com", "password": PASSWORD}, headers=HEADERS)
    assert response.status_code == 200, response.text


def test_new_applicant_waits_without_session_and_approved_member_can_login(browser, identity_db):
    assert_redirect(callback(browser, start(browser)), "/?github=waiting")
    assert browser.get("/api/auth/me").json()["user"] is None
    assert "trace_session" not in browser.cookies

    login_owner(browser)
    requests = browser.get("/api/admin/github-requests").json()
    assert len(requests) == 1
    assert (requests[0]["github_id"], requests[0]["login"], requests[0]["email"]) == (
        "123", "octo", "octo@example.com"
    )
    response = browser.post(f"/api/admin/github-requests/{requests[0]['id']}",
                            json={"decision": "approve"}, headers=HEADERS)
    assert response.status_code == 200, response.text
    with connect(identity_db) as conn:
        user = conn.execute("SELECT * FROM users WHERE github_id='123'").fetchone()
    assert user["site_role"] == "member"
    assert user["status"] == "active"
    assert user["password_hash"] is None
    members = browser.get("/api/admin/users").json()
    approved = next(item for item in members if item["id"] == user["id"])
    assert approved["github_login"] == "octo" and not approved["has_password"]
    assert "password_hash" not in approved
    browser.post("/api/auth/logout", headers=HEADERS)
    assert_redirect(callback(browser, start(browser)), "/")
    assert browser.get("/api/auth/me").json()["user"]["id"] == user["id"]
    assert browser.get("/api/admin/github-requests").status_code == 403


def test_expired_state_never_reaches_provider(browser, identity_db, monkeypatch):
    state = start(browser)
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE github_states SET expires_at=0")
    monkeypatch.setattr("tracecad.identity.github.exchange", lambda *_: pytest.fail("expired callback"))
    assert_redirect(callback(browser, state), "/?github=error")
    assert browser.get("/api/auth/me").json()["user"] is None


def test_callback_requires_browser_nonce_and_state_cannot_be_replayed(browser):
    state = start(browser)
    browser.cookies.clear()
    assert_redirect(callback(browser, state), "/?github=error")
    assert browser.get("/api/auth/me").json()["user"] is None
    state = start(browser)
    assert_redirect(callback(browser, state), "/?github=waiting")
    assert_redirect(callback(browser, state), "/?github=error")


def test_stale_tab_cannot_cancel_new_login(browser):
    old = start(browser)
    latest = start(browser)
    assert_redirect(callback(browser, old), "/?github=error")
    assert_redirect(callback(browser, latest), "/?github=waiting")


def test_callback_state_is_bound_to_browser(browser):
    state = start(browser)
    other = TestClient(browser.app, base_url=ORIGIN, follow_redirects=False)
    start(other)
    assert_redirect(callback(other, state), "/?github=error")
    assert_redirect(callback(browser, state), "/?github=waiting")


def test_provider_response_cannot_expire_a_newer_attempt(browser, monkeypatch):
    from tracecad.identity import github

    state = start(browser)
    newer = []
    exchange = github.exchange

    def slow_exchange(code, verifier):
        newer.append(start(browser))
        return exchange(code, verifier)

    monkeypatch.setattr(github, "exchange", slow_exchange)
    assert_redirect(callback(browser, state), "/?github=waiting")
    monkeypatch.setattr(github, "exchange", exchange)
    assert_redirect(callback(browser, newer[0]), "/?github=waiting")


def test_shared_proxy_clients_can_start_login_at_capacity_without_evicting_link(browser, identity_db, monkeypatch):
    monkeypatch.setattr("tracecad.identity.github.MAX_LOGIN_STATES", 1, raising=False)
    login_owner(browser)
    link = start(browser, "link", password=PASSWORD)
    other = TestClient(browser.app, base_url=ORIGIN, follow_redirects=False)
    start(other)
    other.cookies.clear()
    latest = start(other)
    with connect(identity_db) as conn:
        assert conn.execute("SELECT count(*) AS n FROM github_states WHERE intent='login'").fetchone()["n"] == 1
    assert_redirect(callback(other, latest), "/?github=waiting")
    assert_redirect(callback(browser, link), "/?github=linked")


def test_invalid_mcp_request_is_not_saved(browser):
    response = browser.post("/api/auth/github/start", headers=HEADERS,
                            json={"intent": "login", "authorize": "response_type=code&client_id=unknown"})
    assert response.status_code == 400


def test_link_and_verify_are_session_bound_and_keep_existing_session(browser, identity_db):
    login_owner(browser)
    original_session = browser.cookies["trace_session"]
    assert_redirect(callback(browser, start(browser, "link", password=PASSWORD)), "/?github=linked")
    assert browser.cookies["trace_session"] == original_session
    with connect(identity_db) as conn:
        user = conn.execute("SELECT github_id, github_login FROM users WHERE email='owner@example.com'").fetchone()
    assert user == {"github_id": "123", "github_login": "octo"}
    assert_redirect(callback(browser, start(browser, "verify")), "/?github=verified")
    with connect(identity_db) as conn:
        session = conn.execute("SELECT github_verified_at FROM sessions WHERE revoked_at IS NULL").fetchone()
    assert session["github_verified_at"] is not None
    me = browser.get("/api/auth/me").json()
    assert 0 < me["github_verified_until"] - me["server_time"] <= 600
    assert browser.cookies["trace_session"] == original_session


def test_link_requires_current_password_and_session(browser):
    response = browser.post("/api/auth/github/start", json={"intent": "link", "password": PASSWORD}, headers=HEADERS)
    assert response.status_code == 401
    login_owner(browser)
    response = browser.post("/api/auth/github/start", json={"intent": "link", "password": "wrong"}, headers=HEADERS)
    assert response.status_code in {400, 401}


def test_link_callback_cannot_use_revoked_session(browser, identity_db):
    login_owner(browser)
    state = start(browser, "link", password=PASSWORD)
    assert browser.post("/api/auth/logout", headers=HEADERS).status_code == 200
    response = callback(browser, state)
    assert response.status_code in {303, 401}
    assert response.headers.get("location") != "/?github=linked"
    with connect(identity_db) as conn:
        assert conn.execute("SELECT github_id FROM users").fetchone()["github_id"] is None


def test_repeat_application_is_not_duplicated_and_rejection_persists(browser, identity_db):
    assert_redirect(callback(browser, start(browser)), "/?github=waiting")
    assert_redirect(callback(browser, start(browser)), "/?github=waiting")
    login_owner(browser)
    requests = browser.get("/api/admin/github-requests").json()
    assert len(requests) == 1
    response = browser.post(f"/api/admin/github-requests/{requests[0]['id']}",
                            json={"decision": "reject"}, headers=HEADERS)
    assert response.status_code == 200
    browser.post("/api/auth/logout", headers=HEADERS)
    assert_redirect(callback(browser, start(browser)), "/?github=rejected")
    with connect(identity_db) as conn:
        requests = conn.execute("SELECT status FROM github_requests").fetchall()
    assert requests == [{"status": "rejected"}]
    login_owner(browser)
    assert_redirect(callback(browser, start(browser, "link", password=PASSWORD)), "/?github=linked")
    assert browser.post("/api/auth/github/unlink", json={"password": PASSWORD}, headers=HEADERS).is_success
    browser.post("/api/auth/logout", headers=HEADERS)
    assert_redirect(callback(browser, start(browser)), "/?github=rejected")


def test_explicit_link_consumes_existing_request(browser, identity_db):
    assert_redirect(callback(browser, start(browser)), "/?github=waiting")
    login_owner(browser)
    assert_redirect(callback(browser, start(browser, "link", password=PASSWORD)), "/?github=linked")
    with connect(identity_db) as conn:
        assert conn.execute("SELECT count(*) AS n FROM github_requests").fetchone()["n"] == 0


def test_verification_rejects_different_github_identity(browser, identity_db):
    login_owner(browser)
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE users SET github_id='456',github_login='other' WHERE email='owner@example.com'")
    response = callback(browser, start(browser, "verify"))
    assert response.status_code == 303
    assert response.headers["location"] in {"/?github=conflict", "/?github=error"}
    with connect(identity_db) as conn:
        assert conn.execute("SELECT github_verified_at FROM sessions").fetchone()["github_verified_at"] is None


def test_existing_email_is_not_automatically_linked(browser, monkeypatch, identity_db):
    from tracecad.identity import github

    monkeypatch.setattr(github, "exchange", lambda code, verifier: github.Identity("123", "octo", "owner@example.com"))
    assert_redirect(callback(browser, start(browser)), "/?github=conflict")
    with connect(identity_db) as conn:
        assert conn.execute("SELECT github_id FROM users").fetchone()["github_id"] is None
        assert conn.execute("SELECT count(*) AS n FROM github_requests").fetchone()["n"] == 0


def test_disabled_linked_account_cannot_login(browser, identity_db):
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE users SET github_id='123',github_login='octo',status='disabled'")
    assert_redirect(callback(browser, start(browser)), "/?github=error")
    assert browser.get("/api/auth/me").json()["user"] is None


def test_login_preserves_mcp_authorization_query(browser, identity_db):
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE users SET github_id='123',github_login='octo'")
    registered = browser.post("/register", json={"redirect_uris": ["http://localhost:8080/callback"]})
    assert registered.status_code == 201
    challenge = base64.urlsafe_b64encode(hashlib.sha256(b"a" * 43).digest()).rstrip(b"=").decode()
    continuation = urlencode({
        "response_type": "code",
        "client_id": registered.json()["client_id"],
        "redirect_uri": "http://localhost:8080/callback",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": f"{ORIGIN}/mcp",
        "state": "mcp-state",
    })
    state = start(browser, authorize=continuation)
    cancelled = browser.get("/api/auth/github/callback", params={"state": state, "error": "access_denied"})
    retry = parse_qs(urlsplit(cancelled.headers["location"]).query)
    assert retry == {"github": ["error"], "authorize": [continuation]}
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE users SET status='disabled'")
    denied = callback(browser, start(browser, authorize=continuation))
    assert parse_qs(urlsplit(denied.headers["location"]).query) == retry
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE users SET status='active'")
    response = callback(browser, start(browser, authorize=retry["authorize"][0]))
    assert response.status_code == 303
    location = urlsplit(response.headers["location"])
    assert location.path == "/"
    assert parse_qs(location.query)["authorize"] == [continuation]
