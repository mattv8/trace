import json
import os
import shutil
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.jobs import Jobs
from tracecad.store import Store


@pytest.fixture
def project(tmp_path, monkeypatch):
    from tracecad import engine

    def generate(design, dest, earlier_no_connects=()):
        (dest / "design.json").write_text(json.dumps(design))
        for filename in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
            (dest / filename).write_text(filename)
        return []

    monkeypatch.setattr(engine, "generate", generate)
    store = Store(tmp_path)
    revision = store.save({"name": "board"}, None)["revision"]
    return store, revision


def test_revision_dates_and_legacy_fallbacks(project):
    store, first = project
    first_time = store.list()[0]["modified_at"]
    second = store.save({"name": "board"}, first)["revision"]
    second_time = store.list()[0]["modified_at"]
    restored = store.restore("board", first, second)["revision"]
    restored_time = store.list()[0]["modified_at"]
    assert datetime.fromisoformat(first_time) <= datetime.fromisoformat(second_time) <= datetime.fromisoformat(restored_time)
    directory = store.source("board", restored)
    manifest = directory / "manifest.json"
    data = json.loads(manifest.read_text())
    del data["created_at"]
    manifest.write_text(json.dumps(data))
    receipt = directory / "attribution.json"
    receipt.write_text(json.dumps({"created_at": 1234567890}))
    assert store.list()[0]["modified_at"] == datetime.fromtimestamp(1234567890, UTC).isoformat()
    receipt.unlink()
    receipt.symlink_to(manifest)
    os.utime(manifest, (1000000000, 1000000000))
    assert store.list()[0]["modified_at"] == datetime.fromtimestamp(1000000000, UTC).isoformat()
    manifest.write_text("{")
    assert store.list()[0]["modified_at"] is None
    manifest.unlink()
    assert store.list()[0]["modified_at"] is None


def add_job(store, revision, number, status, files=(), findings=None):
    job_id = f"{number:032x}"
    directory = store.job_dir("board", job_id)
    (directory / "files").mkdir(parents=True)
    for filename in files:
        (directory / "files" / filename).write_text("render")
    job = {"id": job_id, "revision": revision, "kind": "preview", "status": status,
           "findings": findings or [], "files": list(files), "created_at": f"2026-01-{number:02d}T00:00:00+00:00"}
    (directory / "job.json").write_text(json.dumps(job))
    return job_id


def test_preview_states_and_image_selection(project):
    store, head = project
    jobs = Jobs(store)
    empty = {"job_id": None, "revision": None, "file": None, "state": "missing"}
    assert jobs.preview_summary("board", head) == empty
    older = "b" * 32
    old_job = add_job(store, older, 1, "ready", ["schematic.svg", "iso.png"])
    assert jobs.preview_summary("board", head) == {
        "job_id": old_job, "revision": older, "file": "iso.png", "state": "outdated",
    }
    active = add_job(store, head, 2, "running")
    assert jobs.preview_summary("board", head)["state"] == "rendering"
    assert jobs.preview_summary("board", head)["job_id"] == old_job
    metadata = store.job_dir("board", active) / "job.json"
    job = json.loads(metadata.read_text())
    job.update(status="failed")
    metadata.write_text(json.dumps(job))
    assert jobs.preview_summary("board", head)["state"] == "failed"
    job.update(status="ready", files=["top.png"])
    (metadata.parent / "files" / "top.png").write_text("top")
    metadata.write_text(json.dumps(job))
    assert jobs.preview_summary("board", head) == {**empty, "state": "current"}
    job.update(status="failed", findings=[{"severity": "error"}])
    metadata.write_text(json.dumps(job))
    assert jobs.preview_summary("board", head)["state"] == "current"
    image = add_job(store, head, 3, "ready", ["schematic.svg", "iso.png"])
    summary = jobs.preview_summary("board", head)
    assert summary == {"job_id": image, "revision": head, "file": "iso.png", "state": "current"}
    assert jobs.file("board", image, summary["file"]).is_file()
    (store.job_dir("board", image) / "files" / "iso.png").unlink()
    assert jobs.preview_summary("board", head)["file"] == "schematic.svg"


def test_current_preview_never_uses_older_head_job_image(project):
    store, head = project
    add_job(store, head, 1, "ready", ["schematic.svg"])
    add_job(store, head, 2, "ready", ["top.png"])
    assert Jobs(store).preview_summary("board", head) == {
        "job_id": None, "revision": None, "file": None, "state": "current",
    }


@pytest.mark.parametrize("findings", [None, {}, "error", 1, []])
def test_failed_preview_requires_nonempty_findings_list(project, findings):
    store, head = project
    job_id = add_job(store, head, 1, "failed", ["schematic.svg"])
    metadata = store.job_dir("board", job_id) / "job.json"
    job = json.loads(metadata.read_text())
    job["findings"] = findings
    metadata.write_text(json.dumps(job))
    assert Jobs(store).preview_summary("board", head)["state"] == "failed"


@pytest.mark.parametrize("status", [None, "unknown", [], {}])
def test_malformed_job_status_does_not_mask_a_valid_preview(project, status):
    store, head = project
    image = add_job(store, head, 1, "ready", ["schematic.svg", "iso.png"])
    add_job(store, head, 2, status, ["schematic.svg"])
    assert Jobs(store).preview_summary("board", head) == {
        "job_id": image, "revision": head, "file": "iso.png", "state": "current",
    }


def test_symlinked_metadata_is_ignored(project, tmp_path):
    store, head = project
    job_id = add_job(store, head, 1, "ready", ["iso.png"])
    for path in (store.job_dir("board", job_id) / "job.json", store.source("board", head) / "manifest.json"):
        target = tmp_path / f"linked-{path.name}"
        path.rename(target)
        path.symlink_to(target)
    assert store.list()[0]["modified_at"] is None
    assert Jobs(store).preview_summary("board", head)["state"] == "missing"


def test_deeply_nested_metadata_does_not_break_summaries(project):
    store, head = project
    directory = store.source("board", head)
    manifest = directory / "manifest.json"
    original = json.loads(manifest.read_text())
    nested = "[" * 2000 + "0" + "]" * 2000
    manifest.write_text(nested)
    assert store.list()[0]["modified_at"] is None
    del original["created_at"]
    manifest.write_text(json.dumps(original))
    (directory / "attribution.json").write_text(nested)
    assert store.list()[0]["modified_at"] is not None
    bad_job = store.job_dir("board", "a" * 32)
    bad_job.mkdir(parents=True)
    (bad_job / "job.json").write_text(nested)
    valid = add_job(store, head, 1, "ready", ["schematic.svg"])
    assert Jobs(store).preview_summary("board", head)["job_id"] == valid


def test_project_list_api_shape(project):
    store, revision = project
    with TestClient(create_app(store, None), base_url="http://localhost") as client:
        response = client.get("/api/projects")
    assert response.status_code == 200
    assert response.json() == [{
        "name": "board", "revision": revision, "modified_at": store.list()[0]["modified_at"],
        "preview": {"state": "missing", "job_id": None, "revision": None, "file": None},
    }]


def test_project_list_drops_projects_that_vanish(project, monkeypatch):
    store, _ = project
    store.save({"name": "other"}, None)
    original = Jobs._jobs

    def scan(self, root):
        if root.parent.name == "board":
            shutil.rmtree(root.parent)
        yield from original(self, root)

    monkeypatch.setattr(Jobs, "_jobs", scan)
    with TestClient(create_app(store, None), base_url="http://localhost") as client:
        assert [item["name"] for item in client.get("/api/projects").json()] == ["other"]


def test_accounts_list_excludes_other_users(identity_db, tmp_path, monkeypatch):
    from tracecad.cli import example
    from tracecad.identity import policy, scoped_store
    from tracecad.identity.context import Principal, bind
    from tracecad.identity.db import connect, now
    from tracecad.identity.scoped_store import ScopedStore

    with connect(identity_db, write=True) as conn:
        for user in ("alice", "bob", "viewer"):
            conn.execute(
                """INSERT INTO users (id, email, email_normalized, display_name, password_hash,
                                      site_role, status, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, 'hash', 'member', 'active', %s, %s)""",
                (user, f"{user}@example.com", f"{user}@example.com", user, now(), now()),
            )
    raw = Store(tmp_path)
    scoped = ScopedStore(raw)
    for user in ("alice", "bob", "viewer"):
        with bind(Principal(identity_db, user, "member", "web")):
            design = example("led-circuit")
            design["name"] = f"{user}-board"
            scoped.save(design, None)
    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    app = create_app(raw, None, identity_db=identity_db)
    endpoint = next(route.endpoint for route in app.routes if getattr(route, "path", None) == "/api/projects")
    for user in ("alice", "bob"):
        with bind(Principal(identity_db, user, "member", "web")):
            projects = endpoint()
        assert [project["name"] for project in projects] == [f"{user}-board"]
        assert projects[0]["role"] == "owner"
        assert projects[0]["preview"]["state"] == "missing"

    with connect(identity_db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug = %s", ("alice-board",)).fetchone()["id"]
        conn.execute(
            """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
               VALUES (%s, 'viewer', 'viewer', 'alice', %s, %s)""",
            (project_id, now(), now()),
        )
    viewer = Principal(identity_db, "viewer", "member", "web")
    with bind(viewer):
        projects = endpoint()
    assert [(item["name"], item["role"], item["preview"]["state"]) for item in projects] == [
        ("alice-board", "viewer", "missing"), ("viewer-board", "owner", "missing"),
    ]

    original_summary = Jobs.preview_summary
    original_connect = scoped_store.connect
    seen = []
    queries = []

    def track_summary(self, name, revision):
        seen.append(name)
        assert self.store is raw
        return original_summary(self, name, revision)

    def track_connect(*args, **kwargs):
        queries.append(1)
        return original_connect(*args, **kwargs)

    def unexpected_access_check(*args, **kwargs):
        pytest.fail("summary performed an additional authorization query")

    monkeypatch.setattr(Jobs, "preview_summary", track_summary)
    monkeypatch.setattr(scoped_store, "connect", track_connect)
    monkeypatch.setattr(policy, "connect", unexpected_access_check)
    with bind(viewer):
        projects = endpoint()
    assert seen == ["alice-board", "viewer-board"]
    assert len(queries) == 1
    assert [item["name"] for item in projects] == seen
    assert {key: projects[0][key] for key in (
        "owner_name", "general_access", "access_source", "direct_role", "member_count"
    )} == {
        "owner_name": "alice", "general_access": "private", "access_source": "direct",
        "direct_role": "viewer", "member_count": 1,
    }
    assert projects[1]["access_source"] == "owner"
    assert isinstance(projects[1]["member_count"], int)
    assert all("owner_email" not in item for item in projects)
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE projects SET general_access = 'editor' WHERE id = %s", (project_id,))
    with bind(Principal(identity_db, "bob", "member", "web")):
        workspace_projects = endpoint()
    shared = next(item for item in workspace_projects if item["name"] == "alice-board")
    assert (shared["access_source"], shared["direct_role"], shared["member_count"]) == ("workspace", None, None)
    assert shared["general_access"] == "editor"
    assert "owner_email" not in shared
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE users SET status = 'disabled' WHERE id = 'alice'")
    with bind(Principal(identity_db, "bob", "member", "web")):
        assert [item["name"] for item in endpoint()] == ["bob-board"]
    with bind(viewer):
        assert endpoint()[0]["general_access"] == "private"
    with connect(identity_db, write=True) as conn:
        conn.execute("DELETE FROM project_members WHERE project_id = %s AND user_id = 'viewer'", (project_id,))
    seen.clear()
    queries.clear()
    with bind(viewer):
        projects = endpoint()
    assert seen == ["viewer-board"]
    assert len(queries) == 1
    assert [(item["name"], item["role"], item["preview"]["state"]) for item in projects] == [
        ("viewer-board", "owner", "missing"),
    ]
