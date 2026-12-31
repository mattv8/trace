from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tracecad.identity import admin, auth, context
from tracecad.identity.db import connect, now


@pytest.fixture
def account(identity_db):
    from tracecad.identity import github_methods

    user_id = auth.bootstrap(identity_db, "admin@example.com", "correct password", "Admin")
    timestamp = now()
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE users SET github_id='123',github_login='admin' WHERE id=%s", (user_id,))
        conn.execute(
            "INSERT INTO sessions (id,user_id,token_hash,created_at,last_seen_at,expires_at) VALUES (%s,%s,%s,%s,%s,%s)",
            ("session", user_id, "token", timestamp, timestamp, timestamp + 3600),
        )
    app = FastAPI()
    github_methods.install(app, identity_db)
    admin.install(app, identity_db)

    @app.middleware("http")
    async def principal(request, call_next):
        with context.bind(context.Principal(identity_db, user_id, "admin", "web", "session")):
            return await call_next(request)

    return TestClient(app), identity_db, user_id


def test_unlink_requires_password_and_preserves_password(account):
    client, identity_db, user_id = account
    assert client.post("/api/auth/github/unlink", json={"password": "incorrect"}).status_code == 400
    assert client.post("/api/auth/github/unlink", json={"password": "correct password"}).status_code == 200
    with connect(identity_db) as conn:
        user = conn.execute("SELECT github_id,password_hash FROM users WHERE id=%s", (user_id,)).fetchone()
    assert user["github_id"] is None
    assert auth.verify_password("correct password", user["password_hash"])


def test_last_password_admin_cannot_remove_password(account):
    client, db, user_id = account
    with connect(db, write=True) as conn:
        conn.execute("UPDATE sessions SET github_verified_at=%s WHERE user_id=%s", (now(), user_id))
    assert client.post("/api/auth/github/remove-password", json={"password": "correct password"}).status_code == 409
    with connect(db) as conn:
        assert conn.execute("SELECT password_hash FROM users WHERE id=%s", (user_id,)).fetchone()["password_hash"]


def test_approval_creates_passwordless_member_and_consumes_request(account):
    client, db, _ = account
    with connect(db, write=True) as conn:
        conn.execute(
            "INSERT INTO github_requests (id,github_id,login,email,created_at,status) VALUES (%s,%s,%s,%s,%s,'waiting')",
            ("request", "456", "someone", "person@example.com", now()),
        )
    assert client.get("/api/admin/github-requests").json()[0]["id"] == "request"
    assert client.post("/api/admin/github-requests/request", json={"decision": "approve"}).status_code == 200
    with connect(db) as conn:
        user = conn.execute("SELECT site_role,status,password_hash,github_id FROM users WHERE email=%s",
                            ("person@example.com",)).fetchone()
        assert user == {"site_role": "member", "status": "active", "password_hash": None, "github_id": "456"}
        assert not conn.execute("SELECT id FROM github_requests WHERE id='request'").fetchone()


def test_password_attempts_are_throttled(account):
    client, _, _ = account
    for _ in range(5):
        assert client.post("/api/auth/github/unlink", json={"password": "incorrect"}).status_code == 400
    assert client.post("/api/auth/github/unlink", json={"password": "correct password"}).status_code == 429


def test_removal_and_setting_require_and_consume_verification(account):
    client, db, user_id = account
    with connect(db, write=True) as conn:
        timestamp = now()
        conn.execute(
            """INSERT INTO users (id,email,email_normalized,display_name,password_hash,site_role,status,created_at,updated_at)
               VALUES ('other','other@example.com','other@example.com','Other',%s,'admin','active',%s,%s)""",
            (auth.hash_password("another password"), timestamp, timestamp),
        )
        conn.execute("UPDATE sessions SET github_verified_at=%s WHERE user_id=%s", (timestamp, user_id))
        conn.execute(
            """INSERT INTO sessions (id,user_id,token_hash,created_at,last_seen_at,expires_at,github_verified_at)
               VALUES ('second',%s,'second-token',%s,%s,%s,%s)""",
            (user_id, timestamp, timestamp, timestamp + 3600, timestamp),
        )
        auth.issue_reset(conn, user_id, None)
    assert client.post("/api/auth/github/remove-password", json={"password": "correct password"}).status_code == 200
    with connect(db) as conn:
        assert conn.execute("SELECT password_hash FROM users WHERE id=%s", (user_id,)).fetchone()["password_hash"] is None
        assert conn.execute("SELECT revoked_at FROM password_resets WHERE user_id=%s", (user_id,)).fetchone()["revoked_at"]
        assert all(row["github_verified_at"] is None for row in conn.execute(
            "SELECT github_verified_at FROM sessions WHERE user_id=%s", (user_id,)
        ).fetchall())
    assert client.post("/api/auth/github/set-password", json={"password": "new password 123"}).status_code == 403
    with connect(db, write=True) as conn:
        conn.execute("UPDATE sessions SET github_verified_at=%s WHERE user_id=%s", (now(), user_id))
    assert client.post("/api/auth/github/set-password", json={"password": "new password 123"}).status_code == 200
    with connect(db) as conn:
        encoded = conn.execute("SELECT password_hash FROM users WHERE id=%s", (user_id,)).fetchone()["password_hash"]
        assert all(row["github_verified_at"] is None for row in conn.execute(
            "SELECT github_verified_at FROM sessions WHERE user_id=%s", (user_id,)
        ).fetchall())
    assert auth.verify_password("new password 123", encoded)


def test_approval_email_collision_and_rejection_are_safe(account):
    client, db, _ = account
    with connect(db, write=True) as conn:
        conn.execute(
            "INSERT INTO github_requests (id,github_id,login,email,created_at,status) VALUES (%s,%s,%s,%s,%s,'waiting')",
            ("request", "456", "someone", "ADMIN@example.com", now()),
        )
    assert client.post("/api/admin/github-requests/request", json={"decision": "approve"}).status_code == 409
    assert client.post("/api/admin/github-requests/request", json={"decision": "reject"}).status_code == 200
    with connect(db) as conn:
        assert conn.execute("SELECT status FROM github_requests WHERE id='request'").fetchone()["status"] == "rejected"
    assert client.get("/api/admin/github-requests").json() == []


@pytest.mark.parametrize("change", ["disabled", "revoked", "demoted", "expired", "idle"])
def test_stale_administrator_cannot_enable_account(account, change):
    client, db, user_id = account
    with connect(db, write=True) as conn:
        if change == "disabled":
            conn.execute("UPDATE users SET status='disabled' WHERE id=%s", (user_id,))
        elif change == "revoked":
            conn.execute("UPDATE sessions SET revoked_at=%s WHERE user_id=%s", (now(), user_id))
        elif change == "demoted":
            conn.execute("UPDATE users SET site_role='member' WHERE id=%s", (user_id,))
        elif change == "expired":
            conn.execute("UPDATE sessions SET expires_at=0 WHERE user_id=%s", (user_id,))
        else:
            conn.execute("UPDATE sessions SET last_seen_at=0 WHERE user_id=%s", (user_id,))
    response = client.post(f"/api/admin/users/{user_id}/status", json={"status": "active"})
    assert response.status_code in (401, 403)
    with connect(db) as conn:
        row = conn.execute("SELECT status,site_role FROM users WHERE id=%s", (user_id,)).fetchone()
    assert row["status"] == ("disabled" if change == "disabled" else "active")
    assert row["site_role"] == ("member" if change == "demoted" else "admin")


def test_concurrent_suspension_blocks_inflight_self_enable(account, monkeypatch):
    client, db, user_id = account
    authorized = Event()
    resume = Event()
    original_admin = admin._admin

    def pause_after_authorization():
        principal = original_admin()
        authorized.set()
        assert resume.wait(5)
        return principal

    monkeypatch.setattr(admin, "_admin", pause_after_authorization)
    with ThreadPoolExecutor(max_workers=1) as executor:
        request = executor.submit(client.post, f"/api/admin/users/{user_id}/status", json={"status": "active"})
        try:
            assert authorized.wait(5)
            with connect(db, write=True) as conn:
                conn.execute("UPDATE users SET status='disabled' WHERE id=%s", (user_id,))
                conn.execute("UPDATE sessions SET revoked_at=%s WHERE user_id=%s", (now(), user_id))
        finally:
            resume.set()
        assert request.result(timeout=5).status_code == 401
    with connect(db) as conn:
        assert conn.execute("SELECT status FROM users WHERE id=%s", (user_id,)).fetchone()["status"] == "disabled"
