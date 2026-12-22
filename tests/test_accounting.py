import json
import threading

import pytest

from tracecad.jobs import Jobs


def test_worker_records_execution_timestamps(tmp_path, monkeypatch):
    from test_jobs import Store

    store = Store(tmp_path)
    jobs = Jobs(store)
    job = jobs.submit("project", store.revision, "checks")
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: {"status": "ready", "findings": []})

    assert jobs.run_once()
    result = json.loads((store.job_dir("project", job["id"]) / "job.json").read_text())
    assert isinstance(result["started_at"], int)
    assert result["finished_at"] >= result["started_at"]
    assert result["duration_ms"] >= 0


@pytest.fixture
def account(identity_db):
    from tracecad.identity.context import Principal
    from tracecad.identity.db import connect, now

    with connect(identity_db, write=True) as conn:
        conn.execute(
            """INSERT INTO users (id, email, email_normalized, display_name, password_hash,
               site_role, status, created_at, updated_at)
               VALUES ('user', 'user@example.test', 'user@example.test', 'User', 'hash',
                       'admin', 'active', %s, %s)""", (now(), now()),
        )
        conn.execute(
            """INSERT INTO projects (id, slug, owner_id, state, created_at, updated_at)
               VALUES ('project-id', 'project', 'user', 'active', %s, %s)""", (now(), now()),
        )
    return Principal(db=identity_db, user_id="user", site_role="admin", source="web")


def test_queued_limit_reconciles_completed_offline_jobs(tmp_path, monkeypatch, account):
    from test_jobs import Store

    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    store = Store(tmp_path)
    jobs = Jobs(store)
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args: {"status": "ready", "findings": []})
    with bind(account):
        jobs.submit("project", store.revision, "checks")
        jobs.submit("project", store.revision, "checks")
        with pytest.raises(RuntimeError, match="pending"):
            jobs.submit("project", store.revision, "checks")
        assert jobs.run_once()
        jobs.submit("project", store.revision, "checks")
    with connect(account.db) as conn:
        row = conn.execute("SELECT * FROM job_usage WHERE status = 'ready'").fetchone()
        assert row["status"] == "ready"
        assert row["duration_ms"] is not None


def test_simulation_excludes_concurrent_calls_and_recovers_abandoned(account):
    from tracecad.identity.accounting import simulation
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now

    with connect(account.db, write=True) as conn:
        conn.execute(
            """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id,
               submitted_at, started_at, status)
               VALUES ('old', 'simulation:test', 'old', 'project-id', 'user', %s, %s, 'running')""",
            (now(), now()),
        )
    entered, release = threading.Event(), threading.Event()

    def run():
        with bind(account), simulation("project", "test"):
            entered.set()
            assert release.wait(5)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert entered.wait(5)
        with bind(account), pytest.raises(RuntimeError, match="running"), simulation("project", "test"):
            pass
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    with connect(account.db) as conn:
        rows = conn.execute("SELECT status FROM job_usage ORDER BY id").fetchall()
    assert sorted(row["status"] for row in rows) == ["failed", "ready"]


@pytest.mark.parametrize(
    ("result_status", "metered_status", "outcome"),
    [("unavailable", "failed", "failure"), ("failed", "failed", "failure"),
     ("error", "failed", "failure"), ("partial", "ready", "success"),
     ("ready", "ready", "success")],
)
def test_run_simulation_records_result_status(account, result_status, metered_status, outcome):
    from tracecad.identity.accounting import run_simulation
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    expected = {"status": result_status, "data": [1]}
    with bind(account):
        assert run_simulation("project", "test", lambda: expected) is expected
    with connect(account.db) as conn:
        row = conn.execute("SELECT status, duration_ms FROM job_usage").fetchone()
        event = conn.execute(
            "SELECT outcome FROM audit_events WHERE action = 'simulation.finish'"
        ).fetchone()
    assert row["status"] == metered_status
    assert row["duration_ms"] >= 0
    assert event["outcome"] == outcome


def test_run_simulation_returns_result_in_local_mode():
    from tracecad.identity.accounting import run_simulation

    expected = {"status": "unavailable"}
    assert run_simulation("project", "test", lambda: expected) is expected


def test_run_simulation_records_and_propagates_exception(account):
    from tracecad.identity.accounting import run_simulation
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect

    def fail():
        raise ValueError("simulation error")

    with bind(account), pytest.raises(ValueError, match="simulation error"):
        run_simulation("project", "test", fail)
    with connect(account.db) as conn:
        assert conn.execute("SELECT status FROM job_usage").fetchone()["status"] == "failed"
        assert conn.execute(
            "SELECT outcome FROM audit_events WHERE action = 'simulation.finish'"
        ).fetchone()["outcome"] == "failure"


def test_admin_usage_measures_owner_storage_and_job_duration(tmp_path, account):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from test_jobs import Store

    from tracecad.identity.accounting import install
    from tracecad.identity.context import bind
    from tracecad.identity.db import connect, now

    store = Store(tmp_path)
    project_dir = tmp_path / "projects" / "project"
    project_dir.mkdir(parents=True)
    (project_dir / "data").write_bytes(b"abc")
    (project_dir / "link").symlink_to(store.source_dir, target_is_directory=True)
    with connect(account.db, write=True) as conn:
        conn.execute(
            """INSERT INTO job_usage (id, job_kind, job_id, project_id, user_id,
               submitted_at, started_at, finished_at, status, duration_ms)
               VALUES ('done', 'simulation:test', 'done', 'project-id', 'user',
                       %s, %s, %s, 'ready', 123)""", (now(), now(), now()),
        )
    app = FastAPI()
    install(app, store)
    with bind(account), TestClient(app) as client:
        response = client.get("/api/admin/usage")
        assert response.status_code == 200
        row = response.json()[0]
        assert (row["projects"], row["jobs"], row["duration_ms"], row["total_bytes"]) == (1, 1, 123, 3)
