"""Account session endpoint contracts."""

from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_local_me():
    from tracecad.identity.routes import install

    app = FastAPI()
    install(app, None)
    with TestClient(app) as client:
        assert client.get("/api/auth/me").json() == {"mode": "local"}


def test_login_throttles_failures_without_resetting_on_success(identity_db, monkeypatch):
    from tracecad.identity.auth import hash_password
    from tracecad.identity.db import connect, now
    from tracecad.identity.routes import install

    timestamp = now()
    with connect(identity_db, write=True) as conn:
        conn.execute(
            """INSERT INTO users
               (id,email,email_normalized,display_name,password_hash,site_role,status,created_at,updated_at)
               VALUES (%s,%s,%s,%s,%s,'member','active',%s,%s)""",
            ("user", "person@example.com", "person@example.com", "Person",
             hash_password("correct password"), timestamp, timestamp),
        )
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost:8000")
    app = FastAPI()
    install(app, identity_db)
    with TestClient(app) as client:
        url = "/api/auth/login"
        for _ in range(4):
            assert client.post(url, json={"email": " Person@Example.com ", "password": "wrong"}).status_code == 401
        response = client.post(url, json={"email": "person@example.com", "password": "correct password"})
        assert response.status_code == 200
        cookie = response.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie
        assert client.post(url, json={"email": "person@example.com", "password": "wrong"}).status_code == 401
        assert client.post(url, json={"email": "person@example.com", "password": "correct password"}).status_code == 429
