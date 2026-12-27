import hashlib

import pytest
from starlette.requests import Request

from tracecad.identity import auth, db, routes


def request(path, headers=()):
    return Request({"type": "http", "method": "GET", "path": path, "headers": list(headers)})


def test_password_and_email_helpers():
    assert auth.normalize("  User@Example.COM ") == "user@example.com"
    for email in ("", "a@", "@b", "a b@example.com"):
        with pytest.raises(ValueError):
            auth.normalize(email)
    encoded = auth.hash_password("valid password")
    assert encoded.startswith("$argon2id$")
    assert auth.verify_password("valid password", encoded)
    assert not auth.verify_password("wrong password", encoded)
    assert not auth.verify_password("valid password", "invalid")
    with pytest.raises(ValueError):
        auth.hash_password("short")
    assert auth.digest("abc") == hashlib.sha256(b"abc").hexdigest()


def test_password_limit_rejects_overflow():
    for _ in range(4):
        assert auth._password_slots.acquire(blocking=False)
    try:
        with pytest.raises(auth.HTTPException) as error:
            auth.hash_password("secure password")
        assert error.value.status_code == 429
        with pytest.raises(auth.HTTPException) as error:
            auth.verify_password("secure password", "encoded")
        assert error.value.status_code == 429
    finally:
        for _ in range(4):
            auth._password_slots.release()


def test_bootstrap_recovery_and_revocation(identity_db):
    user = auth.bootstrap(identity_db, "Admin@example.com", "secure password", "Admin")
    with pytest.raises(ValueError):
        auth.bootstrap(identity_db, "other@example.com", "secure password", "Other")
    token = auth.recover(identity_db, "admin@example.com")
    with db.connect(identity_db, write=True) as conn:
        first = conn.execute("SELECT * FROM password_resets WHERE token_hash=%s", (auth.digest(token),)).fetchone()
        assert first["user_id"] == user
        assert first["expires_at"] - first["created_at"] == 1800
        auth.issue_reset(conn, user, None)
        assert conn.execute("SELECT revoked_at FROM password_resets WHERE id=%s", (first["id"],)).fetchone()["revoked_at"]
        auth.revoke_all(conn, user)
        assert not conn.execute("SELECT id FROM password_resets WHERE revoked_at IS NULL").fetchone()


def test_authenticate_cookie_and_bearer(identity_db):
    user = auth.bootstrap(identity_db, "a@example.com", "secure password", "Admin")
    now = db.now()
    with db.connect(identity_db, write=True) as conn:
        conn.execute("INSERT INTO sessions VALUES (%s,%s,%s,%s,%s,%s,NULL)",
                     ("s", user, auth.digest("cookie"), now, now, now + 100))
        conn.execute("INSERT INTO api_tokens VALUES (%s,%s,%s,%s,%s,%s,NULL,NULL,NULL)",
                     ("t", user, "test", "prefix", auth.digest("bearer"), now))
    cookie = [(b"cookie", b"trace_session=cookie")]
    bearer = [(b"authorization", b"Bearer bearer")]
    assert auth.authenticate(identity_db, request("/api/projects", cookie)).session_id == "s"
    assert auth.authenticate(identity_db, request("/mcp", bearer)) is None
    assert auth.authenticate(identity_db, request("/api/auth/me", bearer)) is None
    assert auth.authenticate(identity_db, request("/api/admin/users", bearer)) is None
    with db.connect(identity_db, write=True) as conn:
        conn.execute("UPDATE sessions SET last_seen_at=%s WHERE id='s'", (now - 7 * 86400,))
    assert auth.authenticate(identity_db, request("/api/projects", cookie)) is None
    with db.connect(identity_db, write=True) as conn:
        auth.revoke_all(conn, user)
        assert conn.execute("SELECT revoked_at FROM api_tokens WHERE id='t'").fetchone()["revoked_at"] is not None
        assert conn.execute("SELECT revoked_at FROM sessions WHERE id='s'").fetchone()["revoked_at"] is not None
    assert auth.authenticate(identity_db, request("/api/projects", cookie)) is None
    assert auth.authenticate(identity_db, request("/mcp", bearer)) is None


@pytest.fixture
def browser_session(identity_db):
    user = auth.bootstrap(identity_db, "session@example.com", "secure password", "Admin")
    with db.connect(identity_db, write=True) as conn:
        token = routes.issue_session(conn, user)
        created = conn.execute(
            "SELECT created_at FROM sessions WHERE token_hash=%s", (auth.digest(token),)
        ).fetchone()["created_at"]
    return user, created, request("/api/projects", [(b"cookie", f"trace_session={token}".encode())])


@pytest.mark.parametrize(("seconds_before_cutoff", "accepted"), [(1, True), (0, False)])
def test_session_expires_after_seven_idle_days(identity_db, browser_session, monkeypatch, seconds_before_cutoff, accepted):
    _, created, cookie_request = browser_session
    cutoff = created + 7 * 24 * 60 * 60
    monkeypatch.setattr(db, "now", lambda: cutoff - seconds_before_cutoff)
    assert (auth.authenticate(identity_db, cookie_request) is not None) is accepted


def test_session_expires_after_30_days_despite_activity(identity_db, browser_session, monkeypatch):
    _, created, cookie_request = browser_session
    day = 24 * 60 * 60
    timestamp = created
    monkeypatch.setattr(db, "now", lambda: timestamp)
    for elapsed_days in (6, 12, 18, 24):
        timestamp = created + elapsed_days * day
        assert auth.authenticate(identity_db, cookie_request) is not None
    timestamp = created + 30 * day - 1
    assert auth.authenticate(identity_db, cookie_request) is not None
    timestamp += 1
    assert auth.authenticate(identity_db, cookie_request) is None


def test_revoked_active_session_is_rejected(identity_db, browser_session):
    user, _, cookie_request = browser_session
    assert auth.authenticate(identity_db, cookie_request) is not None
    with db.connect(identity_db, write=True) as conn:
        auth.revoke_all(conn, user)
    assert auth.authenticate(identity_db, cookie_request) is None
