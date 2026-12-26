"""HTTP account-mode security boundaries."""

import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.store import Store


def test_retired_personal_token_cannot_authenticate(identity_db, tmp_path, monkeypatch):
    from tracecad.identity.auth import bootstrap, digest
    from tracecad.identity.db import connect, now

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    user = bootstrap(identity_db, "owner@example.com", "correct horse battery staple", "Owner")
    with connect(identity_db, write=True) as conn:
        conn.execute("INSERT INTO api_tokens VALUES (%s,%s,%s,%s,%s,%s,NULL,NULL,NULL)",
                     ("token", user, "legacy", "legacy", digest("legacy"), now()))
    client = TestClient(create_app(Store(tmp_path), None, identity_db=identity_db), base_url="http://localhost")
    headers = {"Authorization": "Bearer legacy"}
    response = client.get("/api/projects", headers=headers)
    assert response.status_code == 401
    assert "www-authenticate" not in response.headers
    assert response.json()["detail"] == "Sign in to Trace in the browser. Agents use the MCP tools instead, which need no key."
    assert client.get("/mcp", headers=headers).status_code == 401
    assert client.get("/mcp", headers=headers).headers["www-authenticate"].startswith("Bearer")
    assert client.post("/api/auth/login", json={"email": "owner@example.com", "password": "correct horse battery staple"},
                       headers={"X-Trace-Request": "1"}).status_code == 200
    assert client.get("/api/auth/tokens").status_code == 404
    assert client.post("/api/projects", json={}).status_code == 403
    assert client.post("/api/projects", json={}, headers=headers).status_code == 403


@pytest.mark.parametrize("action", ["password", "disable"])
def test_account_changes_revoke_old_token_rows(identity_db, tmp_path, monkeypatch, action):
    from tracecad.identity.auth import bootstrap, digest
    from tracecad.identity.db import connect, now

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    password = "correct horse battery staple"
    bootstrap(identity_db, "admin@example.com", password, "Admin")
    client = TestClient(create_app(Store(tmp_path), None, identity_db=identity_db), base_url="http://localhost",
                        headers={"X-Trace-Request": "1"})
    assert client.post("/api/auth/login", json={"email": "admin@example.com", "password": password}).is_success
    invite = client.post("/api/admin/invitations", json={"email": "member@example.com"}).json()
    member = TestClient(client.app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
    assert member.post("/api/auth/accept", json={"token": invite["token"], "password": password,
                                                  "display_name": "Member"}).is_success
    assert member.post("/api/auth/login", json={"email": "member@example.com", "password": password}).is_success
    member_id = member.get("/api/auth/me").json()["user"]["id"]
    with connect(identity_db, write=True) as conn:
        conn.execute("INSERT INTO api_tokens VALUES (%s,%s,%s,%s,%s,%s,NULL,NULL,NULL)",
                     ("old-token", member_id, "legacy", "legacy", digest("legacy"), now()))
    if action == "password":
        response = member.post("/api/auth/password", json={"current_password": password, "password": "new secure password"})
    else:
        response = client.post(f"/api/admin/users/{member_id}/status", json={"status": "disabled"})
    assert response.is_success, response.text
    with connect(identity_db) as conn:
        assert conn.execute("SELECT revoked_at FROM api_tokens WHERE id='old-token'").fetchone()["revoked_at"] is not None


def test_local_token_gate_can_discover_login_mode(tmp_path):
    client = TestClient(create_app(Store(tmp_path), "local"), base_url="http://localhost")
    assert client.get("/api/auth/me").json() == {"mode": "local"}
    assert client.get("/api/projects").status_code == 401


def test_accounts_reject_unauthenticated_and_cross_site_mutations(identity_db, tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    client = TestClient(create_app(Store(tmp_path), None, identity_db=identity_db), base_url="http://localhost")

    assert client.get("/api/auth/me").json() == {"mode": "accounts", "user": None}
    assert client.get("/api/projects").status_code == 401
    assert client.post("/api/auth/login", json={}).status_code == 403
    assert client.post("/api/auth/login", json={}, headers={"X-Trace-Request": "1", "Origin": "http://evil.test"}).status_code == 403
    assert client.get("/mcp").status_code == 401
    assert client.get("/mcp").headers["www-authenticate"].startswith("Bearer")
    assert client.get("/api/health/ready", headers={"Authorization": "Bearer monitor"}).status_code == 200
    assert client.get("/api/auth/me", headers={"Authorization": ""}).status_code == 200


def test_accounts_do_not_accept_legacy_shared_token(identity_db, tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    client = TestClient(create_app(Store(tmp_path), "legacy", identity_db=identity_db), base_url="http://localhost")
    assert client.get("/api/projects", headers={"Authorization": "Bearer legacy"}).status_code == 401


def test_session_csrf_and_mixed_credentials(identity_db, tmp_path, monkeypatch):
    from tracecad.identity.auth import bootstrap

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    bootstrap(identity_db, "owner@example.com", "correct horse battery staple", "Owner")
    client = TestClient(create_app(Store(tmp_path), None, identity_db=identity_db), base_url="http://localhost")
    headers = {"X-Trace-Request": "1"}
    response = client.post(
        "/api/auth/login",
        json={"email": "owner@example.com", "password": "correct horse battery staple"},
        headers=headers,
    )
    assert response.status_code == 200
    assert client.get("/api/auth/me").json()["user"]["email"] == "owner@example.com"
    assert client.post("/api/auth/logout").status_code == 403
    bearer = {"Authorization": "Bearer example"}
    assert client.get("/api/projects", headers=bearer).status_code == 403
    assert client.get("/mcp", headers=bearer).status_code == 403


def test_mcp_uses_caller_permissions_on_every_request(identity_db, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from mcp_sign_in import access_token

    from tracecad.cli import example
    from tracecad.identity.auth import bootstrap

    monkeypatch.setenv("TRACE_PUBLIC_URL", "https://localhost")
    password = "synthetic test passphrase"
    bootstrap(identity_db, "owner@example.org", password, "Owner")
    app = create_app(Store(tmp_path), None, identity_db=identity_db)
    headers = {"X-Trace-Request": "1"}

    def login(client, email):
        response = client.post("/api/auth/login", json={"email": email, "password": password})
        assert response.status_code == 200
        return access_token(identity_db, client.get("/api/auth/me").json()["user"]["id"], "test")

    with TestClient(app, base_url="https://localhost") as transport:
        owner = TestClient(app, base_url="https://localhost", headers=headers)
        member = TestClient(app, base_url="https://localhost", headers=headers)
        first = login(owner, "owner@example.org")
        email = "member@example.org"
        invite = owner.post("/api/admin/invitations", json={"email": email}).json()
        assert member.post("/api/auth/accept", json={
            "token": invite["token"], "password": password, "display_name": "Member"
        }).status_code == 200
        second = login(member, email)
        name = "led-circuit"
        saved = owner.post("/api/snapshots", json={"design": example(name), "expected": None})
        assert saved.status_code == 200
        revision = saved.json()["revision"]
        snapshot = f"/api/projects/{name}/revisions/{revision}/snapshot"
        bearer = {"Authorization": f"Bearer {second}"}
        assert transport.get(snapshot).status_code == 401
        assert transport.get(snapshot, headers=bearer).status_code == 401
        assert member.get(snapshot).status_code in {403, 404}

        def tool(token, method="project_inspect"):
            result = transport.post("/mcp", headers={
                "Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"
            }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": method, "arguments": {"name": name}}})
            assert result.status_code == 200
            return result.json()["result"]["isError"]

        with ThreadPoolExecutor(2) as pool:
            assert list(pool.map(tool, [first, second] * 2)) == [False, True] * 2
        path = f"/api/projects/{name}/members"
        assert owner.post(path, json={"email": email, "role": "viewer"}).status_code == 200
        assert member.get(snapshot).json()["manifest"]["revision"] == revision
        assert not tool(second)
        assert tool(second, "preview_generate")
        account = member.get("/api/auth/me").json()["user"]
        assert owner.delete(f"{path}/{account['id']}").status_code == 200
        assert member.get(snapshot).status_code in {403, 404}
        assert tool(second)
        assert member.get("/api/onboarding").json()["project_count"] == 0
        assert owner.post(f"/api/projects/{name}/access", json={"general_access": "viewer"}).is_success
        assert not tool(second)
        result = transport.post("/mcp", headers={
            "Authorization": f"Bearer {second}", "Accept": "application/json, text/event-stream"
        }, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "project_list", "arguments": {}}})
        assert result.status_code == 200
        body = result.json()["result"]
        assert not body["isError"]
        assert name in str(body)
        assert "owner_name" not in str(body) and "owner_email" not in str(body)
