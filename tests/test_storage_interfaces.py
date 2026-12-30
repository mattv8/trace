from contextlib import nullcontext

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_accounting import account, firmware_projects  # noqa: F401
from test_ledger_disposal import make_run

from tracecad.firmware import storage
from tracecad.firmware.ledger import Ledger
from tracecad.firmware.service import ledger_for
from tracecad.identity.context import Principal, bind
from tracecad.identity.db import connect, now
from tracecad.identity.tool_policy import guard
from tracecad.store import Store


def tools(store):
    registered = {}

    def expose(function):
        registered[function.__name__] = function
        return function

    storage.register_tools(expose, store)
    return registered


def test_tools_enforce_roles_and_hide_owner_records(firmware_projects, account):  # noqa: F811
    registered = tools(firmware_projects)
    with bind(account):
        ledger = ledger_for(firmware_projects, "second")
        run_id = make_run(ledger, "experiment", "pass", trace_bytes=10)
        owner = registered["firmware_storage"]("second", "case")
        assert owner["records"][0]["id"] == run_id
    editor = Principal(db=account.db, user_id="editor", site_role="member", source="agent")
    for role in ("editor", "viewer"):
        with connect(account.db, write=True) as conn:
            conn.execute("UPDATE project_members SET role=%s WHERE user_id='editor'", (role,))
        with bind(editor):
            shared = registered["firmware_storage"]("second", "case")
            assert "records" not in shared and "estimate_bytes" not in shared
            with pytest.raises(PermissionError):
                registered["firmware_storage_clear"]("second", [run_id])
    with bind(account):
        assert registered["firmware_storage_clear"]("second", [run_id])["records"] == []


def test_http_owner_account_and_validation(firmware_projects, account):  # noqa: F811
    app = FastAPI()
    storage.install(app, firmware_projects)
    with bind(account), TestClient(app) as client:
        assert client.get("/api/account/firmware-storage").json()["records"] == []
        ledger = ledger_for(firmware_projects, "second")
        run_id = make_run(ledger, "experiment", "pass", trace_bytes=10)
        response = client.post("/api/account/firmware-storage/clear", json={"project": "second", "ids": [run_id]})
        assert response.status_code == 200
        assert response.json()["records"] == []
        for payload in (
            {"project": "second", "ids": []},
            {"project": "second", "ids": ["a" * 32] * 101},
            {"project": "second", "ids": [12]},
            {"project": "../bad", "ids": ["a" * 32]},
            {"project": "second", "ids": ["bad"]},
            {"project": "second", "ids": ["a" * 32], "extra": 1},
        ):
            assert client.post("/api/account/firmware-storage/clear", json=payload).status_code == 422


def test_tool_validation_does_not_accept_malformed_arguments(firmware_projects, account):  # noqa: F811
    registered = tools(firmware_projects)
    with bind(account):
        for name, scenario in (("../bad", None), ("second", ""), ("second", "x" * 129), ("second", 42)):
            with pytest.raises(ValueError):
                registered["firmware_storage"](name, scenario)
        for ids in ([], ["a" * 32] * 101, ["bad"], [123], "a" * 32):
            with pytest.raises(ValueError):
                registered["firmware_storage_clear"]("second", ids)


def test_http_clear_refuses_shared_project(firmware_projects, account):  # noqa: F811
    with bind(account):
        run_id = make_run(ledger_for(firmware_projects, "second"), "experiment", "pass")
    app = FastAPI()
    storage.install(app, firmware_projects)
    editor = Principal(db=account.db, user_id="editor", site_role="member", source="web")
    with bind(editor), TestClient(app) as client, pytest.raises(PermissionError):
        client.post("/api/account/firmware-storage/clear", json={"project": "second", "ids": [run_id]})


def guarded_clear(store):
    return guard("firmware_storage_clear", tools(store)["firmware_storage_clear"])


def _set_state(db, state):
    with connect(db, write=True) as conn:
        conn.execute("UPDATE projects SET state = %s WHERE slug = 'second'", (state,))


def _add_member(db, user_id, role):
    with connect(db, write=True) as conn:
        conn.execute(
            """INSERT INTO users (id, email, email_normalized, display_name, password_hash,
                                  site_role, status, created_at, updated_at)
               VALUES (%s, %s, %s, %s, 'hash', 'member', 'active', %s, %s)""",
            (user_id, f"{user_id}@example.test", f"{user_id}@example.test", user_id, now(), now()),
        )
    if role is not None:
        with connect(db, write=True) as conn:
            conn.execute(
                """INSERT INTO project_members (project_id, user_id, role, granted_by, created_at, updated_at)
                   VALUES ((SELECT id FROM projects WHERE slug = 'second'), %s, %s, 'user', %s, %s)""",
                (user_id, role, now(), now()),
            )


def _second_ledger(root):
    """The raw firmware ledger, read past the access checks that gate archived projects."""
    return Ledger(root / "projects" / "second" / "firmware-lab")


def test_archived_owner_clears_disposable_records_through_guard(firmware_projects, account, tmp_path):  # noqa: F811
    clear = guarded_clear(firmware_projects)
    with bind(account):
        run_id = make_run(ledger_for(firmware_projects, "second"), "experiment", "pass", trace_bytes=10)
    ledger = _second_ledger(tmp_path)
    reclaimable = [(row["id"], row["estimated_bytes"]) for row in ledger.disposable()]
    assert reclaimable == [(run_id, 10)]
    _set_state(account.db, "archived")
    with bind(account):
        result = clear("second", [run_id])
    assert result["records"] == []
    assert ledger.disposable() == []


@pytest.mark.parametrize(("state", "user", "error"), [
    ("archived", "user", None),
    ("archived", "editor", FileNotFoundError),
    ("archived", "viewer", FileNotFoundError),
    ("archived", "outsider", FileNotFoundError),
    ("active", "editor", PermissionError),
    ("active", "viewer", PermissionError),
    ("active", "outsider", FileNotFoundError),
    ("provisioning", "user", FileNotFoundError),
])
def test_guarded_clear_by_state_and_role(firmware_projects, account, tmp_path, state, user, error):  # noqa: F811
    clear = guarded_clear(firmware_projects)
    with bind(account):
        run_id = make_run(ledger_for(firmware_projects, "second"), "experiment", "pass", trace_bytes=10)
    _add_member(account.db, "viewer", "viewer")
    _add_member(account.db, "outsider", None)
    _set_state(account.db, state)
    principal = Principal(db=account.db, user_id=user, site_role="member", source="agent")
    with bind(principal), (pytest.raises(error) if error else nullcontext()):
        clear("second", [run_id])
    remaining = [row["id"] for row in _second_ledger(tmp_path).disposable()]
    assert remaining == ([] if error is None else [run_id])


def test_non_account_stores_refuse_gracefully(tmp_path):
    store = Store(tmp_path)
    registered = tools(store)
    with pytest.raises(ValueError, match="account"):
        registered["firmware_storage"]("project")
    app = FastAPI()
    storage.install(app, store)
    with TestClient(app) as client:
        assert client.get("/api/account/firmware-storage").status_code == 503
