"""Account management and administrative activity API contracts."""

import psycopg
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.identity import auth, oauth
from tracecad.identity.db import connect, now
from tracecad.store import Store

PASSWORD = "correct horse battery staple"
HEADERS = {"X-Trace-Request": "1"}


@pytest.fixture
def accounts(identity_db, tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_PUBLIC_URL", "https://localhost")
    owner_id = auth.bootstrap(identity_db, "owner@example.com", PASSWORD, "Owner")
    app = create_app(Store(tmp_path), None, identity_db=identity_db)
    owner = TestClient(app, base_url="https://localhost", headers=HEADERS)
    assert owner.post("/api/auth/login", json={"email": "owner@example.com", "password": PASSWORD}).is_success
    return owner, owner_id


def add_user(db, app, name, role="member"):
    email = f"{name}@example.com"
    with connect(db, write=True) as conn:
        conn.execute(
            """INSERT INTO users (id,email,email_normalized,display_name,password_hash,site_role,status,created_at,updated_at)
               VALUES (%s,%s,%s,%s,%s,%s,'active',%s,%s)""",
            (name, email, email, name, auth.hash_password(PASSWORD), role, now(), now()),
        )
    client = TestClient(app, base_url="https://localhost", headers=HEADERS)
    assert client.post("/api/auth/login", json={"email": email, "password": PASSWORD}).is_success
    return client


@pytest.mark.parametrize(("method", "suffix"), [
    ("GET", ""), ("GET", "/members"), ("POST", "/archive"), ("POST", "/unarchive"),
])
def test_nul_project_name_is_not_found(accounts, method, suffix):
    owner, _ = accounts
    response = owner.request(method, f"/api/projects/bad%00name{suffix}")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not found"}


def test_identity_outage_returns_service_unavailable(accounts, monkeypatch):
    owner, _ = accounts

    def unavailable(*args):
        raise psycopg.OperationalError("database unavailable")

    monkeypatch.setattr(auth, "authenticate", unavailable)
    response = owner.get("/api/projects")
    assert response.status_code == 503
    assert response.json() == {"detail": "Identity service unavailable"}


def test_wrong_password_preserves_credentials(identity_db, accounts):
    owner, owner_id = accounts
    token = owner.post("/api/auth/tokens", json={"name": "test"}).json()["token"]
    with connect(identity_db, write=True) as conn:
        conn.execute("INSERT INTO oauth_clients VALUES ('client', 'Client', '[]', %s)", (now(),))
        conn.execute(
            "INSERT INTO oauth_grants VALUES ('grant', %s, 'client', 'https://localhost/mcp', 'mcp', %s, NULL)",
            (owner_id, now()),
        )
        conn.execute("INSERT INTO oauth_access_tokens VALUES ('access', 'grant', %s, %s, %s)",
                     (auth.digest("oauth-token"), now(), now() + 3600))
    response = owner.post("/api/auth/password", json={"current_password": "wrong", "password": PASSWORD})
    assert response.status_code == 400
    assert response.json() == {"detail": "Current password is incorrect"}
    assert owner.get("/api/auth/me").json()["user"]["id"] == owner_id
    assert owner.get("/api/auth/grants").json()[0]["id"] == "grant"
    bearer = TestClient(owner.app, base_url="https://localhost")
    assert bearer.get("/api/projects", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    request = Request({"type": "http", "method": "POST", "path": "/mcp",
                       "headers": [(b"authorization", b"Bearer oauth-token")], "scheme": "https",
                       "server": ("localhost", 443), "query_string": b""})
    assert oauth.authenticate(identity_db, request).user_id == owner_id
    assert bearer.post("/api/auth/password", headers=HEADERS,
                       json={"current_password": PASSWORD, "password": PASSWORD}).status_code == 401
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE users SET status='disabled' WHERE id=%s", (owner_id,))
    assert owner.post("/api/auth/password",
                      json={"current_password": PASSWORD, "password": PASSWORD}).status_code == 401


def test_archived_projects_restore_and_access(identity_db, accounts):
    owner, owner_id = accounts
    member = add_user(identity_db, owner.app, "member")
    outsider = add_user(identity_db, owner.app, "outsider")
    admin = add_user(identity_db, owner.app, "admin", "admin")
    assert owner.post("/api/snapshots", json={"design": example("led-circuit"), "expected": None}).is_success
    assert owner.post("/api/projects/led-circuit/members",
                      json={"email": "member@example.com", "role": "viewer"}).is_success
    assert owner.post("/api/projects/led-circuit/archive").is_success
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE projects SET archived_at=100 WHERE slug='led-circuit'")
        for slug, state, archived_at in [("older", "archived", 99), ("newer", "archived", 101),
                                         ("same-time", "archived", 101),
                                         ("active", "active", None), ("pending", "provisioning", None)]:
            conn.execute("INSERT INTO projects VALUES (%s,%s,%s,%s,1,1,%s)",
                         (slug, slug, owner_id, state, archived_at))
        conn.execute("INSERT INTO projects VALUES ('other','other',%s,'archived',1,1,200)", ("outsider",))
    assert owner.get("/api/archived-projects").json() == [
        {"name": "same-time", "archived_at": 101}, {"name": "newer", "archived_at": 101},
        {"name": "led-circuit", "archived_at": 100},
        {"name": "older", "archived_at": 99},
    ]
    assert member.get("/api/projects/led-circuit").status_code == 404
    for client, name in [(member, "led-circuit"), (outsider, "led-circuit"), (admin, "led-circuit"),
                         (owner, "active"), (owner, "pending"), (owner, "missing")]:
        response = client.post(f"/api/projects/{name}/unarchive")
        assert response.status_code == 404
        assert response.json() == {"detail": "Archived project not found"}
    assert owner.post("/api/projects/led-circuit/unarchive").json() == {}
    assert member.get("/api/projects/led-circuit").status_code == 200
    with connect(identity_db) as conn:
        row = conn.execute("""SELECT state,archived_at FROM projects WHERE slug='led-circuit'""").fetchone()
        event = conn.execute("""SELECT project_id,target_type,target_id,source FROM audit_events
                                WHERE action='project.unarchive'""").fetchone()
        assert row == {"state": "active", "archived_at": None}
        assert event["project_id"] == event["target_id"]
        assert event["target_type"] == "project" and event["source"] == "web"


def test_personal_token_can_archive_list_and_unarchive(accounts):
    owner, _ = accounts
    token = owner.post("/api/auth/tokens", json={"name": "automation"}).json()["token"]
    assert owner.post("/api/snapshots", json={"design": example("led-circuit"), "expected": None}).is_success
    bearer = TestClient(owner.app, base_url="https://localhost",
                        headers={**HEADERS, "Authorization": f"Bearer {token}"})
    assert not bearer.cookies
    assert bearer.post("/api/projects/led-circuit/archive").status_code == 200
    response = bearer.get("/api/archived-projects")
    assert response.status_code == 200
    assert [row["name"] for row in response.json()] == ["led-circuit"]
    response = bearer.post("/api/projects/led-circuit/unarchive")
    assert response.status_code == 200 and response.json() == {}
    assert bearer.get("/api/archived-projects").json() == []


def test_audit_filters_paging_and_enrichment(identity_db, accounts):
    owner, owner_id = accounts
    member = add_user(identity_db, owner.app, "member")
    with connect(identity_db, write=True) as conn:
        conn.execute("INSERT INTO projects VALUES ('project','project-slug',%s,'active',1,1,NULL)", (owner_id,))
        conn.execute("DELETE FROM audit_events")
        for i in range(205):
            conn.execute(
                """INSERT INTO audit_events (id,actor_user_id,project_id,action,target_type,target_id,source,outcome,created_at)
                   VALUES (%s,%s,'project',%s,'user','member','web',%s,100)""",
                (f"{i:03}", owner_id, "login" if i % 2 == 0 else "job.submit",
                 "denied" if i == 204 else "success"),
            )
        for i, action in enumerate(("token.create", "project.archive")):
            conn.execute(
                """INSERT INTO audit_events (id,action,source,outcome,created_at)
                   VALUES (%s,%s,'web','success',101)""", (f"category-{i}", action),
            )
    assert member.get("/api/admin/audit").status_code == 403
    assert owner.get("/api/admin/audit", params={"category": "unknown"}).status_code == 422
    actions = {"sign-ins": {"login"}, "access": {"token.create"},
               "projects": {"project.archive"}, "jobs": {"job.submit"}}
    for category, expected in actions.items():
        rows = owner.get("/api/admin/audit", params={"category": category}).json()
        assert {row["action"] for row in rows} == expected
    failures = owner.get("/api/admin/audit", params={"failures": "true"}).json()
    assert len(failures) == 1 and failures[0]["outcome"] == "denied"
    assert failures[0]["target_email"] == "member@example.com" and failures[0]["project"] == "project-slug"
    assert owner.get("/api/admin/audit", params={"category": "access"}).json()[0]["target_email"] is None
    expected_ids = ["category-1", "category-0"] + [f"{i:03}" for i in range(204, -1, -1)]
    before = None
    for start in range(0, len(expected_ids), 100):
        params = {"before": before} if before is not None else {}
        page = owner.get("/api/admin/audit", params=params).json()
        assert [row["id"] for row in page] == expected_ids[start:start + 100]
        before = page[-1]["id"]
    assert owner.get("/api/admin/audit", params={"before": before}).json() == []
    first = owner.get("/api/admin/audit", params={"category": "sign-ins"}).json()
    second = owner.get("/api/admin/audit", params={"category": "sign-ins", "before": first[-1]["id"]}).json()
    assert len(first) == 100 and len(second) == 3
    assert not {row["id"] for row in first} & {row["id"] for row in second}


def test_all_audit_category_actions(identity_db, accounts):
    owner, _ = accounts
    categories = {
        "sign-ins": ("login", "logout", "logout-all", "session.revoke", "password.change",
                     "recovery.request", "user.password_reset", "account.recover"),
        "access": ("oauth.consent", "oauth.issue", "oauth.refresh", "oauth.revoke", "token.create", "token.revoke",
                   "invitation.create", "invitation.revoke", "invitation.accept", "user.status",
                   "user.reset", "account.bootstrap"),
        "projects": ("project.adopt", "project.save", "project.restore", "project.archive",
                     "project.unarchive", "project.member.grant", "project.member.revoke"),
        "jobs": ("job.submit", "simulation.start", "simulation.finish", "firmware.run"),
    }
    with connect(identity_db, write=True) as conn:
        conn.execute("DELETE FROM audit_events")
        for actions in categories.values():
            for action in actions:
                conn.execute(
                    """INSERT INTO audit_events (id,action,source,outcome,created_at)
                       VALUES (%s,%s,'web','success',100)""", (action, action),
                )
    for category, actions in categories.items():
        rows = owner.get("/api/admin/audit", params={"category": category}).json()
        assert {row["action"] for row in rows} == set(actions)


def test_audit_access_failures_with_cursor(identity_db, accounts):
    owner, _ = accounts
    with connect(identity_db, write=True) as conn:
        conn.execute("DELETE FROM audit_events")
        for event_id, action, outcome in [
            ("4", "oauth.consent", "denied"),
            ("3", "oauth.consent", "success"),
            ("2", "login", "denied"),
            ("1", "oauth.consent", "denied"),
        ]:
            conn.execute(
                """INSERT INTO audit_events (id,action,source,outcome,created_at)
                   VALUES (%s,%s,'web',%s,100)""", (event_id, action, outcome),
            )
    params = {"category": "access", "failures": "true"}
    assert [row["id"] for row in owner.get("/api/admin/audit", params=params).json()] == ["4", "1"]
    assert [row["id"] for row in owner.get("/api/admin/audit", params={**params, "before": "4"}).json()] == ["1"]


def test_github_audit_categories_and_failures(identity_db, accounts):
    owner, _ = accounts
    categories = {
        "sign-ins": ("github.login", "github.verify", "github.password"),
        "access": ("github.request", "github.link", "github.unlink", "github.password.remove",
                   "github.password.set", "github.request.approve", "github.request.reject"),
    }
    with connect(identity_db, write=True) as conn:
        conn.execute("DELETE FROM audit_events")
        for actions in categories.values():
            for action in actions:
                for outcome in ("success", "failure"):
                    conn.execute(
                        """INSERT INTO audit_events (id,action,source,outcome,created_at)
                           VALUES (%s,%s,'web',%s,100)""",
                        (f"{action}-{outcome}", action, outcome),
                    )
    for category, actions in categories.items():
        rows = owner.get("/api/admin/audit", params={"category": category}).json()
        assert {(row["action"], row["outcome"]) for row in rows} == {
            (action, outcome) for action in actions for outcome in ("success", "failure")
        }
        failures = owner.get("/api/admin/audit", params={"category": category, "failures": "true"}).json()
        assert {(row["action"], row["outcome"]) for row in failures} == {
            (action, "failure") for action in actions
        }
