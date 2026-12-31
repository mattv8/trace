import queue
import threading

import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.identity.auth import bootstrap, digest, recover
from tracecad.identity.db import connect
from tracecad.store import Store


@pytest.fixture
def recovery_client(identity_db, tmp_path, monkeypatch):
    from tracecad.identity import mail, recovery

    workers = []

    class JoiningThread(threading.Thread):
        def start(self):
            super().start()
            workers.append(self)
            self.join(timeout=5)
            assert not self.is_alive()

    monkeypatch.setattr(recovery, "Thread", JoiningThread)
    monkeypatch.setattr(recovery, "_request_count", 0, raising=False)
    monkeypatch.setattr(recovery, "_invalid_config_logged", False, raising=False)
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    monkeypatch.setattr(mail, "settings", lambda: object())
    messages = queue.Queue()
    monkeypatch.setattr(mail, "send_reset", lambda settings, recipient, url, expires_at: messages.put((recipient, url, expires_at)))
    bootstrap(identity_db, "owner@example.com", "correct horse battery staple", "Owner")
    client = TestClient(create_app(Store(tmp_path), None, identity_db=identity_db), base_url="http://localhost")
    try:
        yield client, messages
    finally:
        for worker in workers:
            worker.join(timeout=5)
            assert not worker.is_alive()


def request(client, email):
    return client.post("/api/auth/forgot-password", json={"email": email}, headers={"X-Trace-Request": "1"})


def test_recovery_delivery_and_redemption(recovery_client, identity_db):
    client, messages = recovery_client
    assert client.get("/api/auth/me").json()["password_recovery"] is True
    response = request(client, " Owner@Example.com ")
    assert response.status_code == 202 and response.json() == {}
    recipient, url, expires_at = messages.get(timeout=5)
    assert recipient == "owner@example.com"
    assert url.startswith("http://localhost/#/reset/")
    token = url.rsplit("/", 1)[1]
    with connect(identity_db) as conn:
        rows = conn.execute("SELECT token_hash, expires_at FROM password_resets").fetchall()
    assert [row["token_hash"] for row in rows] == [digest(token)]
    assert expires_at == rows[0]["expires_at"]
    assert all(token not in str(row) for row in rows)
    payload = {"token": token, "password": "new-long-password"}
    headers = {"X-Trace-Request": "1"}
    assert client.post("/api/auth/reset", json=payload, headers=headers).status_code == 200
    assert client.post("/api/auth/reset", json=payload, headers=headers).status_code == 400


def test_github_only_requires_operator_recovery_and_reset_disconnects_github(recovery_client, identity_db):
    client, messages = recovery_client
    with connect(identity_db, write=True) as conn:
        conn.execute("""UPDATE users SET password_hash=NULL,github_id='123',github_login='octo',
                        site_role='member'""")
    assert request(client, "owner@example.com").status_code == 202
    assert messages.empty()
    token = recover(identity_db, "owner@example.com")
    headers = {"X-Trace-Request": "1"}
    password = "new-long-password"
    assert client.post("/api/auth/reset", json={"token": token, "password": password}, headers=headers).is_success
    assert client.post("/api/auth/login", json={"email": "owner@example.com", "password": password},
                       headers=headers).is_success
    user = client.get("/api/auth/me").json()["user"]
    assert user["has_password"] and user["github_login"] is None
    with connect(identity_db) as conn:
        assert conn.execute("SELECT github_id FROM users").fetchone()["github_id"] is None


def test_unknown_disabled_and_csrf(recovery_client, identity_db):
    client, messages = recovery_client
    assert client.post("/api/auth/forgot-password", json={"email": "owner@example.com"}).status_code == 403
    assert request(client, "missing@example.com").status_code == 202
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE users SET status='disabled'")
    assert request(client, "owner@example.com").status_code == 202
    assert messages.empty()


def test_repeated_requests_preserve_manual_link_and_rate_limit(recovery_client, identity_db):
    client, messages = recovery_client
    manual = recover(identity_db, "owner@example.com")
    for _ in range(10):
        assert request(client, "owner@example.com").status_code == 202
    delivered = [messages.get(timeout=5) for _ in range(3)]
    assert len(delivered) == 3
    assert messages.empty()
    with connect(identity_db) as conn:
        count = conn.execute("SELECT count(*) AS n FROM password_resets").fetchone()["n"]
    assert count == 4
    response = client.post("/api/auth/reset", json={"token": manual, "password": "new-long-password"},
                           headers={"X-Trace-Request": "1"})
    assert response.status_code == 200


def test_delivery_failure_keeps_manual_link(recovery_client, identity_db, monkeypatch, caplog):
    from tracecad.identity import mail, recovery

    client, _ = recovery_client
    logged = threading.Event()
    original_warning = recovery._logger.warning
    attempted = []

    def warning(message):
        original_warning(message)
        logged.set()

    def fail(settings, recipient, url, expires_at):
        attempted.append(url.rsplit("/", 1)[1])
        raise OSError("SMTP failure containing secret credential")

    monkeypatch.setattr(recovery._logger, "warning", warning)
    monkeypatch.setattr(mail, "send_reset", fail)
    manual = recover(identity_db, "owner@example.com")
    assert request(client, "owner@example.com").status_code == 202
    assert logged.wait(5)
    with connect(identity_db) as conn:
        row = conn.execute("SELECT revoked_at FROM password_resets WHERE token_hash=%s",
                           (digest(attempted[0]),)).fetchone()
    assert row["revoked_at"] is not None
    response = client.post("/api/auth/reset", json={"token": manual, "password": "new-long-password"},
                           headers={"X-Trace-Request": "1"})
    assert response.status_code == 200
    assert "Password recovery email delivery failed" in caplog.text
    assert "secret credential" not in caplog.text


def test_global_limit_is_shared_across_recipients(recovery_client, identity_db, monkeypatch):
    from tracecad.identity import recovery

    client, messages = recovery_client
    monkeypatch.setattr(recovery, "GLOBAL_LIMIT", 2)
    with connect(identity_db, write=True) as conn:
        conn.execute(
            """INSERT INTO users (id,email,email_normalized,display_name,password_hash,site_role,status,created_at,updated_at)
               SELECT 'second','second@example.com','second@example.com',display_name,password_hash,
                      'member','active',created_at,updated_at FROM users WHERE email='owner@example.com'"""
        )
    assert request(client, "one@example.com").status_code == 202
    assert request(client, "two@example.com").status_code == 202
    assert request(client, "owner@example.com").status_code == 202
    assert request(client, "second@example.com").status_code == 202
    assert request(client, "owner@example.com").status_code == 202
    assert {messages.get_nowait()[0] for _ in range(2)} == {"owner@example.com", "second@example.com"}
    assert messages.empty()


def test_disabled_configuration_hides_capability(recovery_client, monkeypatch):
    from tracecad.identity import mail

    client, messages = recovery_client
    monkeypatch.setattr(mail, "settings", lambda: None)
    assert "password_recovery" not in client.get("/api/auth/me").json()
    assert request(client, "owner@example.com").status_code == 202
    assert messages.empty()


def test_public_origin_is_canonical(recovery_client, monkeypatch):
    client, messages = recovery_client
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://LOCALHOST:80/")
    assert request(client, "owner@example.com").status_code == 202
    assert messages.get(timeout=5)[1].startswith("http://localhost/#/reset/")


def test_account_lookup_does_not_block_response(recovery_client, monkeypatch):
    from tracecad.identity import recovery

    client, messages = recovery_client
    workers = []

    def thread(*args, **kwargs):
        worker = threading.Thread(*args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(recovery, "Thread", thread)
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    original_connect = recovery.connect

    def blocked_connect(*args, **kwargs):
        entered.set()
        release.wait(5)
        try:
            return original_connect(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(recovery, "connect", blocked_connect)
    try:
        assert request(client, "owner@example.com").status_code == 202
        assert entered.wait(5)
        assert messages.empty()
    finally:
        release.set()
        for worker in workers:
            worker.join(timeout=5)
            assert not worker.is_alive()
    assert finished.wait(5)
    assert messages.get(timeout=5)[0] == "owner@example.com"


def test_invalid_mail_settings_logged_once(recovery_client, monkeypatch, caplog):
    from tracecad.identity import mail

    client, _ = recovery_client

    def invalid():
        raise ValueError("secret credential")

    monkeypatch.setattr(mail, "settings", invalid)
    assert request(client, "owner@example.com").status_code == 202
    assert request(client, "missing@example.com").status_code == 202
    assert caplog.text.count("Invalid password recovery mail configuration") == 1
    assert "secret credential" not in caplog.text


def test_anonymous_load_limit_applies_to_unknown_and_active(recovery_client, monkeypatch):
    from tracecad.identity import recovery

    client, messages = recovery_client
    monkeypatch.setattr(recovery, "REQUEST_LIMIT", 2)
    assert request(client, "missing@example.com").status_code == 202
    assert request(client, "owner@example.com").status_code == 202
    assert request(client, "owner@example.com").status_code == 202
    assert messages.get_nowait()[0] == "owner@example.com"
    assert messages.empty()


def test_work_is_bounded_when_workers_are_busy(recovery_client, monkeypatch):
    from tracecad.identity import recovery

    client, _ = recovery_client
    workers = []
    release = threading.Event()
    entered = threading.Event()
    original_connect = recovery.connect

    def thread(*args, **kwargs):
        worker = threading.Thread(*args, **kwargs)
        workers.append(worker)
        return worker

    def blocked_connect(*args, **kwargs):
        entered.set()
        release.wait(5)
        return original_connect(*args, **kwargs)

    monkeypatch.setattr(recovery, "Thread", thread)
    monkeypatch.setattr(recovery, "connect", blocked_connect)
    try:
        for _ in range(5):
            assert request(client, "missing@example.com").status_code == 202
        assert entered.wait(5)
        assert len(workers) == 4
    finally:
        release.set()
        for worker in workers:
            worker.join(timeout=5)
            assert not worker.is_alive()
