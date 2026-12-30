"""Project access must fail closed outside a bound request."""

import base64
import json
from contextlib import contextmanager, nullcontext

import pytest

from tracecad.cli import example
from tracecad.firmware.refusals import Refusal
from tracecad.firmware.service import Lab
from tracecad.identity import scoped_store, tool_policy
from tracecad.identity.context import Principal, bind
from tracecad.identity.db import connect, now
from tracecad.identity.policy import effective_role
from tracecad.identity.projects import adopt, authorize
from tracecad.identity.scoped_store import ScopedStore
from tracecad.store import Store


def test_anonymous_cannot_list_or_access_projects(tmp_path):
    store = ScopedStore(Store(tmp_path))
    with pytest.raises(PermissionError):
        store.list()
    with pytest.raises(PermissionError):
        store.inspect("private")
    with pytest.raises(PermissionError):
        store.job_dir("private", "0" * 32)
    with pytest.raises(PermissionError):
        store.designs("private", "0" * 32)


def _user(db, user_id):
    with connect(db, write=True) as conn:
        conn.execute(
            """INSERT INTO users (id, email, email_normalized, display_name, password_hash,
                                  site_role, status, created_at, updated_at)
               VALUES (%s, %s, %s, %s, 'hash', 'member', 'active', %s, %s)""",
            (user_id, f"{user_id}@example.com", f"{user_id}@example.com", user_id, now(), now()),
        )


def test_project_roles_and_revision_attribution(identity_db, tmp_path):
    for user_id in ("owner", "viewer", "editor", "outsider"):
        _user(identity_db, user_id)
    store = ScopedStore(Store(tmp_path))
    owner = Principal(identity_db, "owner", "member", "web")
    with bind(owner):
        created = store.save(example("led-circuit"), None)
        assert store.list()[0]["role"] == "owner"
    with connect(identity_db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug = %s", ("led-circuit",)).fetchone()["id"]
        for user_id in ("viewer", "editor"):
            conn.execute(
                """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
                   VALUES (%s, %s, %s, 'owner', %s, %s)""",
                (project_id, user_id, user_id, now(), now()),
            )
    with bind(Principal(identity_db, "viewer", "member", "web")):
        assert store.inspect("led-circuit")["revision"] == created["revision"]
        assert store.inspect("led-circuit", include_revision_created_at=True)["revision_created_at"][created["revision"]]
        assert next(store.designs("led-circuit", created["revision"]))[1] == created["design"]
        assert store.list()[0]["role"] == "viewer"
        with pytest.raises(PermissionError):
            authorize("led-circuit", "run")
        with pytest.raises(PermissionError):
            store.save(example("led-circuit"), created["revision"])
    with bind(Principal(identity_db, "outsider", "admin", "web")):
        assert store.list() == []
        with pytest.raises(FileNotFoundError):
            store.inspect("led-circuit")
        with pytest.raises(FileNotFoundError):
            store.inspect("led-circuit", include_revision_created_at=True)
        with pytest.raises(FileNotFoundError):
            store.job_dir("led-circuit", "0" * 32)
        with pytest.raises(FileNotFoundError):
            store.designs("led-circuit", created["revision"])
    with bind(Principal(identity_db, "editor", "member", "mcp")):
        assert authorize("led-circuit", "run") == "editor"
        updated = store.restore("led-circuit", created["revision"], created["revision"])
    with connect(identity_db) as conn:
        author = conn.execute(
            "SELECT user_id, source FROM revision_authors WHERE project_id = %s AND revision_id = %s",
            (project_id, updated["revision"]),
        ).fetchone()
        assert author == {"user_id": "editor", "source": "mcp"}


def test_hosted_create_cannot_claim_existing_unregistered_directory(identity_db, tmp_path):
    _user(identity_db, "owner")
    raw = Store(tmp_path)
    original = raw.save(example("led-circuit"), None)
    with bind(Principal(identity_db, "owner", "member", "web")), pytest.raises(FileNotFoundError):
        ScopedStore(raw).save(example("led-circuit"), None)
    assert raw.inspect("led-circuit")["revision"] == original["revision"]
    adopt(identity_db, raw, "led-circuit", "owner@example.com")
    with bind(Principal(identity_db, "owner", "member", "web")):
        assert ScopedStore(raw).inspect("led-circuit")["revision"] == original["revision"]


def test_failed_initial_generation_releases_slug(identity_db, tmp_path, monkeypatch):
    from tracecad import engine

    _user(identity_db, "owner")
    _user(identity_db, "other")
    store = ScopedStore(Store(tmp_path))
    generate = engine.generate

    def fail(*args, **kwargs):
        raise ValueError("generation failed")

    monkeypatch.setattr(engine, "generate", fail)
    with bind(Principal(identity_db, "owner", "member", "web")), pytest.raises(ValueError):
        store.save(example("led-circuit"), None)
    monkeypatch.setattr(engine, "generate", generate)
    with bind(Principal(identity_db, "other", "member", "web")):
        assert store.save(example("led-circuit"), None)["name"] == "led-circuit"


def test_invalid_first_save_does_not_reserve_slug(identity_db, tmp_path):
    _user(identity_db, "owner")
    store = ScopedStore(Store(tmp_path))
    with bind(Principal(identity_db, "owner", "member", "web")), pytest.raises(ValueError):
        store.save({"name": "led-circuit"}, None)
    with connect(identity_db) as conn:
        assert conn.execute("SELECT id FROM projects WHERE slug = %s", ("led-circuit",)).fetchone() is None


def test_inspect_recovers_revision_attribution_after_commit_failure(identity_db, tmp_path, monkeypatch):
    _user(identity_db, "owner")
    store = ScopedStore(Store(tmp_path))
    principal = Principal(identity_db, "owner", "member", "web")
    original_connect = scoped_store.connect
    with bind(principal):
        created = store.save(example("led-circuit"), None)

        @contextmanager
        def fail_commit(dsn, *, write=False):
            with original_connect(dsn, write=write) as conn:
                yield conn
                if write:
                    raise RuntimeError("simulated commit failure")

        monkeypatch.setattr(scoped_store, "connect", fail_commit)
        with pytest.raises(RuntimeError, match="simulated commit failure"):
            store.restore("led-circuit", created["revision"], created["revision"])
        monkeypatch.setattr(scoped_store, "connect", original_connect)
        recovered = store.inspect("led-circuit")
        store.inspect("led-circuit")
    with connect(identity_db) as conn:
        assert conn.execute(
            "SELECT user_id, source FROM revision_authors WHERE revision_id = %s",
            (recovered["revision"],),
        ).fetchone() == {"user_id": "owner", "source": "web"}
        assert conn.execute(
            "SELECT count(*) AS n FROM audit_events WHERE target_id = %s AND action = 'project.restore'",
            (recovered["revision"],),
        ).fetchone()["n"] == 1


def test_inspect_recovers_initial_publication_after_commit_failure(identity_db, tmp_path, monkeypatch):
    _user(identity_db, "owner")
    store = ScopedStore(Store(tmp_path))
    original_connect = scoped_store.connect
    writes = 0

    @contextmanager
    def fail_publication_commit(dsn, *, write=False):
        nonlocal writes
        with original_connect(dsn, write=write) as conn:
            yield conn
            if write:
                writes += 1
                if writes == 2:
                    raise RuntimeError("simulated commit failure")

    with bind(Principal(identity_db, "owner", "member", "web")):
        monkeypatch.setattr(scoped_store, "connect", fail_publication_commit)
        with pytest.raises(RuntimeError, match="simulated commit failure"):
            store.save(example("led-circuit"), None)
        monkeypatch.setattr(scoped_store, "connect", original_connect)
        recovered = store.inspect("led-circuit")
        assert store.list()[0]["revision"] == recovered["revision"]
    with connect(identity_db) as conn:
        assert conn.execute(
            "SELECT user_id FROM revision_authors WHERE revision_id = %s", (recovered["revision"],)
        ).fetchone()["user_id"] == "owner"


@pytest.mark.parametrize(("direct", "workspace", "active_role", "paused_role"), [
    (None, "private", None, None),
    (None, "viewer", "viewer", None),
    (None, "editor", "editor", None),
    ("viewer", "private", "viewer", "viewer"),
    ("viewer", "viewer", "viewer", "viewer"),
    ("viewer", "editor", "editor", "viewer"),
    ("editor", "private", "editor", "editor"),
    ("editor", "viewer", "editor", "editor"),
    ("editor", "editor", "editor", "editor"),
])
def test_disabling_the_owner_pauses_only_workspace_access(direct, workspace, active_role, paused_role):
    assert effective_role("owner", "member", direct, workspace) == active_role
    assert effective_role("owner", "member", direct, workspace, owner_active=False) == paused_role


def _set_project_state(db, name, state):
    with connect(db, write=True) as conn:
        conn.execute("UPDATE projects SET state = %s WHERE slug = %s", (state, name))


@pytest.mark.parametrize(("state", "user", "error"), [
    ("archived", "owner", None),
    ("archived", "editor", FileNotFoundError),
    ("archived", "viewer", FileNotFoundError),
    ("archived", "outsider", FileNotFoundError),
    ("provisioning", "owner", FileNotFoundError),
    ("active", "editor", None),
    ("active", "viewer", PermissionError),
    ("active", "outsider", FileNotFoundError),
])
def test_clear_guard_opens_archived_projects_only_to_owner(identity_db, tmp_path, state, user, error):
    for user_id in ("owner", "editor", "viewer", "outsider"):
        _user(identity_db, user_id)
    store = ScopedStore(Store(tmp_path))
    with bind(Principal(identity_db, "owner", "member", "web")):
        store.save(example("led-circuit"), None)
    _grant(identity_db, "led-circuit", "editor", "editor")
    _grant(identity_db, "led-circuit", "viewer", "viewer")
    _set_project_state(identity_db, "led-circuit", state)
    with bind(Principal(identity_db, user, "member", "web")), (pytest.raises(error) if error else nullcontext()):
        tool_policy.authorize_call("firmware_storage_clear", {"name": "led-circuit"})


def test_archived_owner_exemption_covers_only_storage_clear(identity_db, tmp_path):
    _user(identity_db, "owner")
    store = ScopedStore(Store(tmp_path))
    with bind(Principal(identity_db, "owner", "member", "web")):
        store.save(example("led-circuit"), None)
    _set_project_state(identity_db, "led-circuit", "archived")
    with bind(Principal(identity_db, "owner", "member", "web")), pytest.raises(FileNotFoundError):
        tool_policy.authorize_call("project_inspect", {"name": "led-circuit"})


def test_firmware_reuse_guard_checks_source_run(monkeypatch):
    calls = []
    monkeypatch.setattr(tool_policy, "authorize", lambda name, capability: calls.append((name, capability)))
    tool_policy.authorize_call("firmware_reuse", {"name": "destination", "from_project": "source"})
    assert calls == [("destination", "write"), ("source", "run")]
    calls.clear()
    tool_policy.authorize_call("firmware_reuse", {"name": "destination", "from_project": "destination"})
    assert calls == [("destination", "write")]


@pytest.mark.parametrize("error_type", [PermissionError, FileNotFoundError])
def test_firmware_reuse_guard_hides_source_authorization_failure(monkeypatch, error_type):
    from tracecad.firmware.refusals import Refusal
    from tracecad.identity import tool_policy

    def check(name, _capability):
        if name == "source":
            raise error_type("private detail")

    monkeypatch.setattr(tool_policy, "authorize", check)
    with pytest.raises(Refusal) as refused:
        tool_policy.authorize_call("firmware_reuse", {"name": "destination", "from_project": "source"})
    assert refused.value.code == "source-unavailable"
    assert str(refused.value) == "source project not found or inaccessible"


def test_workspace_access_and_direct_precedence(identity_db, tmp_path):
    for user in ("owner", "direct", "workspace"):
        _user(identity_db, user)
    store = ScopedStore(Store(tmp_path))
    with bind(Principal(identity_db, "owner", "member", "web")):
        store.save(example("led-circuit"), None)
    with connect(identity_db, write=True) as conn:
        project_id = conn.execute(
            "UPDATE projects SET general_access = 'viewer' WHERE slug = 'led-circuit' RETURNING id"
        ).fetchone()["id"]
        conn.execute(
            """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
               VALUES (%s, 'direct', 'viewer', 'owner', %s, %s)""",
            (project_id, now(), now()),
        )
    workspace = Principal(identity_db, "workspace", "member", "web")
    with bind(workspace):
        assert authorize("led-circuit", "read") == "viewer"
        for capability in ("write", "run", "share"):
            with pytest.raises(PermissionError):
                authorize("led-circuit", capability)
        item = store.list()[0]
        assert not {"owner_name", "owner_email", "general_access", "access_source"} & item.keys()
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE projects SET general_access = 'editor' WHERE id = %s", (project_id,))
    with bind(workspace):
        for capability in ("read", "write", "run"):
            assert authorize("led-circuit", capability) == "editor"
        with pytest.raises(PermissionError):
            authorize("led-circuit", "share")
    with bind(Principal(identity_db, "direct", "member", "web")):
        item = store.list_with_sharing()[0]
        assert (item["role"], item["direct_role"], item["access_source"]) == ("editor", "viewer", "direct")
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE users SET status = 'disabled' WHERE id = 'owner'")
    with bind(workspace), pytest.raises(FileNotFoundError):
        authorize("led-circuit", "read")
    with bind(Principal(identity_db, "direct", "member", "web")):
        assert authorize("led-circuit", "read") == "viewer"
        assert store.list_with_sharing()[0]["general_access"] == "private"
    with connect(identity_db, write=True) as conn:
        conn.execute("UPDATE projects SET state = 'archived' WHERE id = %s", (project_id,))
    with bind(Principal(identity_db, "direct", "member", "web")), pytest.raises(FileNotFoundError):
        authorize("led-circuit", "read")


SOURCE = "firmware-source"
DESTINATION = "firmware-destination"
FLASH_B64 = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()


def _firmware_project(db, store, owner, name):
    design = {**example("garage-controller"), "name": name}
    component = next(item for item in design["components"] if item["ref"] == "U1")
    component["mcu"] = {"target": "esp32-mini-1-n4", "pads": {"32": "11"},
                        "source": "https://www.espressif.com/sites/default/files/documentation/esp32-mini-1_datasheet_en.pdf"}
    with bind(Principal(db, owner, "member", "web")):
        return store.save(design, None)["revision"]


def _grant(db, name, user, role):
    with connect(db, write=True) as conn:
        project_id = conn.execute("SELECT id FROM projects WHERE slug = %s", (name,)).fetchone()["id"]
        conn.execute(
            """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
               VALUES (%s, %s, %s, 'owner', %s, %s)""",
            (project_id, user, role, now(), now()),
        )


def _revoke(db, name, user):
    with connect(db, write=True) as conn:
        conn.execute(
            """DELETE FROM project_members WHERE user_id = %s
               AND project_id = (SELECT id FROM projects WHERE slug = %s)""",
            (user, name),
        )


@pytest.mark.parametrize("case", ["missing", "archived", "different-owner", "viewer-only"])
def test_hosted_reuse_refuses_unusable_sources_uniformly(identity_db, tmp_path, case):
    for user_id in ("owner", "other", "editor"):
        _user(identity_db, user_id)
    store = ScopedStore(Store(tmp_path))
    destination_revision = _firmware_project(identity_db, store, "owner", DESTINATION)
    _grant(identity_db, DESTINATION, "editor", "editor")
    source, revision = SOURCE, "0" * 32
    if case == "missing":
        source = "no-such-project"
    else:
        revision = _firmware_project(identity_db, store, "other" if case == "different-owner" else "owner", SOURCE)
        if case == "viewer-only":
            _grant(identity_db, SOURCE, "editor", "viewer")
        else:
            _grant(identity_db, SOURCE, "editor", "editor")
        if case == "archived":
            with connect(identity_db, write=True) as conn:
                conn.execute("UPDATE projects SET archived_at = %s WHERE slug = %s", (now(), SOURCE))
    with bind(Principal(identity_db, "editor", "member", "web")), pytest.raises(Refusal) as refused:
        Lab(store, "hosted").reuse(DESTINATION, destination_revision, "U1", revision, from_project=source)
    assert (refused.value.code, str(refused.value)) == ("source-unavailable", "source project not found or inaccessible")


def test_hosted_provenance_follows_source_read_access(identity_db, tmp_path):
    for user_id in ("owner", "editor", "viewer", "reader"):
        _user(identity_db, user_id)
    store = ScopedStore(Store(tmp_path))
    source_revision = _firmware_project(identity_db, store, "owner", SOURCE)
    destination_revision = _firmware_project(identity_db, store, "owner", DESTINATION)
    _grant(identity_db, SOURCE, "editor", "editor")
    _grant(identity_db, DESTINATION, "editor", "editor")
    _grant(identity_db, DESTINATION, "viewer", "viewer")
    _grant(identity_db, DESTINATION, "reader", "viewer")
    _grant(identity_db, SOURCE, "reader", "viewer")
    lab = Lab(store, "hosted")
    with bind(Principal(identity_db, "owner", "member", "web")):
        image = lab.register(SOURCE, source_revision, "U1", FLASH_B64)["image"]

    with bind(Principal(identity_db, "editor", "member", "web")):
        result = lab.reuse(DESTINATION, destination_revision, "U1", source_revision,
                           from_project=SOURCE, image=image)
    assert result["from_project"] == SOURCE and result["image"] == image

    def upload_as(user):
        with bind(Principal(identity_db, user, "member", "web")):
            return lab.capabilities(DESTINATION)["uploads"]["U1"]

    def assert_redacted(upload):
        assert upload["source_redacted"] is True
        for key in ("source_project", "source_revision", "source_ref", "from_revision"):
            assert key not in upload
        dumped = json.dumps(upload)
        assert SOURCE not in dumped and source_revision not in dumped

    editor = upload_as("editor")
    assert editor["source_project"] == SOURCE and editor["source_revision"] == source_revision
    assert "source_redacted" not in editor
    assert upload_as("reader")["source_project"] == SOURCE
    assert_redacted(upload_as("viewer"))
    _revoke(identity_db, SOURCE, "reader")
    assert_redacted(upload_as("reader"))
