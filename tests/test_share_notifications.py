import re
import threading

import psycopg
import pytest

from tracecad.emails import project_shared, project_transferred
from tracecad.identity import mail, notifications, recovery
from tracecad.identity.auth import bootstrap
from tracecad.identity.db import audit, connect, now


@pytest.mark.parametrize("role,label", [("viewer", "Viewer"), ("editor", "Editor")])
def test_shared_templates(role, label):
    url = "https://example.com/#/projects/Board%20one"
    message = project_shared("Board\r\none", role, "<script>alert(1)</script>", url)
    assert "<script>" not in message.html
    assert "&lt;script&gt;" in message.html
    assert "<script>" in message.text
    assert label in message.html and label in message.text
    assert url in message.html and url in message.text
    assert set(re.findall(r"https?://[^\"<\s]+", message.html)) == {url}
    assert "\r" not in message.subject and "\n" not in message.subject
    assert "<script>" not in message.subject


def test_transfer_template():
    url = "https://example.com/#/projects/Board%20one"
    message = project_transferred("Board\r\none", "<script>alert(1)</script>", url)
    assert "<script>" not in message.html
    assert "&lt;script&gt;" in message.html
    assert "<script>" in message.text
    assert url in message.html and url in message.text
    assert set(re.findall(r"https?://[^\"<\s]+", message.html)) == {url}
    assert "\r" not in message.subject and "\n" not in message.subject
    assert "<script>" not in message.subject


def test_invalid_role():
    with pytest.raises(ValueError, match="Invalid role"):
        project_shared("Board", "owner", "Actor", "https://example.com")


@pytest.fixture
def delivery(identity_db, monkeypatch):
    bootstrap(identity_db, "owner@example.com", "correct horse battery staple", "Owner")
    with connect(identity_db, write=True) as conn:
        actor = conn.execute("SELECT id FROM users").fetchone()["id"]
        conn.execute(
            "INSERT INTO projects (id,slug,owner_id,state,created_at,updated_at) "
            "VALUES ('project','board',%s,'active',%s,%s)",
            (actor, now(), now()),
        )
    monkeypatch.setenv("TRACE_PUBLIC_URL", "https://example.com")
    monkeypatch.setattr(mail, "settings", lambda: mail.Settings("smtp", 465, "tls", "from@example.com"))
    return {"actor_id": actor, "actor_name": "Owner", "project_id": "project", "project_name": "Board one",
            "recipient_id": "recipient", "recipient_email": "recipient@example.com"}


@pytest.mark.parametrize("kind", ["shared", "transferred"])
def test_queue_delivery(identity_db, delivery, monkeypatch, kind):
    delivered = threading.Event()
    messages = []
    workers = []

    def thread(*args, **kwargs):
        worker = threading.Thread(*args, **kwargs)
        workers.append(worker)
        return worker

    def send(settings, recipient, message):
        messages.append((recipient, message))
        delivered.set()

    monkeypatch.setattr(notifications, "Thread", thread)
    monkeypatch.setattr(mail, "send_message", send)
    try:
        if kind == "shared":
            result = notifications.queue_project_shared(identity_db, **delivery, role="editor")
        else:
            result = notifications.queue_project_transferred(identity_db, **delivery)
        assert result == "queued"
        assert delivered.wait(5)
    finally:
        for worker in workers:
            worker.join(5)
            assert not worker.is_alive()
    assert messages[0][0] == delivery["recipient_email"]
    assert "https://example.com/#/projects/Board%20one" in messages[0][1].text
    with connect(identity_db) as conn:
        row = conn.execute(
            "SELECT * FROM audit_events WHERE action='project.notification.queue'"
        ).fetchone()
    assert row["target_id"] == delivery["recipient_id"]
    assert row["metadata_json"] == ({"kind": kind, "role": "editor"} if kind == "shared" else {"kind": kind})


def test_unconfigured_invalid_recipient_and_role(identity_db, delivery, monkeypatch):
    monkeypatch.setattr(mail, "settings", lambda: None)
    assert notifications.queue_project_shared(identity_db, **delivery, role="viewer") == "skipped"
    monkeypatch.setattr(mail, "settings", lambda: mail.Settings("smtp", 465, "tls", "from@example.com"))
    delivery["recipient_email"] = "not an address"
    assert notifications.queue_project_transferred(identity_db, **delivery) == "skipped"
    assert notifications.queue_project_shared(identity_db, **delivery, role="owner") == "skipped"


@pytest.mark.parametrize("limit", ["actor", "recipient"])
def test_rate_limits(identity_db, delivery, monkeypatch, limit):
    workers = []
    messages = []

    def thread(*args, **kwargs):
        worker = threading.Thread(*args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(notifications, "Thread", thread)
    monkeypatch.setattr(mail, "send_message", lambda *args: messages.append(args))
    monkeypatch.setattr(notifications, "ACTOR_LIMIT" if limit == "actor" else "RECIPIENT_LIMIT", 2)
    with connect(identity_db, write=True) as conn:
        for index in range(2):
            actor = delivery["actor_id"] if limit == "actor" else f"actor-{index}"
            recipient = f"recipient-{index}" if limit == "actor" else delivery["recipient_id"]
            if limit == "recipient":
                email = f"{actor}@example.com"
                conn.execute(
                    "INSERT INTO users (id,email,email_normalized,display_name,password_hash,site_role,status,"
                    "created_at,updated_at) SELECT %s,%s,%s,display_name,password_hash,site_role,status,"
                    "created_at,updated_at FROM users WHERE id=%s",
                    (actor, email, email, delivery["actor_id"]),
                )
            audit(conn, actor, "project.notification.queue", project_id="project", target_id=recipient)
    assert notifications.queue_project_shared(identity_db, **delivery, role="viewer") == "skipped"
    for worker in workers:
        worker.join(5)
        assert not worker.is_alive()
    assert messages == []
    with connect(identity_db) as conn:
        assert conn.execute(
            "SELECT count(*) AS n FROM audit_events WHERE action='project.notification.queue'"
        ).fetchone()["n"] == 2


def test_delivery_failure_releases_slot(identity_db, delivery, monkeypatch, caplog):
    finished = threading.Event()
    workers = []
    original_thread = threading.Thread

    def thread(*args, **kwargs):
        worker = original_thread(*args, **kwargs)
        workers.append(worker)
        return worker

    def fail(*args):
        finished.set()
        raise OSError("secret credential")

    monkeypatch.setattr(notifications, "Thread", thread)
    monkeypatch.setattr(mail, "send_message", fail)
    try:
        assert notifications.queue_project_transferred(identity_db, **delivery) == "queued"
        assert finished.wait(5)
    finally:
        for worker in workers:
            worker.join(5)
            assert not worker.is_alive()
    assert "Project notification email delivery failed" in caplog.text
    assert "secret credential" not in caplog.text
    for _ in range(4):
        assert notifications._delivery_slots.acquire(blocking=False)
    for _ in range(4):
        notifications._delivery_slots.release()


def test_notification_slots_are_separate(identity_db, delivery):
    for _ in range(4):
        assert notifications._delivery_slots.acquire(blocking=False)
    try:
        assert notifications.queue_project_transferred(identity_db, **delivery) == "skipped"
        with connect(identity_db) as conn:
            assert conn.execute(
                "SELECT count(*) AS n FROM audit_events WHERE action='project.notification.queue'"
            ).fetchone()["n"] == 0
        assert recovery._delivery_slots.acquire(blocking=False)
        recovery._delivery_slots.release()
    finally:
        for _ in range(4):
            notifications._delivery_slots.release()


def test_bookkeeping_database_error_releases_slot(identity_db, delivery, monkeypatch, caplog):
    slots = threading.BoundedSemaphore(1)
    workers = []
    messages = []

    def thread(*args, **kwargs):
        worker = threading.Thread(*args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(notifications, "Thread", thread)
    monkeypatch.setattr(mail, "send_message", lambda *args: messages.append(args))
    monkeypatch.setattr(notifications, "_delivery_slots", slots)

    def fail(*args, **kwargs):
        raise psycopg.OperationalError("secret recipient and credentials")

    monkeypatch.setattr(notifications, "connect", fail)
    assert notifications.queue_project_transferred(identity_db, **delivery) == "skipped"
    for worker in workers:
        worker.join(5)
        assert not worker.is_alive()
    assert messages == []
    assert slots.acquire(timeout=5)
    slots.release()
    assert "secret recipient and credentials" not in caplog.text


def test_thread_start_failure_does_not_record_audit(identity_db, delivery, monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(notifications, "_delivery_slots", slots)

    class FailedThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("thread unavailable")

    monkeypatch.setattr(notifications, "Thread", FailedThread)
    assert notifications.queue_project_shared(identity_db, **delivery, role="viewer") == "skipped"
    assert slots.acquire(blocking=False)
    slots.release()
    with connect(identity_db) as conn:
        assert conn.execute(
            "SELECT count(*) AS n FROM audit_events WHERE action='project.notification.queue'"
        ).fetchone()["n"] == 0
