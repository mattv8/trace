"""HTTP account-mode security boundaries."""

from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.store import Store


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


def test_accounts_do_not_accept_legacy_shared_token(identity_db, tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    client = TestClient(create_app(Store(tmp_path), "legacy", identity_db=identity_db), base_url="http://localhost")
    assert client.get("/api/projects", headers={"Authorization": "Bearer legacy"}).status_code == 401


def test_session_csrf_and_personal_token_revocation(identity_db, tmp_path, monkeypatch):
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
    assert client.post("/api/auth/tokens", json={"name": "test"}).status_code == 403
    response = client.post("/api/auth/tokens", json={"name": "test"}, headers=headers)
    assert response.status_code == 200
    token = response.json()["token"]
    token_id = client.get("/api/auth/tokens").json()[0]["id"]
    bearer = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/projects", headers=bearer).status_code == 403
    assert client.get("/mcp", headers=bearer).status_code == 403
    api_client = TestClient(client.app, base_url="http://localhost")
    assert api_client.get("/api/projects", headers=bearer).status_code == 200
    assert api_client.get("/api/admin/users", headers=bearer).status_code == 401
    assert client.delete(f"/api/auth/tokens/{token_id}", headers=headers).status_code == 200
    assert api_client.get("/api/projects", headers=bearer).status_code == 401


def test_mcp_uses_caller_permissions_on_every_request(identity_db, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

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
        return client.post("/api/auth/tokens", json={"name": "test"}).json()["token"]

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
        assert transport.get(snapshot, headers=bearer).status_code in {403, 404}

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
        assert transport.get(snapshot, headers=bearer).json()["manifest"]["revision"] == revision
        assert not tool(second)
        assert tool(second, "preview_generate")
        account = member.get("/api/auth/me").json()["user"]
        assert owner.delete(f"{path}/{account['id']}").status_code == 200
        assert transport.get(snapshot, headers=bearer).status_code in {403, 404}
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


def test_reset_during_token_request_invalidates_issuing_session(identity_db, tmp_path, monkeypatch):
    from tracecad.identity import auth, db

    monkeypatch.setenv("TRACE_PUBLIC_URL", "https://localhost")
    password = "sample credential for testing"
    owner = auth.bootstrap(identity_db, "test@example.org", password, "Owner")
    client = TestClient(create_app(Store(tmp_path), None, identity_db=identity_db),
                        base_url="https://localhost", headers={"X-Trace-Request": "1"})
    assert client.post("/api/auth/login", json={"email": "test@example.org", "password": password}).is_success
    authenticate = auth.authenticate

    def revoke_after_lookup(dsn, request):
        principal = authenticate(dsn, request)
        assert principal.user_id == owner
        with db.connect(dsn, write=True) as conn:
            auth.revoke_all(conn, owner)
        return principal

    monkeypatch.setattr(auth, "authenticate", revoke_after_lookup)
    assert client.post("/api/auth/tokens", json={"name": "stale"}).status_code == 401
    with db.connect(identity_db) as conn:
        assert not conn.execute("SELECT * FROM api_tokens").fetchall()
