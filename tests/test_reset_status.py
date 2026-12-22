import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.identity import admin
from tracecad.identity.auth import bootstrap, digest, recover
from tracecad.identity.db import connect
from tracecad.store import Store

HEADERS = {"X-Trace-Request": "1"}


@pytest.fixture
def reset_client(identity_db, tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    bootstrap(identity_db, "owner@example.com", "correct horse battery staple", "Owner")
    token = recover(identity_db, "owner@example.com")
    client = TestClient(create_app(Store(tmp_path), None, identity_db=identity_db), base_url="http://localhost")
    return client, token


def status(client, token):
    return client.post("/api/auth/reset-status", json={"token": token}, headers=HEADERS)


def test_status_is_nonconsuming_and_does_not_disclose_identity(reset_client, identity_db):
    client, token = reset_client
    with connect(identity_db) as conn:
        deadline = conn.execute("SELECT expires_at FROM password_resets WHERE token_hash=%s", (digest(token),)).fetchone()["expires_at"]
    for _ in range(2):
        response = status(client, token)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"status": "active", "server_time": response.json()["server_time"], "expires_at": deadline}
        assert isinstance(response.json()["server_time"], int)
        assert token not in response.text and "owner" not in response.text
    response = client.post("/api/auth/reset", json={"token": token, "password": "new-long-password"}, headers=HEADERS)
    assert response.status_code == 200
    assert status(client, token).json()["status"] == "invalid"


def test_status_requires_csrf(reset_client):
    client, token = reset_client
    assert client.post("/api/auth/reset-status", json={"token": token}).status_code == 403
    assert client.post("/api/auth/reset-status", json={"token": token}, headers={**HEADERS, "Origin": "https://evil.example"}).status_code == 403


def test_expiry_boundary_and_submission_header(reset_client, identity_db, monkeypatch):
    client, token = reset_client
    with connect(identity_db) as conn:
        deadline = conn.execute("SELECT expires_at FROM password_resets WHERE token_hash=%s", (digest(token),)).fetchone()["expires_at"]
    monkeypatch.setattr(admin, "now", lambda: deadline - 1)
    assert status(client, token).json() == {"status": "active", "server_time": deadline - 1, "expires_at": deadline}
    monkeypatch.setattr(admin, "now", lambda: deadline)
    assert status(client, token).json() == {"status": "expired", "server_time": deadline, "expires_at": deadline}
    response = client.post("/api/auth/reset", json={"token": token, "password": "new-long-password"}, headers=HEADERS)
    assert response.status_code == 400
    assert response.json() == {"detail": "Invalid reset link"}
    assert response.headers["x-trace-reset-status"] == "expired"


@pytest.mark.parametrize("condition", ["unknown", "used", "revoked", "disabled"])
def test_invalid_statuses_and_submission_header(reset_client, identity_db, condition):
    client, token = reset_client
    if condition == "unknown":
        token = "unknown-token"
    else:
        with connect(identity_db, write=True) as conn:
            if condition == "disabled":
                conn.execute("UPDATE users SET status='disabled'")
            else:
                column = {"used": "used_at", "revoked": "revoked_at"}[condition]
                conn.execute(f"UPDATE password_resets SET {column}=1")
    response = status(client, token)
    assert response.status_code == 200
    assert response.json()["status"] == "invalid"
    assert response.json()["expires_at"] is None
    response = client.post("/api/auth/reset", json={"token": token, "password": "new-long-password"}, headers=HEADERS)
    assert response.status_code == 400
    assert response.headers["x-trace-reset-status"] == "invalid"


def test_password_error_has_no_link_status(reset_client):
    client, token = reset_client
    response = client.post("/api/auth/reset", json={"token": token, "password": "x"}, headers=HEADERS)
    assert response.status_code == 400
    assert "x-trace-reset-status" not in response.headers
