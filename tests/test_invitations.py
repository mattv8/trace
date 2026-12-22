import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from tracecad.identity.context import Principal, bind
from tracecad.identity.db import connect, now


@pytest.fixture
def client(identity_db):
    from tracecad.identity.admin import install

    with connect(identity_db, write=True) as conn:
        conn.execute(
            """INSERT INTO users (id,email,email_normalized,display_name,password_hash,
               site_role,status,created_at,updated_at)
               VALUES ('admin','admin@example.com','admin@example.com','Admin','x',
                       'admin','active',%s,%s)""",
            (now(), now()),
        )
    app = FastAPI()

    @app.middleware("http")
    async def principal(request: Request, call_next):
        role = request.headers.get("x-test-role")
        actor = Principal(identity_db, "admin", role, "web", "session") if role else None
        with bind(actor):
            return await call_next(request)

    install(app, identity_db)
    return TestClient(app)


def test_invitation_single_use_and_duplicate(client):
    headers = {"x-test-role": "admin"}
    response = client.post("/api/admin/invitations", json={"email": " User@Example.com "}, headers=headers)
    assert response.status_code == 200
    token = response.json()["token"]
    assert client.post("/api/admin/invitations", json={"email": "user@example.com"}, headers=headers).status_code == 409
    payload = {"token": token, "display_name": "User", "password": "long-password"}
    assert client.post("/api/auth/accept", json=payload).json() == {}
    assert client.post("/api/auth/accept", json=payload).status_code == 400
    users = client.get("/api/admin/users", headers=headers).json()
    assert any(user["email"] == "user@example.com" and user["site_role"] == "member" for user in users)


def test_admin_session_required_and_no_self_disable(client):
    assert client.get("/api/admin/users").status_code in (401, 403)
    assert client.get("/api/admin/users", headers={"x-test-role": "member"}).status_code == 403
    response = client.post("/api/admin/users/admin/status", json={"status": "disabled"}, headers={"x-test-role": "admin"})
    assert response.status_code == 400


def test_reset_is_one_use_and_revokes_sessions(client, identity_db):
    headers = {"x-test-role": "admin"}
    invite = client.post("/api/admin/invitations", json={"email": "member@example.com"}, headers=headers)
    assert client.post("/api/auth/accept", json={
        "token": invite.json()["token"], "display_name": "Member", "password": "long-password",
    }).status_code == 200
    member = next(user for user in client.get("/api/admin/users", headers=headers).json()
                  if user["email"] == "member@example.com")
    with connect(identity_db, write=True) as conn:
        conn.execute(
            "INSERT INTO sessions VALUES (%s,%s,%s,%s,%s,%s,NULL)",
            ("session", member["id"], "hash", now(), now(), now() + 1000),
        )
    token = client.post(f"/api/admin/users/{member['id']}/reset", headers=headers).json()["token"]
    payload = {"token": token, "password": "new-long-password"}
    assert client.post("/api/auth/reset", json=payload).json() == {}
    assert client.post("/api/auth/reset", json=payload).status_code == 400
    with connect(identity_db) as conn:
        assert conn.execute("SELECT revoked_at FROM sessions WHERE id='session'").fetchone()["revoked_at"]


def test_expired_and_revoked_invitation_rejected(client, identity_db):
    headers = {"x-test-role": "admin"}
    token = client.post("/api/admin/invitations", json={"email": "x@example.com"}, headers=headers).json()["token"]
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE invitations SET expires_at=%s", (now() - 1,))
    assert client.post("/api/auth/accept", json={
        "token": token, "display_name": "X", "password": "long-password",
    }).status_code == 400
    second = client.post("/api/admin/invitations", json={"email": "y@example.com"}, headers=headers).json()["token"]
    invite = next(row for row in client.get("/api/admin/invitations", headers=headers).json()
                  if row["email_normalized"] == "y@example.com")
    assert client.delete(f"/api/admin/invitations/{invite['id']}", headers=headers).json() == {}
    assert client.post("/api/auth/accept", json={
        "token": second, "display_name": "Y", "password": "long-password",
    }).status_code == 400


def test_invalid_payload_does_not_echo_credentials(client):
    response = client.post("/api/auth/reset", json={"token": "secret-token", "password": 123})
    assert response.status_code == 400
    assert "secret-token" not in response.text
