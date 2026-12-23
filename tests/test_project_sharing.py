"""Integration coverage for project sharing boundaries."""

import psycopg
import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.identity.auth import bootstrap
from tracecad.identity.db import connect
from tracecad.store import Store


@pytest.fixture
def sharing(identity_db, tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    password = "synthetic test passphrase"
    bootstrap(identity_db, "owner@example.org", password, "Owner")
    app = create_app(Store(tmp_path), None, identity_db=identity_db)
    headers = {"X-Trace-Request": "1"}
    owner = TestClient(app, base_url="http://localhost", headers=headers)
    assert owner.post("/api/auth/login", json={"email": "owner@example.org", "password": password}).is_success
    clients = {}
    for label in ("member", "workspace", "disabled"):
        email = f"{label}@example.org"
        invitation = owner.post("/api/admin/invitations", json={"email": email}).json()
        client = TestClient(app, base_url="http://localhost", headers=headers)
        assert client.post("/api/auth/accept", json={
            "token": invitation["token"], "password": password, "display_name": label.title(),
        }).is_success
        assert client.post("/api/auth/login", json={"email": email, "password": password}).is_success
        clients[label] = client
    assert owner.post("/api/snapshots", json={"design": example("led-circuit"), "expected": None}).is_success
    return identity_db, owner, clients


def test_privacy_candidates_and_access(sharing, monkeypatch):
    db, owner, clients = sharing
    member, workspace, disabled = (clients[key] for key in ("member", "workspace", "disabled"))
    path = "/api/projects/led-circuit"
    for email in ("member@example.org", "disabled@example.org"):
        assert owner.post(f"{path}/members", json={"email": email, "role": "viewer"}).is_success
    disabled_id = disabled.get("/api/auth/me").json()["user"]["id"]
    with connect(db, write=True) as conn:
        conn.execute("UPDATE users SET status = 'disabled' WHERE id = %s", (disabled_id,))
    monkeypatch.setattr("tracecad.identity.notifications.is_configured", lambda: True)
    view = owner.get(f"{path}/sharing").json()
    assert view["notifications_available"] is True
    assert {item["status"] for item in view["members"]} == {"active", "disabled"}
    view = member.get(f"{path}/sharing").json()
    assert view["access_source"] == "direct"
    assert len(view["members"]) == 2 and not view["notifications_available"]
    assert workspace.get(f"{path}/sharing").status_code == 404
    results = owner.get(f"{path}/candidates", params={"q": "MEMBER"}).json()
    assert len(results) == 1 and results[0]["current_role"] == "viewer"
    assert {item["email"] for item in owner.get(f"{path}/candidates", params={"q": "example.org"}).json()} == {
        "member@example.org", "workspace@example.org",
    }
    for query in ("%", "_", "\\", "x", "%_", "\\%"):
        assert owner.get(f"{path}/candidates", params={"q": query}).json() == []
    assert owner.get(f"{path}/candidates", params={"q": "\x00"}).status_code == 400
    assert owner.get(f"{path}/candidates", params={"q": "a" * 121}).status_code == 400
    assert owner.get(f"{path}/candidates", params={"q": " " * 121 + "a"}).status_code == 400
    assert member.get(f"{path}/candidates", params={"q": ""}).status_code == 403
    for level in ("viewer", "editor", "private"):
        assert owner.post(f"{path}/access", json={"general_access": level}).json() == {"general_access": level}
        if level != "private":
            view = workspace.get(f"{path}/sharing").json()
            assert view["owner"] == {"display_name": "Owner"} and view["members"] == []
            assert view["role"] == level and view["access_source"] == "workspace"
            revision = workspace.get("/api/projects").json()[0]["revision"]
            saved = workspace.post("/api/snapshots", json={"design": example("led-circuit"), "expected": revision})
            assert saved.status_code == (403 if level == "viewer" else 200)
    assert owner.post(f"{path}/access", json={"general_access": "bad"}).status_code == 400
    assert member.post(f"{path}/access", json={"general_access": "viewer"}).status_code == 403
    with connect(db) as conn:
        assert conn.execute("SELECT count(*) AS n FROM audit_events WHERE action='project.access.update'").fetchone()["n"] == 3


def test_leave_and_transfer(sharing, monkeypatch):
    from tracecad.identity import mail

    db, owner, clients = sharing
    member, workspace = clients["member"], clients["workspace"]
    path = "/api/projects/led-circuit"
    member_id = member.get("/api/auth/me").json()["user"]["id"]
    workspace_id = workspace.get("/api/auth/me").json()["user"]["id"]
    assert owner.post(f"{path}/transfer", json={"user_id": workspace_id}).status_code == 400
    assert owner.post(f"{path}/members", json={"email": "member@example.org", "role": "editor"}).is_success
    assert member.post(f"{path}/leave").json() == {"remaining_role": None}
    assert member.get(f"{path}/sharing").status_code == 404
    assert owner.post(f"{path}/access", json={"general_access": "viewer"}).is_success
    assert workspace.post(f"{path}/leave").status_code == 400
    assert owner.post(f"{path}/leave").status_code == 400
    assert owner.post(f"{path}/members", json={"email": "member@example.org", "role": "viewer"}).is_success
    assert member.post(f"{path}/leave").json() == {"remaining_role": "viewer"}
    assert member.get(f"{path}/sharing").is_success
    assert owner.post(f"{path}/members", json={"email": "member@example.org", "role": "viewer"}).is_success
    monkeypatch.setattr(mail, "settings", lambda: mail.Settings("smtp", 465, "tls", "from@example.com"))
    monkeypatch.setattr(mail, "send_message", lambda *args: None)
    result = owner.post(f"{path}/transfer", json={"user_id": member_id})
    assert result.json()["notification"] == "queued"
    assert result.json()["owner"]["user_id"] == member_id
    assert owner.get(f"{path}/sharing").json()["role"] == "editor"
    assert owner.post(f"{path}/access", json={"general_access": "private"}).status_code == 403
    assert member.post(f"{path}/access", json={"general_access": "private"}).is_success
    with connect(db) as conn:
        actions = [row["action"] for row in conn.execute("SELECT action FROM audit_events").fetchall()]
    assert actions.count("project.member.leave") == 2
    assert "project.owner.transfer" in actions


def test_notification_and_bearer_restrictions(sharing, monkeypatch):
    _, owner, clients = sharing
    member = clients["member"]
    path = "/api/projects/led-circuit"
    calls = []
    monkeypatch.setattr("tracecad.identity.notifications.queue_project_shared",
                        lambda *a, **kw: calls.append(kw) or "queued")
    payload = {"email": "member@example.org", "role": "viewer", "notify": True}
    assert owner.post(f"{path}/members", json=payload).json() == {"notification": "queued"}
    assert owner.post(f"{path}/members", json=payload).json() == {"notification": "skipped"}
    payload["role"] = "editor"
    assert owner.post(f"{path}/members", json=payload).json() == {"notification": "queued"}
    assert len(calls) == 2
    token = owner.post("/api/auth/tokens", json={"name": "api"}).json()["token"]
    bearer = TestClient(owner.app, base_url="http://localhost", headers={"Authorization": f"Bearer {token}"})
    assert bearer.get(f"{path}/candidates", params={"q": "member"}).status_code == 403
    assert bearer.post(f"{path}/members", json=payload).status_code == 403
    assert bearer.post(f"{path}/access", json={"general_access": "viewer"}).status_code == 403
    target = member.get("/api/auth/me").json()["user"]["id"]
    assert bearer.post(f"{path}/transfer", json={"user_id": target}).status_code == 403


def test_transfer_rejects_invalid_targets_without_existence_oracle(sharing):
    db, owner, clients = sharing
    member, disabled = clients["member"], clients["disabled"]
    path = "/api/projects/led-circuit"
    owner_id = owner.get("/api/auth/me").json()["user"]["id"]
    disabled_id = disabled.get("/api/auth/me").json()["user"]["id"]
    member_id = member.get("/api/auth/me").json()["user"]["id"]
    assert owner.post(f"{path}/transfer", json={"user_id": owner_id}).status_code == 400
    assert owner.post(f"{path}/members", json={"email": "member@example.org", "role": "viewer"}).is_success
    assert owner.post(f"{path}/members", json={"email": "disabled@example.org", "role": "viewer"}).is_success
    with connect(db, write=True) as conn:
        conn.execute("UPDATE users SET status = 'disabled' WHERE id = %s", (disabled_id,))
    assert owner.post(f"{path}/transfer", json={"user_id": disabled_id}).status_code == 404
    responses = [
        member.post(f"{path}/transfer", json={"user_id": user_id})
        for user_id in (disabled_id, "nonexistent-user", owner_id, member_id)
    ]
    assert all(response.status_code == 403 for response in responses)
    assert all(response.json() == responses[0].json() for response in responses)


def test_direct_roster_omits_disabled_owner(sharing):
    db, owner, clients = sharing
    path = "/api/projects/led-circuit"
    owner_id = owner.get("/api/auth/me").json()["user"]["id"]
    assert owner.post(f"{path}/members", json={"email": "member@example.org", "role": "viewer"}).is_success
    assert owner.post(f"{path}/access", json={"general_access": "editor"}).is_success
    with connect(db, write=True) as conn:
        conn.execute("UPDATE users SET status='disabled' WHERE id=%s", (owner_id,))
    view = clients["member"].get(f"{path}/sharing").json()
    assert view["general_access"] == "private"
    assert view["owner"] == {"user_id": owner_id, "display_name": "Owner", "email": "owner@example.org"}
    assert {item["email"] for item in view["members"]} == {"member@example.org"}


@pytest.mark.parametrize("operation", ["grant", "transfer"])
def test_notification_database_failure_preserves_mutation(sharing, monkeypatch, operation):
    from tracecad.identity import mail, notifications

    db, owner, clients = sharing
    path = "/api/projects/led-circuit"
    member_id = clients["member"].get("/api/auth/me").json()["user"]["id"]
    if operation == "transfer":
        assert owner.post(f"{path}/members", json={"email": "member@example.org", "role": "viewer"}).is_success
    monkeypatch.setattr(mail, "settings", lambda: mail.Settings("smtp", 465, "tls", "from@example.com"))

    def fail(*args, **kwargs):
        raise psycopg.OperationalError("database unavailable")

    monkeypatch.setattr(notifications, "connect", fail)
    if operation == "grant":
        response = owner.post(f"{path}/members", json={
            "email": "member@example.org", "role": "viewer", "notify": True,
        })
    else:
        response = owner.post(f"{path}/transfer", json={"user_id": member_id})
    assert response.status_code == 200
    assert response.json()["notification"] == "skipped"
    with connect(db) as conn:
        if operation == "grant":
            assert conn.execute("SELECT role FROM project_members WHERE user_id=%s", (member_id,)).fetchone()["role"] == "viewer"
        else:
            assert conn.execute("SELECT owner_id FROM projects WHERE slug='led-circuit'").fetchone()["owner_id"] == member_id


def test_candidates_limit_exact_results(sharing):
    from tracecad.identity.db import now

    db, owner, _ = sharing
    with connect(db, write=True) as conn:
        for index in range(12):
            email = f"match{index:02}@example.org"
            conn.execute(
                """INSERT INTO users (id, email, email_normalized, display_name, password_hash,
                   site_role, status, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, 'hash', 'member', 'active', %s, %s)""",
                (f"match{index:02}", email, email, f"Match {index:02}", now(), now()),
            )
    results = owner.get("/api/projects/led-circuit/candidates", params={"q": "match"}).json()
    assert {item["user_id"] for item in results} == {f"match{index:02}" for index in range(10)}


def test_notification_delivery_failure_does_not_undo_grant(sharing, monkeypatch):
    import threading

    from tracecad.identity import mail

    _, owner, clients = sharing
    monkeypatch.setattr(mail, "settings", lambda: mail.Settings("smtp", 465, "tls", "from@example.com"))

    finished = threading.Event()

    def fail(*args):
        finished.set()
        raise OSError("smtp unavailable")

    monkeypatch.setattr(mail, "send_message", fail)
    path = "/api/projects/led-circuit"
    response = owner.post(f"{path}/members", json={
        "email": "member@example.org", "role": "viewer", "notify": True,
    })
    assert response.json() == {"notification": "queued"}
    assert finished.wait(5)
    assert clients["member"].get(f"{path}/sharing").status_code == 200
