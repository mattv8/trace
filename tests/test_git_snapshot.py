import base64
import hashlib
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tracecad.firmware.service import ledger_for
from tracecad.store import SOURCE_FILES, Store


def make_revision(store, design, expected=None):
    def populate(path):
        (path / "design.json").write_text(json.dumps(design))
        for filename in SOURCE_FILES[1:]:
            (path / filename).write_text(filename)
        return []

    return store._publish(design["name"], expected, populate)["revision"]


def test_snapshot_exports_verified_revision_and_revision_assignments(tmp_path):
    from tracecad.git_tracking import snapshot

    store = Store(tmp_path)
    first = make_revision(store, {"name": "demo", "components": [
        {"ref": "U1", "mpn": "part", "value": "fallback"},
        {"ref": "R1", "value": "10k"},
    ]})
    second = make_revision(store, {"name": "demo", "components": []}, first)
    ledger_for(store, "demo").assign(first, "U1", "esp32", "a" * 64)
    result = snapshot(store, "demo", first)
    assert result["manifest"]["revision"] == first
    assert result["manifest"]["chips"] == {"U1": "part", "R1": "10k"}
    assert result["manifest"]["assignments"] == {"U1": "a" * 64}
    assert set(result["files"]) == set(SOURCE_FILES)
    for filename, encoded in result["files"].items():
        content = base64.b64decode(encoded, validate=True)
        assert result["manifest"]["files"][filename] == hashlib.sha256(content).hexdigest()
    assert snapshot(store, "demo", second)["manifest"]["assignments"] == {}


def test_snapshot_rejects_tampered_source(tmp_path):
    from tracecad.git_tracking import snapshot

    store = Store(tmp_path)
    revision = make_revision(store, {"name": "demo", "components": []})
    (store.source("demo", revision) / "board.kicad_pcb").write_text("tampered")
    with pytest.raises(ValueError, match="changed"):
        snapshot(store, "demo", revision)


def test_snapshot_without_ledger_does_not_create_one(tmp_path):
    from tracecad.git_tracking import snapshot

    store = Store(tmp_path)
    revision = make_revision(store, {"name": "demo", "components": []})
    assert snapshot(store, "demo", revision)["manifest"]["assignments"] == {}
    assert not (store.evidence_dir("demo").parent / "firmware-lab").exists()


def test_snapshot_includes_verified_diagnostic_suite(tmp_path):
    from test_diagnostic_suite import bench, design

    from tracecad.git_tracking import snapshot
    from tracecad.sim import diagnostic_suite

    store = Store(tmp_path)
    revision = make_revision(store, design())
    before = snapshot(store, "demo", revision)
    assert "diagnostic_suite" not in before["manifest"]
    diagnostic_suite.apply(store, "demo", revision, {})
    assert snapshot(store, "demo", revision) == before
    first = diagnostic_suite.current(store, "demo", revision)
    saved = diagnostic_suite.apply(store, "demo", revision, {"testbenches": [bench("diagnostic")]}, first["digest"])
    after = snapshot(store, "demo", revision)
    assert after["manifest"]["diagnostic_suite"] == saved["digest"]
    content = base64.b64decode(after["files"]["diagnostic-suite.json"])
    assert hashlib.sha256(content).hexdigest() == saved["digest"]


@pytest.mark.parametrize("private", [False, True])
def test_snapshot_suite_privacy_http_and_mcp(tmp_path, private, monkeypatch):
    import anyio
    from test_diagnostic_suite import bench, design

    from tracecad.api import create_app
    from tracecad.git_tracking import snapshot
    from tracecad.mcp_server import create_server
    from tracecad.sim import diagnostic_suite

    store = Store(tmp_path)
    board = design()
    if private:
        board["simulation_spec"]["bindings"]["R1"]["model"] = "private-" + "a" * 64
        monkeypatch.setattr(diagnostic_suite, "validate_diagnostic_suite", lambda spec, design: spec)
    revision = make_revision(store, board)
    diagnostic_suite.apply(store, "demo", revision, {"testbenches": [bench("diagnostic")]})
    app = create_app(store, "secret")
    response = TestClient(app, base_url="http://localhost").get(
        f"/api/projects/demo/revisions/{revision}/snapshot", headers={"Authorization": "Bearer secret"}
    )
    assert response.status_code == 200
    body = response.json()
    assert ("diagnostic_suite" in body["manifest"]) is not private
    assert ("diagnostic-suite.json" in body["files"]) is not private
    assert "diagnostic_suite" in snapshot(store, "demo", revision, hosted=False)["manifest"]
    server = create_server(store, hosted=True)

    async def call():
        return await server.call_tool("project_git_snapshot", {"name": "demo", "revision": revision})

    result = anyio.run(call)
    payload = result[1] if isinstance(result, tuple) else json.loads(result[0].text)
    assert ("diagnostic_suite" in payload["manifest"]) is not private


def test_hosted_private_snapshot_does_not_read_corrupt_suite_index(tmp_path):
    from test_diagnostic_suite import design

    from tracecad.git_tracking import snapshot, snapshot_manifest

    store = Store(tmp_path)
    board = design()
    board["simulation_spec"]["bindings"]["R1"]["model"] = "private-" + "a" * 64
    revision = make_revision(store, board)
    directory = store.diagnostic_suites_dir("demo")
    directory.mkdir(parents=True)
    (directory / "index.sqlite3").write_bytes(b"not a sqlite database")
    manifest = snapshot_manifest(store, "demo", revision, hosted=True)
    result = snapshot(store, "demo", revision, hosted=True)
    assert result["manifest"] == manifest
    assert "diagnostic_suite" not in manifest
    assert "diagnostic-suite.json" not in result["files"]


def test_installed_route_returns_snapshot(tmp_path):
    from tracecad.git_tracking import install

    store = Store(tmp_path)
    revision = make_revision(store, {"name": "demo", "components": []})
    app = FastAPI()
    install(app, store)
    response = TestClient(app).get(f"/api/projects/demo/revisions/{revision}/snapshot")
    assert response.status_code == 200
    assert response.json()["manifest"]["project"] == "demo"


@pytest.mark.parametrize("hosted", [False, True])
def test_snapshot_instructions_without_accounts(tmp_path, hosted):
    import anyio

    from tracecad.mcp_server import create_server

    store = Store(tmp_path)
    revision = make_revision(store, {"name": "demo", "components": []})
    server = create_server(store, hosted=hosted)

    async def call():
        return await server.call_tool("project_git_snapshot", {"name": "demo", "revision": revision})

    result = anyio.run(call)
    payload = result[1] if isinstance(result, tuple) else json.loads(result[0].text)
    instructions = payload["instructions"]
    if hosted:
        assert "--url" in instructions and "TRACE_TOKEN" in instructions
        assert "ask the user to run the command" in instructions
    else:
        assert "TRACE_HOME" in instructions
    assert "--ticket" not in instructions


def test_hosted_snapshot_respects_project_read_access(identity_db, tmp_path, monkeypatch):
    import re

    import anyio

    from tracecad.api import create_app
    from tracecad.cli import example
    from tracecad.git_tracking import snapshot
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect, now, uid
    from tracecad.identity.scoped_store import ScopedStore
    from tracecad.mcp_server import create_server

    owner, viewer, stranger = uid(), uid(), uid()
    with connect(identity_db, write=True) as conn:
        for user in (owner, viewer, stranger):
            email = f"{user}@example.test"
            conn.execute(
                """INSERT INTO users (id, email, email_normalized, display_name, password_hash, site_role,
                   status, created_at, updated_at) VALUES (%s, %s, %s, %s, 'x', 'member', 'active', %s, %s)""",
                (user, email, email, email, now(), now()),
            )
    monkeypatch.setenv("TRACE_PUBLIC_URL", "https://trace.example")
    raw_store = Store(tmp_path)
    store = ScopedStore(raw_store)
    with bind(Principal(db=identity_db, user_id=owner, site_role="member", source="mcp")):
        revision = store.save({**example("led-circuit"), "name": "snapshot-test"}, None)["revision"]
    with connect(identity_db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug=%s", ("snapshot-test",)).fetchone()["id"]
        conn.execute(
            """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
               VALUES (%s, %s, 'viewer', %s, %s, %s)""",
            (project_id, viewer, owner, now(), now()),
        )
    server = create_server(store, hosted=True)

    async def call(user):
        with bind(Principal(db=identity_db, user_id=user, site_role="member", source="mcp")):
            return await server.call_tool("project_git_snapshot", {"name": "snapshot-test", "revision": revision})

    result = anyio.run(call, viewer)
    payload = result[1] if isinstance(result, tuple) else json.loads(result[0].text)
    assert payload["manifest"]["revision"] == revision
    instructions = payload["instructions"]
    ticket = re.search(r"--ticket (\S+)", instructions).group(1)
    assert "--url https://trace.example" in instructions
    assert "10 minutes" in instructions and "update" in instructions
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://[::1]:8300")
    ipv6_result = anyio.run(call, viewer)
    ipv6_payload = ipv6_result[1] if isinstance(ipv6_result, tuple) else json.loads(ipv6_result[0].text)
    assert "--url 'http://[::1]:8300' --ticket " in ipv6_payload["instructions"]
    monkeypatch.setenv("TRACE_PUBLIC_URL", "https://trace.example")
    client = TestClient(create_app(raw_store, None, identity_db=identity_db), base_url="https://trace.example")
    path = f"/api/projects/snapshot-test/revisions/{revision}/snapshot"
    headers = {"X-Trace-Ticket": ticket}
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    assert response.json()["manifest"] == payload["manifest"]
    assert client.get(path.replace(revision, "a" * 32), headers=headers).status_code == 401
    assert client.get("/api/projects/snapshot-test", headers=headers).status_code == 401
    assert client.get("/mcp", headers=headers).status_code == 401
    assert client.post(path, headers=headers).status_code in (401, 403, 404, 405)
    with connect(identity_db, write=True) as conn:
        conn.execute("DELETE FROM project_members WHERE project_id=%s AND user_id=%s", (project_id, viewer))
    assert client.get(path, headers=headers).status_code == 404
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE users SET status='disabled' WHERE id=%s", (viewer,))
    assert client.get(path, headers=headers).status_code == 401
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE users SET status='active' WHERE id=%s", (viewer,))
        conn.execute(
            """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
               VALUES (%s, %s, 'viewer', %s, %s, %s)""",
            (project_id, viewer, owner, now(), now()),
        )
    with pytest.raises(Exception, match="snapshot-test"):
        anyio.run(call, stranger)
    with bind(Principal(db=identity_db, user_id=viewer, site_role="member", source="web")):
        assert snapshot(store, "snapshot-test", revision)["manifest"]["project"] == "snapshot-test"
    with (
        bind(Principal(db=identity_db, user_id=stranger, site_role="member", source="web")),
        pytest.raises(FileNotFoundError),
    ):
        snapshot(store, "snapshot-test", revision)
